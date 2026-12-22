"""Auto sign: finding the template, ready or not, signing, the ZIP."""
from __future__ import annotations

import io
import zipfile
from uuid import uuid4

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.services import template_finder
from tests.conftest import _make_pdf, _register, auth
from tests.test_api_signatures_bulk import signature_data_url  # noqa: F401 - a fixture
from tests.test_api_tools import picture

DATE = "2026-12-22"


def agreement(company: str, driver: str = "") -> bytes:
    """The same contract for two companies: only the name differs."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.drawString(72, 730, "INDEPENDENT CONTRACTOR AGREEMENT")
    pdf.drawString(72, 715, f"between {company} and the driver named below")
    for line in range(20):
        pdf.drawString(72, 690 - 14 * line, f"Section {line + 100} the contractor shall keep every record of trips and pay")
    pdf.drawString(72, 380, "Full Name: ______________________")
    if driver:
        pdf.drawString(140, 383, driver)
    pdf.drawString(72, 200, "Contractor Signature:")
    pdf.drawString(200, 200, "_" * 25)
    pdf.save()
    return buffer.getvalue()


def add_template(api, token, name: str, data: bytes) -> str:
    response = api.post("/api/templates", headers=auth(token), data={"name": name},
                        files={"file": ("t.pdf", data, "application/pdf")})
    return response.json()["template_id"]


def match(api, token, data: bytes) -> dict:
    response = api.post("/api/auto-sign/match", headers=auth(token), files={"file": ("c.pdf", data, "application/pdf")})
    assert response.status_code == 200, response.text
    return response.json()


def upload(api, token, template_id: str, data: bytes, **form) -> str:
    response = api.post("/api/contracts", headers=auth(token), data={"template_id": template_id, **form},
                        files={"file": ("c.pdf", data, "application/pdf")})
    assert response.status_code == 202, response.text
    return response.json()["contract_id"]


def status(api, token, *ids) -> list[dict]:
    response = api.post("/api/auto-sign/status", headers=auth(token), json={"contract_ids": list(ids)})
    assert response.status_code == 200, response.text
    return response.json()


def sign(api, token, contract_id, signature_id, **body):
    return api.post(f"/api/auto-sign/{contract_id}", headers=auth(token), json={"signature_id": signature_id, **body})


@pytest.fixture
def saved(api, contractor_token) -> str:
    import base64

    image = "data:image/png;base64," + base64.b64encode(picture(200, 80)).decode()
    response = api.post("/api/signatures", headers=auth(contractor_token), json={"image_data": image, "is_default": True})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def contract(api, contractor_token, ready_template, filled_contract_bytes) -> str:
    return upload(api, contractor_token, ready_template, filled_contract_bytes)


# -- which template ------------------------------------------------------------------


def test_the_template_is_found(api, contractor_token, ready_template, filled_contract_bytes):
    found = match(api, contractor_token, filled_contract_bytes)
    assert found["certain"] and found["candidates"][0]["template_id"] == ready_template


def test_two_companies_with_the_same_contract_are_not_mixed_up(api, admin_token):
    rmr = add_template(api, admin_token, "RMR", agreement("Rapid Motor Roads LLC"))
    ptg = add_template(api, admin_token, "PTG", agreement("Prime Transport Group Inc"))
    for expected, company in ((rmr, "Rapid Motor Roads LLC"), (ptg, "Prime Transport Group Inc")):
        found = match(api, admin_token, agreement(company, "John Smith"))
        assert found["certain"] and found["candidates"][0]["template_id"] == expected
    # A third company's copy of it: close to both, made from neither.
    assert not match(api, admin_token, agreement("Omega Service Yard Corp", "John Smith"))["certain"]
    # Both names on the page: a person chooses.
    assert not match(api, admin_token, agreement("Rapid Motor Roads LLC Prime Transport Group Inc"))["certain"]


def test_the_same_template_twice_is_a_question(api, admin_token):
    add_template(api, admin_token, "A", agreement("One LLC"))
    add_template(api, admin_token, "B", agreement("One LLC"))
    found = match(api, admin_token, agreement("One LLC", "John Smith"))
    assert not found["certain"] and {c["name"] for c in found["candidates"]} == {"A", "B"}


def test_another_document_and_a_scan(api, contractor_token, ready_template):
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for line in range(20):
        pdf.drawString(72, 700 - 14 * line, "completely different words about cooking dinner tonight")
    pdf.save()
    assert match(api, contractor_token, buffer.getvalue()) == {"candidates": [], "certain": False, "scanned": False}
    blank = io.BytesIO()
    pdf = canvas.Canvas(blank)
    pdf.showPage()
    pdf.save()
    assert match(api, contractor_token, blank.getvalue())["scanned"]


def test_a_single_close_template_must_really_be_the_one(api, admin_token):
    add_template(api, admin_token, "RMR", agreement("Rapid Motor Roads LLC"))
    found = match(api, admin_token, agreement("Prime Transport Group Inc", "John Smith"))
    assert not found["certain"], "its company name is missing from the contract"
    assert found["candidates"][0]["absent"] == ["llc", "motor", "rapid", "roads"]


def test_a_shorter_form_of_the_same_text_is_no_rival(api, admin_token):
    add_template(api, admin_token, "Short", agreement("One LLC"))
    long = add_template(api, admin_token, "Long", agreement("One LLC with trailer lease"))
    found = match(api, admin_token, agreement("One LLC with trailer lease", "John Smith"))
    assert found["certain"] and found["candidates"][0]["template_id"] == long
    assert match(api, admin_token, agreement("One LLC", "John Smith"))["candidates"][0]["name"] == "Short"


# -- ready or not --------------------------------------------------------------------


def test_a_good_contract_is_ready_with_its_name(api, contractor_token, contract):
    [row] = status(api, contractor_token, contract)
    assert (row["state"], row["reasons"], row["signatures"], row["dates"]) == ("ready", [], 1, 1), row
    assert row["name"] == "CHARLES FRYE" and row["template_name"] == "Driver contract"


def test_an_unfilled_contract_needs_a_person_and_cannot_be_signed(api, contractor_token, ready_template, saved, blank_template_bytes):
    contract = upload(api, contractor_token, ready_template, blank_template_bytes)
    [row] = status(api, contractor_token, contract)
    assert row["state"] == "needs_you" and any("is empty" in reason for reason in row["reasons"])
    refused = sign(api, contractor_token, contract, saved, contract_date=DATE)
    assert refused.status_code == 409
    assert api.get(f"/api/contracts/{contract}/signatures", headers=auth(contractor_token)).json() == []


def test_others_contracts_are_invisible(api, contract, saved):
    other = _register(api, "other@example.com")
    assert status(api, other, contract, str(uuid4())) == []
    assert sign(api, other, contract, saved, contract_date=DATE).status_code == 403
    assert api.post("/api/auto-sign/status", json={"contract_ids": []}).status_code == 401


# -- signing -------------------------------------------------------------------------


def test_sign_fills_every_place_and_makes_the_final(api, contractor_token, contract, saved, admin_token):
    done = sign(api, contractor_token, contract, saved, contract_date=DATE)
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "signed" and done.json()["name"] == "CHARLES FRYE"
    final = api.get(f"/api/download/{contract}/final", headers=auth(contractor_token))
    reader = PdfReader(io.BytesIO(final.content))
    assert "12/22/2026" in reader.pages[0].extract_text()
    assert len(reader.pages[0].images) == 1
    again = sign(api, contractor_token, contract, saved, contract_date=DATE)
    assert again.status_code == 409, "never signed twice"


@pytest.mark.parametrize("date", [None, "", "  ", "soon", "2999-01-01"])
def test_no_date_no_signature(api, contractor_token, contract, saved, date):
    assert sign(api, contractor_token, contract, saved, contract_date=date).status_code == 422
    assert api.get(f"/api/contracts/{contract}/signatures", headers=auth(contractor_token)).json() == [], "nothing half done"
    assert status(api, contractor_token, contract)[0]["state"] == "ready"


def test_only_your_own_saved_signature(api, admin_token, contract, saved):
    assert sign(api, admin_token, contract, saved, contract_date=DATE).status_code == 404


def test_a_place_signed_by_hand_is_kept(api, contractor_token, contract, saved, signature_data_url):
    slots = api.get(f"/api/contracts/{contract}/compare", headers=auth(contractor_token)).json()["signature_slots"]
    field = next(slot["field_id"] for slot in slots if slot["kind"] == "signature")
    api.post(f"/api/contracts/{contract}/signatures/bulk", headers=auth(contractor_token),
             json={"field_ids": [field], "image_data": signature_data_url})
    before = api.get(f"/api/contracts/{contract}/signatures", headers=auth(contractor_token)).json()
    assert status(api, contractor_token, contract)[0]["signatures"] == 0
    assert sign(api, contractor_token, contract, saved, contract_date=DATE).status_code == 200
    after = api.get(f"/api/contracts/{contract}/signatures", headers=auth(contractor_token)).json()
    assert [row["id"] for row in after] == [row["id"] for row in before]


# -- the ZIP -------------------------------------------------------------------------


def test_download_names_files_and_refuses_unsigned(api, contractor_token, ready_template, contract, saved, filled_contract_bytes):
    second = upload(api, contractor_token, ready_template, filled_contract_bytes)
    ask = {"items": [{"contract_id": contract}, {"contract_id": second, "name": "a/b.pdf"}]}
    sign(api, contractor_token, contract, saved, contract_date=DATE)
    assert api.post("/api/auto-sign/download", headers=auth(contractor_token), json=ask).status_code == 409
    sign(api, contractor_token, second, saved, contract_date=DATE)
    response = api.post("/api/auto-sign/download", headers=auth(contractor_token), json=ask)
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist() == ["CHARLES FRYE - signed.pdf", "a b - signed.pdf"]
    ask["items"][1]["name"] = ""
    response = api.post("/api/auto-sign/download", headers=auth(contractor_token), json=ask)
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist()[1] == "CHARLES FRYE - signed (2).pdf"


def test_words_ignore_blanks_and_case():
    assert template_finder.words("Full NAME: ______ a 12") == {"full": 1, "name": 1, "12": 1}
