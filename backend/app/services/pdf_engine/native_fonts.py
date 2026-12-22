"""Write new text with a font that is already in the PDF.

A PDF font is a table: character code -> glyph and width. A document's own
fonts are usually subsets, and Word / LibreOffice files carry them without the
letter table a program would need to load them as a font again. The PDF itself
still says which code is which letter (`/ToUnicode`, or a standard
`/Encoding`) -- the way every reader copies text -- so new words can be drawn
with the very same font object, by code. They then look exactly like the words
around them, whatever the font.

A `NativeFont` only offers characters it is sure of: ones it is seen to draw on
the page, and ones whose SHAPE is in the embedded program. The CMap alone is
not enough: a subset font may still name every letter of the full font, and a
letter without a shape would be drawn as nothing -- a digit silently missing
from a contract (`_drawable`). Anything else
is "not in this font" and the caller sets that word in a bundled face.

Pure: it reads a document through `xref_get_key` / `xref_stream` and imports no
PDF library (the adapter draws).
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from weakref import WeakValueDictionary

from app.services.pdf_engine import tounicode

PREFIX = "native:"
_CODECS = {"/WinAnsiEncoding": "cp1252", "/MacRomanEncoding": "mac_roman"}
_REF = re.compile(r"(\d+) 0 R")
_WIDTH_TOKEN = re.compile(r"\[|\]|[+-]?\d*\.?\d+")
SPACE_EM = 0.25  # a word space in a font that has none

# path -> font. The page's text model holds the fonts it found (strongly).
_REGISTRY: "WeakValueDictionary[str, NativeFont]" = WeakValueDictionary()


@dataclass(eq=False)
class NativeFont:
    path: str
    xref: int
    name: str
    code_bytes: int
    codes: dict[str, int] = field(repr=False)
    widths: dict[int, float] = field(repr=False)  # em, by code
    default_width: float = 0.0
    ascender: float = 0.9
    descender: float = -0.22

    def has(self, text: str) -> bool:
        return all(char == " " or char in self.codes for char in text)

    def advance(self, char: str) -> float:
        code = self.codes.get(char)
        return SPACE_EM if code is None else self.widths.get(code, self.default_width)

    def length(self, text: str, size: float) -> float:
        return sum(self.advance(char) for char in text) * size

    def show(self, text: str, size: float, advances: list[float] | None = None) -> bytes:
        """The `TJ` that draws `text`. `advances` (pt, one per character):
        where the next character starts, when it is not simply the glyph's own
        width -- the spacing the original line had."""
        parts, run = [], ""
        for index, char in enumerate(text):
            code = self.codes.get(char)
            natural = self.widths.get(code, self.default_width) if code is not None else 0.0
            wanted = advances[index] / size if advances else self.advance(char)
            if code is not None:
                run += f"{code:0{self.code_bytes * 2}X}"
            shift = round((natural - wanted) * 1000, 2)
            if abs(shift) >= 0.05:
                if run:
                    parts.append(f"<{run}>")
                    run = ""
                parts.append(f"{shift:g}")
        if run:
            parts.append(f"<{run}>")
        return ("[" + "".join(p if p.startswith("<") else f" {p} " for p in parts) + "] TJ").encode("ascii")


def get(path: str) -> NativeFont:
    return _REGISTRY[path]


def _follow(doc, xref: int, key: str) -> tuple[str, str, int]:
    """(kind, value, xref it points to or 0)."""
    kind, value = doc.xref_get_key(xref, key)
    match = _REF.match(value) if kind == "xref" else None
    return kind, value, int(match.group(1)) if match else 0


def _array(doc, xref: int, key: str) -> list[str]:
    kind, value, target = _follow(doc, xref, key)
    if target:
        value = doc.xref_object(target, compressed=True)
        kind = "array"
    return _WIDTH_TOKEN.findall(value) if kind == "array" and "R" not in value else []


def _cid_widths(tokens: list[str]) -> dict[int, float]:
    """`/W [first [w w ...] first last w ...]`."""
    out: dict[int, float] = {}
    i = 1
    while i < len(tokens) - 1:
        first = int(float(tokens[i]))
        if tokens[i + 1] == "[":
            i += 2
            while i < len(tokens) and tokens[i] != "]":
                out[first] = float(tokens[i]) / 1000
                first += 1
                i += 1
            i += 1
        elif i + 2 < len(tokens):
            last = min(int(float(tokens[i + 1])), first + 0xFFFF)
            width = float(tokens[i + 2]) / 1000
            out.update(dict.fromkeys(range(first, last + 1), width))
            i += 3
        else:
            break
    return out


def _cmap(doc, xref: int) -> dict[str, tuple[int, int]]:
    """{character: (code, bytes)} of `/ToUnicode`; ligatures are left out."""
    _kind, _value, target = _follow(doc, xref, "ToUnicode")
    parsed = tounicode.parse(doc.xref_stream(target) or b"") if target else None
    out: dict[str, tuple[int, int]] = {}
    for (code, size), text in sorted(parsed[0].items()) if parsed else []:
        if len(text) == 1 and text >= " " and text != "\ufffd":
            out.setdefault(text, (code, size))
    return out


def _tables(program: bytes) -> dict[bytes, bytes]:
    count = int.from_bytes(program[4:6], "big")
    out = {}
    for i in range(count):
        entry = program[12 + 16 * i: 28 + 16 * i]
        start, length = int.from_bytes(entry[8:12], "big"), int.from_bytes(entry[12:16], "big")
        out[entry[:4]] = program[start:start + length]
    return out


def shapes(program: bytes) -> set[int] | None:
    """The glyph ids of a TrueType program that have an outline, or None when
    it is not one (`glyf` / `loca`)."""
    if program[:4] not in (b"\x00\x01\x00\x00", b"true"):
        return None
    tables = _tables(program)
    loca, head = tables.get(b"loca"), tables.get(b"head")
    if not loca or not head or len(head) < 52 or b"glyf" not in tables:
        return None
    step, unit = (4, 1) if head[51] else (2, 2)
    offsets = [int.from_bytes(loca[i:i + step], "big") * unit for i in range(0, len(loca) - step + 1, step)]
    return {gid for gid in range(len(offsets) - 1) if offsets[gid + 1] > offsets[gid]}


def _drawable(codes: dict[str, int], seen: str, program: bytes | None, glyph_count: int, *,
              gid_is_code: bool) -> dict[str, int]:
    """The codes whose letter can really be drawn."""
    if program is None:
        return codes  # not embedded: the reader's own font, which has them all
    drawn = set(seen)
    outlines = shapes(program)
    if outlines is not None and gid_is_code:
        return {char: code for char, code in codes.items() if char in drawn or char.isspace() or code in outlines}
    # Codes are not glyph ids here. A font that names no more letters than it
    # has shapes was trimmed to its letters; any other proves nothing.
    count = len(outlines) if outlines is not None else glyph_count - 1  # without .notdef
    if sum(not char.isspace() for char in codes) <= count:
        return codes
    return {char: code for char, code in codes.items() if char in drawn or char.isspace()}


def load(doc, xref: int, name: str, kind: str, seen: str, metrics: tuple[float, float],
         program: Callable[[], tuple[bytes | None, int]], *, subset: bool) -> NativeFont | None:
    """The font object `xref`, or None when its codes cannot be trusted.
    `seen`: characters this font draws on the page. `program()`: the embedded
    font file (None: not embedded) and how many glyphs it has."""
    try:
        cmap = _cmap(doc, xref)
        default = 0.0
        if kind == "Type0":
            if doc.xref_get_key(xref, "Encoding")[1] != "/Identity-H" or not cmap:
                return None
            tokens = doc.xref_get_key(xref, "DescendantFonts")[1]
            match = _REF.search(tokens)
            if not match:
                return None
            descendant = int(match.group(1))
            if tokens.startswith(match.group(0)):  # an indirect array
                match = _REF.search(doc.xref_object(descendant, compressed=True))
                descendant = int(match.group(1)) if match else 0
            to_gid = doc.xref_get_key(descendant, "CIDToGIDMap")
            identity = to_gid[0] == "null" or to_gid[1] == "/Identity"
            widths = _cid_widths(_array(doc, descendant, "W"))
            dw = doc.xref_get_key(descendant, "DW")
            default = float(dw[1]) / 1000 if dw[0] in ("int", "real", "float") else 1.0
            size = 2
            codes = {char: code for char, (code, width) in cmap.items() if width == 2}
        elif kind in ("TrueType", "Type1"):
            size, identity = 1, False
            first = doc.xref_get_key(xref, "FirstChar")
            table = [t for t in _array(doc, xref, "Widths") if t not in "[]"]
            if first[0] != "int" or not table:
                return None  # a standard-14 font without widths: the bundled twin is the same
            widths = {int(first[1]) + i: float(value) / 1000 for i, value in enumerate(table)}
            codes = {char: code for char, (code, width) in cmap.items() if width == 1}
            codec = _CODECS.get(doc.xref_get_key(xref, "Encoding")[1])
            if codec:
                for code in widths:
                    try:
                        char = bytes([code]).decode(codec)
                    except (UnicodeDecodeError, ValueError):
                        continue
                    # A subset may list a letter it does not hold: only what it is seen to draw.
                    if char not in codes and char >= " " and (char in seen or not subset):
                        codes[char] = code
        else:
            return None
        codes = {char: code for char, code in codes.items() if widths.get(code, default) > 0}
        data, glyph_count = program()
        codes = _drawable(codes, seen, data, glyph_count, gid_is_code=identity)
    except Exception:  # noqa: BLE001 - a broken font object is simply not offered
        return None
    # It must know (most of) what it already shows, else the codes mean
    # something else. Not all: a ligature glyph is read as several letters.
    shown = [char for char in seen if not char.isspace()]
    if not codes or sum(char in codes for char in shown) < 0.8 * len(shown):
        return None
    key = hashlib.sha1(repr((xref, name, sorted(codes.items()), sorted(widths.items()))).encode()).hexdigest()
    path = PREFIX + key
    font = _REGISTRY.get(path)
    if font is None:
        font = NativeFont(path, xref, name, size, codes, widths, default, metrics[0], metrics[1])
        _REGISTRY[path] = font
    return font
