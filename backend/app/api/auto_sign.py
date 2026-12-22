"""Auto sign: many contracts, one look, one click.

    POST /api/auto-sign/match      a PDF -> the template it was made from
    POST /api/auto-sign/status     contract ids -> ready / needs a person / signed
    POST /api/auto-sign/download   signed contracts -> one ZIP
    POST /api/auto-sign/{id}       sign every place with a saved signature, put
                                   the chosen date, make the final PDF

Nothing here relaxes signing. `sign` goes through the same functions as the
workspace (`place_signatures_bulk`, `finalize_contract`), so the gate, the
audit trail and the checks are theirs. On top, `_readiness` holds back whatever
a person should look at first; `status` shows what it says and `sign` obeys it,
so a contract listed as "needs you" cannot be signed from here.

There is no default date (user's decision, 2026-09-25): a contract with date
fields and no date is refused.
"""
from __future__ import annotations

import base64
import io
import re
import zipfile
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import assert_can_view_contract, get_contract_or_404, read_pdf_upload
from app.api.signatures import _assert_signable, _render_date, finalize_contract, place_signatures_bulk
from app.api.user_signatures import _get_owned_signature
from app.core.database import get_db
from app.core.exceptions import AppError, ConflictError, NotFoundError, PayloadTooLargeError, ValidationError
from app.core.security import client_ip, get_current_user
from app.models.contract import Contract
from app.models.signature import Signature
from app.models.template import Template
from app.models.user import User
from app.schemas.contract import (
    MAX_BULK_SIGNATURE_SLOTS,
    BulkSignaturePlacementIn,
    ContractFinalization,
    DatePlacementIn,
)
from app.services import audit, template_finder
from app.services.comparison_engine import _index_schema, pending_signature_slots
from app.services.document_review import present_pages
from app.services.documents import signing_source
from app.services.pdf_engine import toolkit
from app.services.review_override import (
    critical_fmcsa_rules,
    critical_inconsistencies,
    override_permits_signing,
)
from app.services.rule_locator import contract_page_count
from app.services.storage import storage

router = APIRouter(prefix="/api/auto-sign", tags=["auto-sign"])

MAX_BATCH = 200
MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_REASONS = 6


class MatchOut(BaseModel):
    class Candidate(BaseModel):
        template_id: UUID
        name: str
        # A few of its words this file does not have: why it is not certain.
        absent: list[str] = []

    candidates: list[Candidate]
    # The first candidate is certain; otherwise a person chooses.
    certain: bool
    # The file is a picture of a document: nothing to read.
    scanned: bool


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contract_ids: list[UUID] = Field(max_length=MAX_BATCH)


class RowOut(BaseModel):
    contract_id: UUID
    # checking | ready | needs_you | failed | signed
    state: str
    reasons: list[str] = []
    name: str | None = None
    template_name: str | None = None
    signatures: int = 0
    dates: int = 0


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    signature_id: UUID
    contract_date: str | None = Field(default=None, max_length=40)


class ZipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class Item(BaseModel):
        model_config = ConfigDict(extra="forbid")
        contract_id: UUID
        name: str = Field(default="", max_length=300)

    items: list[Item] = Field(min_length=1, max_length=MAX_BATCH)


# -- the template --------------------------------------------------------------------


@router.post("/match", response_model=MatchOut)
def match_template(
    data: bytes = Depends(read_pdf_upload),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    found = template_finder.words(toolkit.document_text(toolkit.Source("This file", data)))
    if sum(found.values()) < template_finder.MIN_WORDS:
        return MatchOut(candidates=[], certain=False, scanned=True)
    templates = db.scalars(select(Template).where(Template.status == "ready")).all()
    matches, certain = template_finder.find(found, templates)
    return MatchOut(
        candidates=[{"template_id": m.template_id, "name": m.name, "absent": list(m.absent[:5])} for m in matches],
        certain=certain, scanned=False,
    )


# -- ready or not --------------------------------------------------------------------

_NAME_LABEL = re.compile(r"\b(full|driver'?s?|contractor'?s?|print(ed)?|legal)\s+(full\s+)?name\b", re.IGNORECASE)
_NAME = re.compile(r"[^\W\d_][^\W\d_.'’-]*(?:[ .'’-]+[^\W\d_][^\W\d_.'’-]*){1,5}\.?")


def _name_in(contract: Contract, index: dict[str, dict]) -> str | None:
    """The driver's name as filled in on the form (the first name field)."""
    for field_id, field in index.items():
        entry = (contract.extracted_data or {}).get(field_id) or {}
        value = entry.get("value")
        if entry.get("sensitive") or not isinstance(value, str) or not _NAME_LABEL.search(str(field.get("label", ""))):
            continue
        value = " ".join(value.split())
        if len(value) <= 80 and _NAME.fullmatch(value):
            return value
    return None


class _Ready:
    def __init__(self) -> None:
        self.reasons: list[str] = []
        self.signatures: list[str] = []
        self.dates: list[str] = []


def _readiness(db: Session, contract: Contract, index: dict[str, dict]) -> _Ready:
    """What signing would fill, and every reason a person should look first.
    Only for an analysed contract."""
    out = _Ready()
    comparison = contract.comparison_result or {}
    if not override_permits_signing(contract):
        out.reasons += [
            f"{entry.get('label') or 'A required field'} is empty" + (f" (page {entry['page']})" if entry.get("page") else "")
            for entry in comparison.get("missing_required") or []
            if entry.get("severity") == "critical"
        ]
        out.reasons += [entry["issue"] or "Two answers do not agree" for entry in critical_inconsistencies(comparison)]
        out.reasons += [entry["issue"] or "An FMCSA rule is not met" for entry in critical_fmcsa_rules(comparison)]
    if not out.reasons:
        try:
            _assert_signable(contract)
        except ConflictError as exc:
            out.reasons.append(exc.message)
    if (comparison.get("template_match") or {}).get("identical"):
        out.reasons.append("This looks like the template itself, not a filled contract")

    source = signing_source(contract)
    pending = pending_signature_slots(
        contract.extracted_data, index, page_count=contract_page_count(contract), present_pages=present_pages(source)
    )
    taken = set(db.scalars(select(Signature.field_id).where(Signature.contract_id == contract.id)))
    for slot in pending:
        if slot["field_id"] in taken:
            continue
        if not slot["bbox"] or slot["page"] is None:
            if slot["required"]:
                out.reasons.append(f"“{slot['label']}” has no place on the page")
            continue
        (out.signatures if slot["kind"] == "signature" else out.dates).append(slot["field_id"])
    if not out.signatures and not taken:
        out.reasons.append("No empty place for a signature was found")
    if len(out.signatures) > MAX_BULK_SIGNATURE_SLOTS:
        out.reasons.append("It has too many signature places to sign at once")
    out.reasons = list(dict.fromkeys(out.reasons))
    return out


def _row(db: Session, contract: Contract, template: Template | None) -> RowOut:
    index = _index_schema(template.field_schema) if template is not None else {}
    row = RowOut(contract_id=contract.id, state="checking", template_name=template.name if template else None,
                 name=contract.contractor_name or _name_in(contract, index))
    if contract.status in ("uploaded", "parsing"):
        return row
    if contract.status == "completed":
        row.state = "signed"
        return row
    if contract.status == "failed" or template is None or not contract.comparison_result:
        row.state = "failed"
        row.reasons = [contract.error_message or "This contract could not be read"]
        return row
    ready = _readiness(db, contract, index)
    row.state = "needs_you" if ready.reasons else "ready"
    row.reasons = ready.reasons[:MAX_REASONS]
    if len(ready.reasons) > MAX_REASONS:
        row.reasons.append(f"and {len(ready.reasons) - MAX_REASONS} more")
    row.signatures, row.dates = len(ready.signatures), len(ready.dates)
    return row


@router.post("/status", response_model=list[RowOut])
def batch_status(body: StatusIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """In the order asked. A contract deleted since, or not the caller's, is left out."""
    rows = []
    for contract_id in dict.fromkeys(body.contract_ids):
        try:
            contract = get_contract_or_404(db, contract_id)
            assert_can_view_contract(contract, user)
        except AppError:
            continue
        rows.append(_row(db, contract, db.get(Template, contract.template_id)))
    return rows


# -- the signed files ----------------------------------------------------------------


@router.post("/download")
def download_signed(
    body: ZipIn, request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> Response:
    buffer, used, total = io.BytesIO(), set(), 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:  # a PDF is compressed already
        for item in body.items:
            contract = get_contract_or_404(db, item.contract_id)
            assert_can_view_contract(contract, user)
            if not contract.final_file_path:
                raise ConflictError("One of these contracts is not signed yet")
            data = storage.get_bytes(contract.final_file_path)
            total += len(data)
            if total > MAX_ZIP_BYTES:
                raise PayloadTooLargeError("These files are too large for one download. Choose fewer.")
            base = f"{toolkit.stem(item.name or contract.contractor_name or str(contract.id))} - signed"
            name, number = base, 2
            while name.lower() in used:
                name, number = f"{base} ({number})", number + 1
            used.add(name.lower())
            archive.writestr(f"{name}.pdf", data)
            audit.log(db, audit.FINAL_DOWNLOADED, contract_id=contract.id, actor=user,
                      details={"file_hash": contract.final_file_hash}, ip_address=client_ip(request),
                      user_agent=request.headers.get("user-agent"))
    db.commit()
    return Response(buffer.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="signed-contracts.zip"', "Cache-Control": "no-store"})


# -- signing -------------------------------------------------------------------------


@router.post("/{contract_id}", response_model=RowOut)
def sign(
    contract_id: UUID,
    body: SignIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    contract = get_contract_or_404(db, contract_id)
    assert_can_view_contract(contract, user)
    signature = _get_owned_signature(db, body.signature_id, user)
    _assert_signable(contract)
    template = db.get(Template, contract.template_id)
    if template is None:
        raise NotFoundError("Template for this contract no longer exists")
    index = _index_schema(template.field_schema)
    ready = _readiness(db, contract, index)
    if ready.reasons:
        raise ConflictError("; ".join(ready.reasons[:MAX_REASONS]), details={"reason": "needs_you"})
    # Everything that can refuse is asked BEFORE the first signature is placed.
    date = (body.contract_date or "").strip()
    if ready.dates and not date:
        raise ValidationError("Choose the date first", details={"reason": "date_needed"})
    if date:
        _render_date(date)  # 422 when finalize would refuse it

    if not contract.contractor_name:
        contract.contractor_name = _name_in(contract, index)
    if ready.signatures:
        image = base64.b64encode(storage.get_bytes(signature.image_path)).decode("ascii")
        placed = place_signatures_bulk(
            contract_id, BulkSignaturePlacementIn(field_ids=ready.signatures, image_data=image), request, db, user
        )
        if placed.failed:
            raise ConflictError(f"{len(placed.failed)} signature place(s) could not be used; open the contract to finish it")
    finalize_contract(
        contract_id,
        ContractFinalization(
            dates=[DatePlacementIn(field_id=field_id, value=date) for field_id in ready.dates],
            apply_paired_dates=False,
        ),
        request, db, user,
    )
    audit.log(db, audit.CONTRACT_AUTO_SIGNED, contract_id=contract.id, actor=user,
              details={"signatures": len(ready.signatures), "dates": len(ready.dates),
                       "signature_hash": signature.signature_hash},
              ip_address=client_ip(request), user_agent=request.headers.get("user-agent"))
    db.commit()
    db.refresh(contract)
    return _row(db, contract, template)
