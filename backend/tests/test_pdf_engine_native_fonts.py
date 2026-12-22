"""New text in the document's own font: same look as the words around it, and
never a letter that is not really there."""
from __future__ import annotations

import io
import random

import pymupdf
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from app.services import pdf_engine as E
from app.services.fonts import FONTS_ROOT
from app.services.pdf_engine import adapter, native_fonts
from app.services.pdf_engine.fonts import suggest_family
from app.services.pdf_engine.ops import Run, TextOp
from tests.editor_v2_helpers import PAGE_UID

REFS = [E.PageRef(PAGE_UID, 1)]
CARLITO = FONTS_ROOT / "carlito" / "Carlito-Regular.ttf"
CARLITO_BOLD = FONTS_ROOT / "carlito" / "Carlito-Bold.ttf"
SERIF = FONTS_ROOT / "dejavu" / "DejaVuSerif.ttf"
LINE = "The Carrier shall pay $1.25 per mile within 15 days."


def with_reportlab(lines, font=CARLITO) -> bytes:
    """Simple TrueType subsets, renumbered codes, no usable letter table."""
    name = f"T{abs(hash(str(font))) % 10000}"
    pdfmetrics.registerFont(TTFont(name, str(font)))
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.setFont(name, 12)
    for number, text in enumerate(lines):
        pdf.drawString(72, 700 - 30 * number, text)
    pdf.save()
    return buffer.getvalue()


def with_mupdf(parts, *, trim=True, rename: str | None = None, rotation=0, crop=None) -> bytes:
    """Type0 / Identity-H subsets. `parts`: (x, baseline, text, font, color)."""
    doc = pymupdf.open()
    page = doc.new_page()
    for number, (x, y, text, font, color) in enumerate(parts):
        page.insert_text((x, y), text, fontname=f"F{number}x", fontfile=str(font), fontsize=12, color=color)
    if trim:
        doc.subset_fonts()
    if rename:  # a font we have no twin of
        for xref in range(1, doc.xref_length()):
            if doc.xref_get_key(xref, "BaseFont")[0] == "name":
                doc.xref_set_key(xref, "BaseFont", f"/{rename}")
    if crop:
        page.set_cropbox(pymupdf.Rect(crop))
    page.set_rotation(rotation)
    return doc.tobytes(garbage=3)


def edit(pdf: bytes, old: str, new: str, **changes):
    """As the editor sends it: kept letters keep their style, new ones take
    the style of the place they were typed at."""
    model = E.page_text_model(pdf, 0)
    block, line = next((b, ln) for b in model.blocks for ln in b.lines if old in ln.display_text)
    before = line.display_text
    after = before.replace(old, new, 1)
    spans = [line.chars[char.raw[0]][0] for char in line.view]
    head = 0
    while head < min(len(before), len(after)) and before[head] == after[head]:
        head += 1
    tail = 0
    while tail < min(len(before), len(after)) - head and before[-1 - tail] == after[-1 - tail]:
        tail += 1
    runs: list[Run] = []
    for index, char in enumerate(after):
        if index < head:
            span = spans[index]
        elif index >= len(after) - tail:
            span = spans[index - len(after) + len(before)]
        else:
            span = spans[min(head, len(spans) - 1)]
        color = tuple(((span.color >> shift) & 255) / 255 for shift in (16, 8, 0))
        run = Run(char, suggest_family(span.font), span.size, color, span.bold, span.italic)
        if runs and Run("", *list(vars(runs[-1]).values())[1:]) == Run("", *list(vars(run).values())[1:]):
            runs[-1] = Run(runs[-1].text + char, *list(vars(run).values())[1:])
        else:
            runs.append(run)
    x0, y0, x1, y1 = line.bbox
    dx, dy = changes.get("move", (0, 0))
    op = TextOp(id="op1", kind="text.replace", page_uid=PAGE_UID, block_id=block.id, line_ids=(line.id,),
                expect_text=line.text, bbox=line.bbox, runs=tuple(runs), fit="shrink",
                box=(x0 + dx, y0 + dy, (x1 + dx) if (dx or dy) else model.width - 20, y1 + dy))
    return after, E.apply_ops(pdf, REFS, [op])


@pytest.fixture
def drawn(monkeypatch) -> list[dict]:
    """What was drawn, with which font (names change when a file is saved)."""
    out: list[dict] = []
    write = adapter.Doc.write_text
    monkeypatch.setattr(adapter.Doc, "write_text", lambda self, i, parts: (out.extend(parts), write(self, i, parts))[1])
    return out


def is_native(fragment: dict) -> bool:
    return fragment["font_path"].startswith(native_fonts.PREFIX)


def letters(pdf: bytes, near: str):
    page = pymupdf.open(stream=pdf, filetype="pdf")[0]
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                out += [(char["c"], span["font"].split("+")[-1], char["origin"], char["bbox"]) for char in span["chars"]]
    baselines = {}
    for entry in out:
        baselines.setdefault(round(entry[2][1]), []).append(entry)
    for row in baselines.values():
        row.sort(key=lambda entry: entry[2][0])
        if near.replace(" ", "") in "".join(entry[0] for entry in row).replace(" ", ""):
            return page, row
    raise AssertionError(f"{near!r} is not on the page: {page.get_text()!r}")


def assert_every_letter_has_ink(pdf: bytes, text: str) -> list:
    page, row = letters(pdf, text)
    zoom = pymupdf.Matrix(4, 4)
    for char, font, _origin, bbox in row:
        if char.isspace():
            continue
        pixels = page.get_pixmap(matrix=zoom, clip=pymupdf.Rect(bbox) * page.rotation_matrix, colorspace=pymupdf.csGRAY)
        assert min(pixels.samples) < 140, f"{char!r} in {font} is invisible in {text!r}"
    return row


@pytest.mark.parametrize("make", [
    lambda: with_reportlab([LINE]), lambda: with_reportlab([LINE], SERIF),
    lambda: with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))]),
    lambda: with_mupdf([(72, 100, LINE, SERIF, (0, 0, 0))], rename="Unknown-Face"),
    lambda: with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))], trim=False),
], ids=["simple", "simple-serif", "type0", "unknown-name", "full-font"])
def test_new_words_are_in_the_documents_own_font(make, drawn):
    source = make()
    text, result = edit(source, "$1.25 per", "$2.15 per trailer")
    assert_every_letter_has_ink(result.pdf_bytes, text)
    assert drawn and all(is_native(fragment) for fragment in drawn)
    assert any(warning["code"] == "original_font_reused" for warning in result.warnings)


def test_the_rest_of_the_line_keeps_its_spacing():
    source = with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))])
    before = letters(source, LINE)[1]
    text, result = edit(source, "$1.25", "$2.15")
    after = letters(result.pdf_bytes, text)[1]
    for old, new in zip(before, after):
        assert abs(old[2][0] - new[2][0]) < 0.02, f"{new[0]!r} moved"


def test_a_missing_letter_changes_one_word_only(drawn):
    source = with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))])
    text, result = edit(source, "$1.25", "$1.48")  # the subset has no 4 and no 8
    assert_every_letter_has_ink(result.pdf_bytes, text)
    assert [(part["text"].strip(), is_native(part)) for part in drawn] == [("$1.48", False), ("per mile within 15 days.", True)]


def test_a_bold_label_stays_bold():
    source = with_mupdf([(72, 100, "Name: ", CARLITO_BOLD, (0, 0, 0)), (108, 100, "Carl Smith", CARLITO, (1, 0, 0))])
    text, result = edit(source, "Smith", "Smiths")
    row = assert_every_letter_has_ink(result.pdf_bytes, text)
    assert [("Bold" in font) for char, font, *_ in row if not char.isspace()] == [True] * 5 + [False] * 10
    page = pymupdf.open(stream=result.pdf_bytes, filetype="pdf")[0]
    colors = {span["color"] for b in page.get_text("dict")["blocks"] for ln in b["lines"] for span in ln["spans"]
              if "Smith" in span["text"]}
    assert colors == {0xFF0000}


@pytest.mark.parametrize("rotation, crop", [(0, None), (90, None), (180, (20, 30, 560, 700)), (270, (20, 30, 560, 700))])
def test_moving_a_line_keeps_font_and_spacing(rotation, crop):
    source = with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))], rotation=rotation, crop=crop)
    before = letters(source, LINE)[1]
    text, result = edit(source, LINE, LINE, move=(15, 40))
    after = assert_every_letter_has_ink(result.pdf_bytes, text)
    assert {entry[1] for entry in after} == {entry[1] for entry in before}
    assert len(after) == len(before), "drawn once"
    for old, new in zip(before, after):
        assert abs(new[2][0] - old[2][0] - 15) < 0.05 and abs(new[2][1] - old[2][1] - 40) < 0.05


def test_a_font_that_names_letters_it_does_not_hold_is_not_believed():
    """The CMap still lists the whole alphabet after the program was trimmed."""
    source = with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0))])
    model = E.page_text_model(source, 0)
    [font] = next(iter(model.native_fonts.values()))
    assert font.has("Carrier $1.25") and not font.has("4") and not font.has("X")


@pytest.mark.parametrize("seed", range(6))
def test_edit_after_edit_every_letter_is_there(seed):
    rng = random.Random(seed)
    source = rng.choice([
        lambda: with_reportlab([LINE, "Second line for 2026."]),
        lambda: with_mupdf([(72, 100, LINE, CARLITO, (0, 0, 0)), (72, 140, "Second line for 2026.", SERIF, (0, 0, 0))]),
    ])()
    text = LINE
    for _step in range(5):
        words = text.split(" ")
        at = rng.randrange(len(words))
        old, words[at] = words[at], rng.choice(["$3.40", "April", "9871", "Joe's", "(US)", "Karimov", "within", "20%"])
        wanted = " ".join(words)
        text, result = edit(source, text, wanted)
        source = result.pdf_bytes
        assert text == wanted
        row = assert_every_letter_has_ink(source, wanted)
        assert "".join(c for c, *_ in row if not c.isspace()) == wanted.replace(" ", ""), "nothing left or doubled"


@pytest.mark.parametrize("where", ["inline", "indirect", "inherited"])
def test_the_font_entry_is_found_and_the_preview_agrees(where):
    source = with_reportlab([LINE, "Total 2.15 miles."])
    doc = pymupdf.open(stream=source, filetype="pdf")
    page = doc[0]
    kind, value = doc.xref_get_key(page.xref, "Resources/Font")
    fonts = doc.xref_object(int(value.split()[0]), compressed=True) if kind == "xref" else value
    if where == "indirect":
        for body in (fonts, None):
            xref = doc.get_new_xref()
            doc.update_object(xref, body or f"<</Font {xref - 1} 0 R>>")
        doc.xref_set_key(page.xref, "Resources", f"{xref} 0 R")
    else:
        holder = page.xref if where == "inline" else int(doc.xref_get_key(page.xref, "Parent")[1].split()[0])
        doc.xref_set_key(page.xref, "Resources", "null")
        doc.xref_set_key(holder, "Resources", f"<</Font {fonts}>>")
    source = doc.tobytes()
    ops = []
    original, E.apply_ops = E.apply_ops, lambda pdf, refs, given: ops.extend(given) or original(pdf, refs, given)
    try:
        text, result = edit(source, "15 days.", "15 days. within 15 miles")
    finally:
        E.apply_ops = original
    assert_every_letter_has_ink(result.pdf_bytes, text)
    preview = E.render_page_preview(source, adapter.sha256_hex(source), REFS, PAGE_UID, ops, where, per_line=True)
    assert_every_letter_has_ink(preview, text)


def test_shapes_of_something_else():
    assert native_fonts.shapes(b"OTTO" + b"\0" * 60) is None
    assert native_fonts.shapes(CARLITO.read_bytes())
