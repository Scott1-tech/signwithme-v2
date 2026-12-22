"""What a PDF says about itself (title, author, dates ...), kept truthful.

A PDF holds this twice: the Info dictionary and an XMP packet. Rules:

* A changed document stays the document it was: title, author, subject,
  keywords, creator, producer and the created date are KEPT. Only the modified
  date moves, to the moment of the change -- it is never hidden.
* A new document (a merge, a PDF made of pictures) gets its own metadata.
* Both copies say the same thing after every write.

No PDF library here: `pdf_builder` (pypdf) and `pdf_engine` (PyMuPDF) read and
write the two places themselves and share these rules.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

APP_NAME = "SignWithMe"

_NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "dc": "http://purl.org/dc/elements/1.1/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "pdf": "http://ns.adobe.com/pdf/1.3/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
    "stEvt": "http://ns.adobe.com/xap/1.0/sType/ResourceEvent#",
    "stRef": "http://ns.adobe.com/xap/1.0/sType/ResourceRef#",
    "pdfaid": "http://www.aiim.org/pdfa/ns/id/",
    "pdfx": "http://ns.adobe.com/pdfx/1.3/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
}
for _prefix, _uri in _NS.items():
    ET.register_namespace(_prefix, _uri)

_PLACEHOLDERS = {"untitled", "anonymous", "unspecified", "none", "null"}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_PDF_DATE = re.compile(
    r"^\s*(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?\s*(?:([Zz+\-])(?:(\d{2})'?(?:(\d{2})'?)?)?)?"
)
# Characters XML 1.0 cannot hold at all.
_NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{_NS[prefix]}}}{local}"


@dataclass(frozen=True)
class DocInfo:
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    created: str | None = None  # PDF date string, "D:20240105093000Z"
    modified: str | None = None

    def clean(self) -> "DocInfo":
        """Blank strings, and what PDF libraries write for "nobody said"
        ("untitled", "anonymous" ...), read as "not there"."""
        values = {k: (v or "").strip() for k, v in self.__dict__.items()}
        return DocInfo(**{k: v if v and v.lower().strip("()") not in _PLACEHOLDERS else None
                          for k, v in values.items()})

    def or_else(self, other: "DocInfo") -> "DocInfo":
        """Each field of `self`, or `other`'s where `self` has none."""
        return DocInfo(**{k: v or getattr(other, k) for k, v in self.__dict__.items()})


def pdf_date(when: datetime | None = None) -> str:
    when = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return when.strftime("D:%Y%m%d%H%M%SZ")


def parse_pdf_date(value: str | None) -> datetime | None:
    match = _PDF_DATE.match(value or "")
    if not match:
        return None
    year, month, day, hour, minute, second, sign, off_h, off_m = match.groups()
    offset = timedelta(hours=int(off_h or 0), minutes=int(off_m or 0))
    try:
        zone = timezone(-offset if sign == "-" else offset)
        return datetime(int(year), int(month or 1), int(day or 1), int(hour or 0),
                        int(minute or 0), int(second or 0), tzinfo=zone)
    except ValueError:
        return None


def revised(info: DocInfo, now: datetime | None = None) -> DocInfo:
    """`info` after a change made now: only the modified date moves."""
    return replace(info.clean(), modified=pdf_date(now))


def fresh(title: str | None = None, author: str | None = None, now: datetime | None = None) -> DocInfo:
    """The metadata of a document this application has just created."""
    stamp = pdf_date(now)
    return DocInfo(title=title, author=author, creator=APP_NAME, producer=APP_NAME,
                   created=stamp, modified=stamp).clean()


# -- XMP -----------------------------------------------------------------------------


def _iso(value: str | None) -> str | None:
    when = parse_pdf_date(value)
    return when.isoformat() if when else None


def _iso_to_pdf(value: str | None) -> str | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return pdf_date(when)


def _parse(xml: str | bytes | None) -> ET.Element | None:
    """The `rdf:RDF` element's tree, or None for anything unusable. A DOCTYPE
    has no place in an XMP packet and is how XML bombs start: refused."""
    if not xml:
        return None
    raw = xml if isinstance(xml, bytes) else xml.encode("utf-8", "replace")
    raw = raw.strip(b"\x00 \t\r\n")
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return None
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError, LookupError):
        return None
    return root if root.tag == _q("rdf:RDF") or root.find(_q("rdf:RDF")) is not None else None


def _rdf(root: ET.Element) -> ET.Element:
    return root if root.tag == _q("rdf:RDF") else root.find(_q("rdf:RDF"))


def read_xmp(xml: str | bytes | None) -> DocInfo:
    root = _parse(xml)
    if root is None:
        return DocInfo()
    blocks = _rdf(root).findall(_q("rdf:Description"))

    def value(name: str, sep: str = "; ") -> str | None:
        for block in blocks:
            if block.get(_q(name)):
                return block.get(_q(name))
            node = block.find(_q(name))
            if node is None:
                continue
            items = [item.text or "" for item in node.iter(_q("rdf:li"))]
            text = sep.join(item for item in items if item.strip()) if items else node.text
            if text and text.strip():
                return text
        return None

    return DocInfo(
        title=value("dc:title"), author=value("dc:creator"), subject=value("dc:description"),
        keywords=value("pdf:Keywords") or value("dc:subject", ", "),
        creator=value("xmp:CreatorTool"), producer=value("pdf:Producer"),
        created=_iso_to_pdf(value("xmp:CreateDate")), modified=_iso_to_pdf(value("xmp:ModifyDate")),
    ).clean()


def write_xmp(xml: str | bytes | None, info: DocInfo) -> str:
    """`xml` with the fields of `info` set to exactly what `info` says; every
    other property (PDF/A id, document id, history ...) is kept. Unreadable or
    missing -> a new packet."""
    root = _parse(xml)
    if root is None:
        root = ET.Element(_q("x:xmpmeta"))
        rdf = ET.SubElement(root, _q("rdf:RDF"))
        ET.SubElement(rdf, _q("rdf:Description"), {_q("rdf:about"): ""})
    blocks = _rdf(root).findall(_q("rdf:Description"))
    if not blocks:
        blocks = [ET.SubElement(_rdf(root), _q("rdf:Description"), {_q("rdf:about"): ""})]

    # `dc:subject` is the list form of the keywords: one copy is enough.
    names = ("dc:title", "dc:creator", "dc:description", "dc:subject", "pdf:Keywords", "pdf:Producer",
             "xmp:CreatorTool", "xmp:CreateDate", "xmp:ModifyDate", "xmp:MetadataDate")
    for block in blocks:
        for name in names:
            block.attrib.pop(_q(name), None)
            for node in block.findall(_q(name)):
                block.remove(node)

    def put(name: str, text: str | None, container: str | None = None) -> None:
        if not text:
            return
        node = ET.SubElement(blocks[0], _q(name))
        if container:
            item = ET.SubElement(ET.SubElement(node, _q(container)), _q("rdf:li"))
            if container == "rdf:Alt":
                item.set(_XML_LANG, "x-default")
            node = item
        node.text = _NOT_XML.sub("", text)

    put("dc:title", info.title, "rdf:Alt")
    put("dc:creator", info.author, "rdf:Seq")
    put("dc:description", info.subject, "rdf:Alt")
    put("pdf:Keywords", info.keywords)
    put("pdf:Producer", info.producer)
    put("xmp:CreatorTool", info.creator)
    put("xmp:CreateDate", _iso(info.created))
    put("xmp:ModifyDate", _iso(info.modified))
    put("xmp:MetadataDate", _iso(info.modified))
    if root.tag == _q("rdf:RDF"):
        meta = ET.Element(_q("x:xmpmeta"))
        meta.append(root)
        root = meta
    return ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            + ET.tostring(root, encoding="unicode") + '\n<?xpacket end="w"?>')


# -- pypdf ---------------------------------------------------------------------------

_INFO_KEYS = {
    "/Title": "title", "/Author": "author", "/Subject": "subject", "/Keywords": "keywords",
    "/Creator": "creator", "/Producer": "producer", "/CreationDate": "created", "/ModDate": "modified",
}


def _writer_info(writer):
    info = getattr(writer, "_info", None)
    return info.get_object() if info is not None else None


def _writer_xmp(writer) -> bytes | None:
    stream = writer._root_object.get("/Metadata")
    try:
        return stream.get_object().get_data() if stream is not None else None
    except Exception:  # noqa: BLE001 - a damaged packet is written anew
        return None


def read_writer(writer) -> DocInfo:
    """What a cloned `pypdf.PdfWriter`'s source says about itself: the Info
    dictionary first, XMP for what it leaves out."""
    raw = _writer_info(writer) or {}
    own = {name: str(raw[key]) for key, name in _INFO_KEYS.items() if raw.get(key) is not None}
    return DocInfo(**own).clean().or_else(read_xmp(_writer_xmp(writer)))


def write_writer(writer, info: DocInfo) -> None:
    from pypdf.generic import DecodedStreamObject, NameObject

    values = {key: getattr(info, name) for key, name in _INFO_KEYS.items()}
    writer.add_metadata({key: value for key, value in values.items() if value})
    raw = _writer_info(writer)
    for key, value in values.items():
        if not value and raw is not None and key in raw:
            del raw[key]
    stream = DecodedStreamObject()
    stream.set_data(write_xmp(_writer_xmp(writer), info).encode("utf-8"))
    stream[NameObject("/Type")] = NameObject("/Metadata")
    stream[NameObject("/Subtype")] = NameObject("/XML")
    writer._root_object[NameObject("/Metadata")] = writer._add_object(stream)
