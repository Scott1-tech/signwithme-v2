"""A changed document keeps what it says about itself; only its modified date moves."""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from reportlab.pdfgen import canvas

from app.services import pdf_metadata as M
from app.services.final_pipeline import FinalInputs, build_final
from app.services.pdf_engine import adapter

ORIGINAL = {
    "/Title": "Lease Agreement 2024", "/Author": "Original Author", "/Creator": "Microsoft Word",
    "/Producer": "Word for Microsoft 365", "/Subject": "Trailer lease", "/Keywords": "lease, trailer",
    "/CreationDate": "D:20240105093000+05'00'", "/ModDate": "D:20240106100000Z",
}
XMP = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:pdf="http://ns.adobe.com/pdf/1.3/" pdf:Producer="Old producer"
 xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/" xmpMM:DocumentID="uuid:keep-me"
 xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title><rdf:Alt><rdf:li xml:lang="x-default">Stale title</rdf:li></rdf:Alt></dc:title>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def make_pdf(info: dict | None = None, xmp: str | None = None) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawString(72, 700, "Some words")
    pdf.showPage()
    pdf.save()
    writer = PdfWriter(clone_from=io.BytesIO(buffer.getvalue()))
    writer.add_metadata(info or {})
    if xmp:
        stream = DecodedStreamObject()
        stream.set_data(xmp.encode())
        stream[NameObject("/Type")], stream[NameObject("/Subtype")] = NameObject("/Metadata"), NameObject("/XML")
        writer._root_object[NameObject("/Metadata")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def both(pdf: bytes) -> tuple[M.DocInfo, M.DocInfo, str]:
    reader = PdfReader(io.BytesIO(pdf))
    info = M.DocInfo(**{name: reader.metadata.get(key) for key, name in M._INFO_KEYS.items()})
    raw = reader.trailer["/Root"]["/Metadata"].get_object().get_data().decode("utf-8")
    return info, M.read_xmp(raw), raw


def is_now(value: str | None) -> bool:
    when = M.parse_pdf_date(value)
    return when is not None and abs(datetime.now(timezone.utc) - when) < timedelta(minutes=2)


def edited(pdf: bytes) -> bytes:
    with adapter.Doc(pdf) as doc:
        doc.stamp_modified()
        return doc.save(subset_fonts=False)


def signed(pdf: bytes) -> bytes:
    return build_final(FinalInputs(source=pdf, metadata={"title": "Signed Contract - ACME"})).pdf_bytes


@pytest.mark.parametrize("change", [edited, signed])
@pytest.mark.parametrize("xmp", [None, XMP, "<broken", '<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'])
def test_a_change_keeps_everything_but_the_modified_date(change, xmp):
    info, packet, raw = both(change(make_pdf(ORIGINAL, xmp)))
    for key, name in M._INFO_KEYS.items():
        if name not in ("created", "modified"):
            assert getattr(info, name) == ORIGINAL[key]
            assert getattr(packet, name) == ORIGINAL[key]
    assert M.parse_pdf_date(info.created) == M.parse_pdf_date(ORIGINAL["/CreationDate"])
    assert M.parse_pdf_date(packet.created) == M.parse_pdf_date(ORIGINAL["/CreationDate"])
    assert is_now(info.modified) and is_now(packet.modified), "the change is never hidden"
    assert "Stale title" not in raw and "Old producer" not in raw
    if xmp == XMP:
        assert "uuid:keep-me" in raw


def test_a_signed_document_without_metadata_gets_its_own():
    info, packet, _ = both(signed(make_pdf()))
    assert info.title == packet.title == "Signed Contract - ACME"
    assert info.author is None, "no made-up author (reportlab's 'anonymous' is nobody)"
    assert is_now(info.modified)


def test_xmp_fills_what_the_info_dictionary_leaves_out():
    assert both(signed(make_pdf(None, XMP)))[0].title == "Stale title"


def test_odd_text_survives():
    info = M.DocInfo(title="Шартнома <1> & «2» \x01", author="Ömür")
    assert M.read_xmp(M.write_xmp(None, info)).title == "Шартнома <1> & «2»"


@pytest.mark.parametrize("value, expected", [
    ("D:20240105093000Z", "2024-01-05T09:30:00+00:00"), ("D:20240105093000-06'30'", "2024-01-05T09:30:00-06:30"),
    ("D:2024", "2024-01-01T00:00:00+00:00"), ("20240105", "2024-01-05T00:00:00+00:00"),
    ("D:20241399", None), ("yesterday", None), (None, None),
])
def test_pdf_dates(value, expected):
    when = M.parse_pdf_date(value)
    assert (when.isoformat() if when else None) == expected
