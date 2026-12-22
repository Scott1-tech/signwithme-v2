"""`text.replace` / `text.delete` planning (EDITOR-V2-PLAN §4, spike §10.2.1).

Planning is pure: it reads a `PageText` and produces what the adapter must do
-- redaction rectangles, text fragments to draw, the changed region, warnings.
Nothing is written until every op of the page has planned successfully, so a
refused op never leaves a half-edited page behind.

Removal. Only the TARGET glyphs are removed, each through a small "core"
rectangle (inner 60 % of its width; vertically baseline-0.55*size ..
baseline-0.15*size). MuPDF removes every glyph whose hit box (its font box
shrunk to 80 %, `hit_box`) touches a redaction rectangle, and a filled-in
value typed 3 pt above a `____` fill line shares that height with the
underscores -- the core band alone would take the underscores with it. So
the band is moved, per glyph, into a part of the glyph's own hit box that no
other glyph's hit box covers; only when no such part
exists is the neighbour unavoidably removed, and then it is drawn again
(`collateral`, reported as warning `neighbor_glyphs_redrawn`).

No white box is ever painted (redaction `fill=False`, images/line art NONE).

New text is set in a metric-compatible Liberation face (see `fonts`) from the
ORIGINAL first baseline and left edge. A single-line edit that keeps a common
prefix in the same style rewrites only the TAIL of the line from the first
changed character (spike: rewriting less would overprint). Wrap/shrink/overflow
are decided BEFORE anything is drawn (the spike's `insert_textbox` dry-run
rule, applied to our own layout: text is either placed whole or not at all).
Neighbouring text is never moved; a new glyph band crossing another glyph is a
collision -> 422 `text_overflow` (or a warning with `fit="overflow"`).

QA 2026-09-30: a tail fragment carries an `anchor` (its last kept glyph) so the
adapter splices it into the content right after that glyph (reading order,
`content_splice`). A box whose top-left moved (✥ Move) rewrites the WHOLE block
at the new place even when the text is unchanged; a move is carried out or
refused (422 `op_outside_page` / `text_overflow` / `text_move_not_applied`),
never dropped.

2026-09-30 (zero-width characters, removal check):
* Zero-width format characters (`model.IGNORABLE`, U+200B & co. -- on 51 % of
  the real template's lines) are what the user does not see: they are left
  out of new text (never drawn, never glyph-checked), `expect_text` is
  compared without them (`model.match_key`) and a line's editable text is its
  `Line.view` (the glyphs behind each visible character are still removed).
* Removal rectangles are chosen against MuPDF's REAL hit box of a glyph
  (`hit_box`): the rawdict box shrunk to 80 %. The old free band could sit in
  the part of the rawdict box MuPDF ignores, and the glyph silently stayed
  (real template p.2: a value over a `____` line). `apply.execute_plan`
  checks after the redaction that every target glyph is gone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace

from app.services.pdf_engine import adapter, errors, native_fonts
from app.services.pdf_engine import fonts as engine_fonts
from app.services.pdf_engine.model import (
    IGNORABLE,
    Char,
    Line,
    PageText,
    Rect,
    Span,
    ViewChar,
    intersects,
    match_key,
    nfc,
    strip_ignorable,
    union,
)
from app.services.pdf_engine.ops import Run, TextOp

CORE_X = 0.2
BAND_TOP = 0.55
BAND_BOTTOM = 0.15
# Wider than this (em) between two letters: a gap in the layout, not spacing.
WIDEST_ADVANCE = 1.6
MIN_BAND_PT = 0.3
FIT_TOLERANCE_PT = 1.0
SHRINK_STEP_PT = 0.5
SHRINK_MIN_PT = 6.0
DEFAULT_LINE_HEIGHT = 1.2
# The op's box top-left further than this from the target's -> a move (the
# client echoes the text model's bbox rounded to 3 decimals).
MOVE_TOLERANCE_PT = 0.05
# Fill-line characters are meant to be written over: never a collision.
WRITE_OVER = frozenset("_‗‾")
_TOKEN = re.compile(r"\n|[^\S\n]+|\S+")


@dataclass
class Resolved:
    op: TextOp
    block_id: str
    lines: list[Line]

    @property
    def bbox(self) -> Rect:
        return union([line.bbox for line in self.lines])

    @property
    def chars(self) -> list[tuple[Span, Char]]:
        return [pair for line in self.lines for pair in line.chars]


@dataclass
class PagePlan:
    removal: list[tuple[Span, Char]] = field(default_factory=list)
    fragments: list[dict] = field(default_factory=list)
    changed_regions: list[Rect] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    substituted_from: list[dict] = field(default_factory=list)
    # id(char) of a removal glyph -> the op that removes it (for the 422 of
    # `apply.execute_plan` when a glyph is still there after the redaction).
    owners: dict[int, str] = field(default_factory=dict)


# -- target resolution --------------------------------------------------------------


def _match_lines(lines: list[Line], expect: str) -> bool:
    """`expect_text` against the lines, ignorable characters left out on both
    sides: the text the user saw (`display_text`, where a U+200B run between
    two words reads as a space) or the raw glyph text (a client that echoed
    the old wire text)."""
    key = match_key(expect)
    return key == match_key("\n".join(line.display_text for line in lines)) or key == match_key(
        "\n".join(line.text for line in lines)
    )


def resolve_target(page: PageText, op: TextOp) -> Resolved:
    """The lines an op edits, verified against `expect_text` (NFC).

    First by `block_id` + `line_ids`; if those no longer hold the expected text
    the target `bbox` is the fallback locator (same number of consecutive lines
    of one block, overlapping the bbox, with the expected text). Otherwise the
    client edited a document that has changed: 409 `stale_target`.
    """
    block = page.block(op.block_id)
    if block is not None:
        by_id = {line.id: line for line in block.lines}
        lines = [by_id.get(line_id) for line_id in op.line_ids]
        if (all(line is not None for line in lines) and _match_lines(lines, op.expect_text)
                and all(abs(a - b) < 0.5 for a, b in zip(union([line.bbox for line in lines]), op.bbox))):
            return _checked(Resolved(op, block.id, lines), block.editable, block.reason)
    count = len(op.line_ids)
    matches = []
    for candidate in page.blocks:
        for start in range(0, len(candidate.lines) - count + 1):
            window = candidate.lines[start : start + count]
            if not all(intersects(line.bbox, op.bbox) for line in window):
                continue
            if _match_lines(window, op.expect_text):
                distance = sum(abs(a - b) for a, b in zip(union([line.bbox for line in window]), op.bbox))
                matches.append((distance, candidate, window))
    if matches:
        _, candidate, window = min(matches, key=lambda match: match[0])
        return _checked(Resolved(op, candidate.id, window), candidate.editable, candidate.reason)
    if count == 1:
        piece = _piece_of_line(page, op)
        if piece is not None:
            return piece
    raise errors.EngineError(
        errors.STALE_TARGET,
        "The text this edit was made on is no longer in the document",
        {"op_id": op.id},
    )


PIECE_EDGE_TOL_PT = 1.5


def _piece_of_line(page: PageText, op: TextOp) -> Resolved | None:
    """An op made on a PIECE of what is now one logical line (B1.1).

    Before B1.1 MuPDF's raw lines were the model's lines, so an op saved in a
    draft may target `'Carrier: '` alone while the model now has the joined
    `'Carrier: Premier ...'`. Such an op still resolves -- to exactly the
    characters it was made on -- when the expected text occurs in one line that
    overlaps the target bbox AND those characters span the bbox's left and right
    edges (±`PIECE_EDGE_TOL_PT`). Anything looser stays `stale_target`."""
    expect = match_key(op.expect_text)
    if not expect or "\n" in expect:
        return None
    hits: list[tuple[str, Line, bool, str | None]] = []
    for block in page.blocks:
        for line in block.lines:
            view = line.view
            text = "".join(char.c for char in view)
            if nfc(text) != text or not intersects(line.bbox, op.bbox) or expect not in text:
                continue
            pairs = line.chars
            start = text.find(expect)
            while start >= 0:
                picked = view[start : start + len(expect)]
                chosen = [pairs[i] for i in sorted({i for char in picked for i in char.raw})]
                # The piece's edges with the ignorable glyphs that travel with
                # it (a raw MuPDF line of a Docusign package starts and ends
                # with one) or without them.
                edges = [
                    (min(c.bbox[0] for _s, c in group), max(c.bbox[2] for _s, c in group))
                    for group in (chosen, [pairs[char.own] for char in picked if char.own is not None])
                    if group
                ]
                if any(abs(x0 - op.bbox[0]) <= PIECE_EDGE_TOL_PT and abs(x1 - op.bbox[2]) <= PIECE_EDGE_TOL_PT
                       for x0, x1 in edges):
                    hits.append((block.id, _sub_line(line, chosen), block.editable, block.reason))
                start = text.find(expect, start + 1)
    if len(hits) != 1:
        return None
    block_id, line, editable, reason = hits[0]
    return _checked(Resolved(op, block_id, [line]), editable, reason)


def _sub_line(line: Line, chosen: list[tuple[Span, Char]]) -> Line:
    """The chosen characters of `line` as a line of their own (same id, same
    Char objects -- the rest of the line stays "other" text)."""
    spans: list[Span] = []
    for span, char in chosen:
        if spans and spans[-1].font == span.font and spans[-1].size == span.size and spans[-1].color == span.color \
                and spans[-1].flags == span.flags and spans[-1].synthetic == span.synthetic:
            spans[-1].chars.append(char)
        else:
            spans.append(Span(span.font, span.size, span.flags, span.color, span.ascender, span.descender,
                              [char], span.bbox, span.synthetic))
    for span in spans:
        span.bbox = union([char.bbox for char in span.chars])
    return Line(id=line.id, bbox=union([char.bbox for _span, char in chosen]), direction=line.direction, spans=spans)


def _checked(resolved: Resolved, editable: bool, reason: str | None) -> Resolved:
    if not editable:
        raise errors.EngineError(
            errors.UNSUPPORTED_SPAN,
            "This text cannot be edited in place",
            {"op_id": resolved.op.id, "reason": reason},
        )
    return resolved


# -- removal -------------------------------------------------------------------------


def core_rect(span: Span, char: Char) -> Rect:
    x0, _y0, x1, _y1 = char.bbox
    inset = max(x1 - x0, 0.0) * CORE_X
    baseline = char.origin[1]
    left, right = x0 + inset, x1 - inset
    if right - left < 0.2:
        middle = (x0 + x1) / 2
        left, right = middle - 0.1, middle + 0.1
    return (left, baseline - BAND_TOP * span.size, right, baseline - BAND_BOTTOM * span.size)


# MuPDF's text redaction takes a glyph when a redaction rectangle meets the
# glyph's ascender/descender box SHRUNK to 80 % about its centre, on both axes
# -- not the whole box (`Char.bbox`, rawdict). Measured 2026-09-30 on the real
# template (ArialMT 8/9 pt, Times New Roman regular/bold 11/12/14 pt: ratio
# 0.788-0.809 at 0.1 pt steps). A band chosen in the outer 10 % of the rawdict
# box removes nothing (p.2: a 9 pt value 3 pt above a 12 pt `____` line).
HIT_SHRINK = 0.8


def hit_box(char: Char) -> Rect:
    x0, y0, x1, y1 = char.bbox
    dx = max(x1 - x0, 0.0) * (1.0 - HIT_SHRINK) / 2.0
    dy = max(y1 - y0, 0.0) * (1.0 - HIT_SHRINK) / 2.0
    return (x0 + dx, y0 + dy, x1 - dx, y1 - dy)


def _free_band(box: Rect, x_range: tuple[float, float], blockers: list[Rect]) -> tuple[float, float] | None:
    """The longest vertical interval of `box` (the target glyph's hit box)
    that no blocker box covers (within `x_range`), or None."""
    top, bottom = box[1] + 0.05, box[3] - 0.05
    covered = sorted(
        (max(top, b[1]), min(bottom, b[3]))
        for b in blockers
        if b[0] < x_range[1] and x_range[0] < b[2] and b[1] < bottom and top < b[3]
    )
    best: tuple[float, float] | None = None
    cursor = top
    for start, end in covered + [(bottom, bottom)]:
        if start - cursor >= MIN_BAND_PT and (best is None or start - cursor > best[1] - best[0]):
            best = (cursor, start)
        cursor = max(cursor, end)
    if best is None:
        return None
    return (best[0] + 0.02, best[1] - 0.02)


class _Grid:
    """Other glyphs bucketed by 20 pt rows, for neighbour lookups."""

    ROW = 20.0

    def __init__(self, pairs: list[tuple[Span, Char]]):
        self.rows: dict[int, list[tuple[Span, Char]]] = {}
        for pair in pairs:
            _span, char = pair
            for row in range(int(char.bbox[1] // self.ROW), int(char.bbox[3] // self.ROW) + 1):
                self.rows.setdefault(row, []).append(pair)

    def near(self, rect: Rect) -> list[tuple[Span, Char]]:
        found: dict[int, tuple[Span, Char]] = {}
        for row in range(int(rect[1] // self.ROW), int(rect[3] // self.ROW) + 1):
            for pair in self.rows.get(row, ()):
                found[id(pair[1])] = pair
        return list(found.values())


def removal_rects(
    targets: list[tuple[Span, Char]], others: list[tuple[Span, Char]]
) -> tuple[list[Rect], list[tuple[Span, Char]]]:
    """Redaction rectangles for `targets`, and the other glyphs they will
    unavoidably take with them (to be drawn again). Both sides are judged by
    MuPDF's hit box (`hit_box`), the rectangle always lies inside the
    target's own hit box."""
    grid = _Grid(others)
    rects: list[Rect] = []
    collateral: dict[int, tuple[Span, Char]] = {}
    for span, char in targets:
        rect = core_rect(span, char)
        near = grid.near(char.bbox)
        neighbours = [pair for pair in near if intersects(hit_box(pair[1]), rect)]
        if neighbours:
            band = _free_band(hit_box(char), (rect[0], rect[2]), [hit_box(pair[1]) for pair in near])
            if band is not None:
                rect = (rect[0], band[0], rect[2], band[1])
                neighbours = [pair for pair in neighbours if intersects(hit_box(pair[1]), rect)]
        for pair in neighbours:
            collateral[id(pair[1])] = pair
        rects.append(rect)
    return rects, list(collateral.values())


# -- layout ------------------------------------------------------------------------------


@dataclass
class Piece:
    text: str
    run: Run
    face: str  # font path
    size: float
    width: float
    space: bool


def _face(run: Run) -> str:
    return engine_fonts.face_for(run.family, run.bold, run.italic)


def _substitute(run: Run) -> str:
    return engine_fonts.font_path(_face(run))


class Fonts:
    """Which font each word of one edit is drawn in: the document's own font
    where the style is that of the text being edited and the font has every
    letter of the word, else the bundled face (`fonts`). Word by word: one new
    letter the document's subset lacks must not change the whole line."""

    def __init__(self, page: PageText | None = None, resolved: "Resolved | None" = None) -> None:
        self._spans: list[Span] = []
        self._native = page.native_fonts if page is not None else {}
        counts: dict[int, int] = {}
        for span, char in resolved.chars if resolved is not None else []:
            if not span.synthetic and not char.c.isspace() and self._native.get(span.font):
                counts[id(span)] = counts.get(id(span), 0) + 1
                if counts[id(span)] == 1:
                    self._spans.append(span)
        self._spans.sort(key=lambda span: -counts[id(span)])

    @property
    def any_native(self) -> bool:
        return bool(self._spans)

    def of_span(self, span: Span, text: str) -> str | None:
        for font in self._native.get(span.font, []):
            if font.has(text):
                return font.path
        return None

    def pick(self, run: Run, word: str) -> str:
        word = "".join(ch for ch in word if ch not in IGNORABLE)
        for span in self._spans:
            if (
                run.bold == span.bold and run.italic == span.italic
                and _family_matches(run.family, span.font)
            ):
                path = self.of_span(span, word)
                if path is not None:
                    return path
        return _substitute(run)


def _split_long(piece: Piece, width: float, scale: float) -> list[Piece]:
    parts: list[Piece] = []
    current = ""
    for ch in piece.text:
        trial = current + ch
        if current and adapter.text_length(piece.face, trial, piece.size) > width:
            parts.append(Piece(current, piece.run, piece.face, piece.size,
                               adapter.text_length(piece.face, current, piece.size), False))
            current = ch
        else:
            current = trial
    if current:
        parts.append(Piece(current, piece.run, piece.face, piece.size,
                           adapter.text_length(piece.face, current, piece.size), False))
    return parts


def layout_lines(runs: tuple[Run, ...], width: float, scale: float, fonts: Fonts | None = None) -> list[list[Piece]]:
    """Greedy word wrap of styled runs into lines no wider than `width`."""
    fonts = fonts or Fonts()
    lines: list[list[Piece]] = [[]]
    line_width = 0.0

    def trim(line: list[Piece]) -> None:
        while line and line[-1].space:
            line.pop()

    for run in runs:
        size = run.size * scale
        for match in _TOKEN.finditer(run.text):
            token = match.group(0)
            if token == "\n":
                trim(lines[-1])
                lines.append([])
                line_width = 0.0
                continue
            space = token.isspace()
            face = fonts.pick(run, token)
            piece = Piece(token, run, face, size, adapter.text_length(face, token, size), space)
            if space:
                if lines[-1]:
                    lines[-1].append(piece)
                    line_width += piece.width
                continue
            if lines[-1] and line_width + piece.width > width + 0.01:
                trim(lines[-1])
                lines.append([])
                line_width = 0.0
            if piece.width > width + 0.01:
                chunks = _split_long(piece, width, scale)
                for chunk in chunks[:-1]:
                    lines[-1].append(chunk)
                    lines.append([])
                piece = chunks[-1]
                line_width = 0.0
            lines[-1].append(piece)
            line_width += piece.width
    trim(lines[-1])
    return lines


def _line_width(line: list[Piece]) -> float:
    return sum(piece.width for piece in line)


def _line_size(line: list[Piece], fallback: float) -> float:
    return max((piece.size for piece in line), default=fallback)


def _descender(face: str) -> float:
    return abs(adapter.font_metrics(face)[1])


@dataclass
class Layout:
    fragments: list[dict]
    lines_needed: int
    lines_over: int
    needed_h_pt: float
    bottom: float
    fits_height: bool


def place(
    runs: tuple[Run, ...],
    box: Rect,
    first_baseline: float,
    gap: float | None,
    align: str,
    scale: float,
    fonts: Fonts | None = None,
) -> Layout:
    width = max(box[2] - box[0], 1.0)
    lines = layout_lines(runs, width, scale, fonts)
    fragments: list[dict] = []
    base_size = max(run.size for run in runs) * scale
    baseline = first_baseline
    last_bottom = first_baseline
    for number, line in enumerate(lines):
        size = _line_size(line, base_size)
        if number > 0:
            baseline += gap if gap is not None else DEFAULT_LINE_HEIGHT * size
        line_w = _line_width(line)
        x = box[0]
        extra_per_space = 0.0
        if align == "center":
            x = box[0] + (width - line_w) / 2
        elif align == "right":
            x = box[2] - line_w
        elif align == "justify" and number < len(lines) - 1:
            spaces = sum(1 for piece in line if piece.space)
            if spaces:
                extra_per_space = (width - line_w) / spaces
        for piece in line:
            if not piece.space:
                fragments.append(
                    {
                        "x": x,
                        "baseline": baseline,
                        "text": piece.text,
                        "font_path": piece.face,
                        "size": piece.size,
                        "color": piece.run.color,
                        "width": piece.width,
                        # Style of the run, for `tag_original_font` (2026-11-27).
                        "_family": piece.run.family,
                        "_bold": piece.run.bold,
                        "_italic": piece.run.italic,
                    }
                )
            x += piece.width + (extra_per_space if piece.space else 0.0)
        face = line[0].face if line else _substitute(runs[0])
        last_bottom = baseline + _descender(face) * size
    limit = box[3] + FIT_TOLERANCE_PT
    fits = last_bottom <= limit
    lines_over = 0
    if not fits:
        step = gap if gap is not None else DEFAULT_LINE_HEIGHT * base_size
        lines_over = max(1, int(-(-(last_bottom - limit) // max(step, 0.1))))
    return Layout(
        fragments=fragments,
        lines_needed=len(lines),
        lines_over=lines_over,
        needed_h_pt=round(last_bottom - box[1], 3),
        bottom=last_bottom,
        fits_height=fits,
    )


def fragment_band(fragment: dict) -> Rect:
    size = fragment["size"]
    inset = min(fragment["width"] * 0.05, size * 0.1)
    return (
        fragment["x"] + inset,
        fragment["baseline"] - BAND_TOP * size,
        fragment["x"] + fragment["width"] - inset,
        fragment["baseline"] - BAND_BOTTOM * size,
    )


def collisions(fragments: list[dict], grid: _Grid, occupied: list[Rect]) -> int:
    """Count other glyphs and edited text bands that the new ink would cross."""
    hit: set[int] = set()
    edited_hits = 0
    for fragment in fragments:
        band = fragment_band(fragment)
        edited_hits += sum(intersects(band, obstacle) for obstacle in occupied)
        for span, char in grid.near(band):
            if char.c.isspace() or char.c in WRITE_OVER or char.c in IGNORABLE:
                continue
            if intersects(band, core_rect(span, char)):
                hit.add(id(char))
    return len(hit) + edited_hits


def _outside_page(fragments: list[dict], page_size: tuple[float, float] | None) -> bool:
    if page_size is None:
        return False
    width, height = page_size
    for fragment in fragments:
        ascent, descent = adapter.font_metrics(fragment["font_path"])
        size = fragment["size"]
        if (fragment["x"] < -0.01 or fragment["x"] + fragment["width"] > width + 0.01
                or fragment["baseline"] - ascent * size < -0.01
                or fragment["baseline"] - descent * size > height + 0.01):
            return True
    return False


# -- per-op planning -----------------------------------------------------------------


def visible_runs(op: TextOp) -> TextOp:
    """The op with the ignorable characters (`model.IGNORABLE`) taken out of
    its runs: they are not drawn (a run may end up empty -- it then draws
    nothing). Positions of a later refusal count in this text."""
    if not any(char in IGNORABLE for run in op.runs for char in run.text):
        return op
    return dc_replace(op, runs=tuple(dc_replace(run, text=strip_ignorable(run.text)) for run in op.runs))


def check_glyphs(op: TextOp, fonts: Fonts | None = None) -> None:
    fonts = fonts or Fonts()
    for run_index, run in enumerate(op.runs):
        face = _face(run)
        # Words the document's own font draws need nothing from ours (a ☐ or ✔
        # it already has can stay).
        ours = {
            index for match in _TOKEN.finditer(run.text)
            if fonts.pick(run, match.group(0)).startswith(native_fonts.PREFIX)
            for index in range(match.start(), match.end())
        }
        for position, char in enumerate(run.text):
            if char == "\n" or char in IGNORABLE or position in ours:
                continue
            reason = engine_fonts.refusal(char, face)
            if reason is not None:
                raise errors.EngineError(
                    errors.UNDRAWABLE_CHARACTER,
                    f"{face} cannot print U+{ord(char):04X}: {reason}",
                    {
                        "op_id": op.id,
                        "run": run_index,
                        "position": position,
                        "codepoint": f"U+{ord(char):04X}",
                        "font": face,
                    },
                )


def _same_style(run: Run, span: Span) -> bool:
    color = tuple(round(c * 255) for c in run.color)
    original = ((span.color >> 16) & 255, (span.color >> 8) & 255, span.color & 255)
    return (
        abs(run.size - span.size) <= 0.05
        and run.family in (engine_fonts.suggest_family(span.font), engine_fonts.legacy_family(span.font))
        and color == original
        and run.bold == span.bold
        and run.italic == span.italic
    )


def _line_edit(resolved: Resolved, box: Rect, fonts: Fonts,
               move: tuple[float, float] | None) -> tuple[list[tuple[Span, Char]], list[dict]] | None:
    """A one-line edit as (glyphs to remove, fragments to draw), or None when
    the line has to be laid out anew (it wraps, or shares no style with the
    original).

    The unchanged beginning stays in its own glyphs. What follows the change
    has to move over, so it is drawn again -- in its own font, letter by letter
    at the distances the original line had (kerning, justified spacing). A
    moved line is the same with nothing kept in place."""
    op = resolved.op
    if len(resolved.lines) != 1 or not op.runs:
        return None
    line = resolved.lines[0]
    pairs = line.chars
    # Compared as the user sees the line (`Line.view`); each visible character
    # stands for its own glyph plus the ignorable glyphs that travel with it.
    view = line.view
    old = "".join(char.c for char in view)
    new = "".join(run.text for run in op.runs)
    if not view or "\n" in new or nfc(old) != old or nfc(new) != new:
        return None
    run_at = [run for run in op.runs for _char in run.text]
    one_style = len({dc_replace(run, text="") for run in op.runs}) == 1
    spans = [_glyph_span(pairs, char) for char in view]

    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    if one_style:
        # The kept beginning stays as it is whatever its style; the new text
        # must match the text it replaces (B1.1: a logical line may join a bold
        # label and a regular value).
        at = spans[min(prefix, len(view) - 1)]
        if at.synthetic and prefix:
            at = spans[prefix - 1]
        if not _same_style(op.runs[0], at):
            return None
        if prefix == len(old) == len(new) and move is None:
            return ([], []) if all(_same_style(op.runs[0], span) for span in line.spans if not span.synthetic) else None
    else:
        same = 0
        while same < prefix and (spans[same].synthetic or _same_style(run_at[same], spans[same])):
            same += 1
        if same < prefix or not any(_same_style(run, span) for run in op.runs for span in line.spans):
            return None  # restyled
        if prefix == len(old) == len(new) and move is None:
            return [], []
    if move is not None:
        prefix = 0
    # A kept beginning never ENDS in a space that only stands for zero-width
    # glyphs (Docusign's word gap): the new tail then starts with a REAL space
    # glyph and the zero-width glyphs go with the old tail -- otherwise
    # readers see no word break before the new text.
    while 0 < prefix < len(new) and view[prefix - 1].own is None:
        prefix -= 1
    # A word is one font: when the document's font lacks a letter of the word
    # the change is in, the whole word is drawn again, not half of it.
    if 0 < prefix < len(new) and not new[prefix].isspace() and fonts.any_native:
        begin = prefix
        while begin > 0 and not new[begin - 1].isspace():
            begin -= 1
        end = prefix
        while end < len(new) and not new[end].isspace():
            end += 1
        if begin < prefix and not fonts.pick(run_at[prefix], new[begin:end]).startswith(native_fonts.PREFIX):
            if all(_same_style(run_at[prefix], spans[i]) for i in range(begin, prefix)):
                prefix = begin
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1

    if prefix:
        # Kept: the glyphs up to the last kept visible character's own glyph;
        # the ignorable glyphs after it go with the removed tail.
        last_kept = view[prefix - 1]
        cut = last_kept.own + 1 if last_kept.own is not None else last_kept.raw[-1] + 1
    else:
        cut = 0
    x = pairs[cut][1].origin[0] if cut < len(pairs) else pairs[-1][1].bbox[2]
    baseline = line.baseline
    if move is not None:
        x += box[0] - resolved.bbox[0]
        baseline += box[1] - resolved.bbox[1]
    removal = pairs[cut:]
    if prefix == len(new):
        return removal, []

    def original_advance(index: int) -> float | None:
        """From this visible character to the next one in the original line."""
        here, after = view[index].own, view[index + 1].own if index + 1 < len(view) else None
        if here is None or after is None or pairs[here][0].synthetic or pairs[after][0].synthetic:
            return None
        gap = pairs[after][1].origin[0] - pairs[here][1].origin[0]
        # A tab or a column gap is a place on the page, not letter spacing.
        return gap if 0 < gap <= WIDEST_ADVANCE * pairs[here][0].size else None

    # Per character: its run, its font, how far to the next one.
    letters: list[tuple[str, Run, str, float]] = []
    for match in re.finditer(r"\s+|\S+", new[prefix:]):
        start, end = prefix + match.start(), prefix + match.end()
        for begin, stop in _by_run(run_at, start, end):
            run, word = run_at[begin], new[begin:stop]
            at = begin - len(new) + len(old)
            kept_word = begin >= len(new) - suffix
            path = None
            if kept_word and not spans[at].synthetic and _same_style(run, spans[at]):
                path = fonts.of_span(spans[at], word)
            path = path or fonts.pick(run, word)
            for index in range(begin, stop):
                advance = None
                at = index - len(new) + len(old)
                if index >= len(new) - suffix and path.startswith(native_fonts.PREFIX) and _same_style(run, spans[at]):
                    advance = original_advance(at)
                if advance is None:
                    advance = adapter.text_length(path, new[index], run.size)
                letters.append((new[index], run, path, advance))

    fragments: list[dict] = []
    for char, run, path, advance in letters:
        last = fragments[-1] if fragments else None
        if last is None or last["font_path"] != path or last["_run"] is not run:
            last = {
                "x": x, "baseline": baseline, "text": "", "font_path": path, "size": run.size, "color": run.color,
                "width": 0.0, "_run": run,
            }
            if path.startswith(native_fonts.PREFIX):
                last["advances"] = []
            fragments.append(last)
        last["text"] += char
        if "advances" in last:
            last["advances"].append(advance)
        last["width"] += advance
        x += advance
    if x > box[2] + (0.05 if op.fit == "preserve" else FIT_TOLERANCE_PT) and new != old:
        return None
    anchor = _anchor(pairs[:cut]) if cut else None
    for fragment in fragments:
        run = fragment.pop("_run")
        if not fragment["font_path"].startswith(native_fonts.PREFIX):
            # The font program itself may still be loadable (2026-11-27).
            span = next((s for s in line.spans if not s.synthetic and _same_style(run, s)
                         and _family_matches(run.family, s.font)), None)
            if span is not None:
                fragment["src_font"] = span.font
                fragment["_op"] = op.id
        if anchor is not None:
            fragment["anchor"] = anchor
    # A fragment of spaces only draws nothing.
    return removal, [fragment for fragment in fragments if fragment["text"].strip() or len(fragments) == 1]


def _by_run(run_at: list[Run], start: int, end: int) -> list[tuple[int, int]]:
    out, begin = [], start
    for index in range(start + 1, end + 1):
        if index == end or run_at[index] is not run_at[begin]:
            out.append((begin, index))
            begin = index
    return out


def _family_matches(family: str, original_font: str) -> bool:
    """Is `family` what the editor offers by default for `original_font`?
    True means the user kept the font (did not pick another family), so the
    original font may be reused for the new text."""
    if not original_font or original_font.startswith("SWM"):
        return False  # an earlier edit's substitute face, not an original
    return family in (
        engine_fonts.suggest_family(original_font),
        engine_fonts.legacy_family(original_font),
    )


def _dominant_span(resolved: Resolved) -> Span | None:
    """The span most of the replaced visible glyphs belong to."""
    counts: dict[str, int] = {}
    first: dict[str, Span] = {}
    for span, char in resolved.chars:
        if span.synthetic or char.c.isspace() or char.c in IGNORABLE:
            continue
        counts[span.font] = counts.get(span.font, 0) + 1
        first.setdefault(span.font, span)
    if not counts:
        return None
    return first[max(counts, key=counts.get)]


def tag_original_font(fragments: list[dict], resolved: Resolved, op_id: str) -> None:
    """Mark the fragments of a whole-block rewrite whose style matches the text
    they replace with `src_font`, so the adapter can reuse the original font
    (2026-11-27). Untagged fragments keep the substitute face."""
    span = _dominant_span(resolved)
    if span is None:
        return
    for fragment in fragments:
        if fragment["font_path"].startswith(native_fonts.PREFIX):
            continue  # already in the document's own font
        if (
            fragment.get("_bold") == span.bold
            and fragment.get("_italic") == span.italic
            and _family_matches(fragment.get("_family", ""), span.font)
        ):
            fragment["src_font"] = span.font
            fragment["_op"] = op_id


def _glyph_span(pairs: list[tuple[Span, Char]], char: ViewChar) -> Span:
    """The span of the glyph a visible character stands for (its own glyph,
    or the first of the ignorable glyphs a view space stands for)."""
    return pairs[char.own if char.own is not None else char.raw[0]][0]


def _anchor(kept: list[tuple[Span, Char]]) -> dict | None:
    """The last kept glyph that the content stream really paints (not a
    synthetic join space, not whitespace, not an ignorable glyph): the new
    tail is spliced into the content right after it (QA 2026-09-30, defect 1)."""
    for span, char in reversed(kept):
        if span.synthetic or char.c.isspace() or char.c in IGNORABLE:
            continue
        return {"c": char.c, "origin": (char.origin[0], char.origin[1])}
    return None


def _gap(resolved: Resolved, op: TextOp) -> float | None:
    if op.line_height is not None:
        return None  # per line: line_height * size (handled by caller via scale)
    lines = resolved.lines
    if len(lines) >= 2:
        return max(lines[1].baseline - lines[0].baseline, 1.0)
    return None


def moved_by(op: TextOp, target_bbox: Rect) -> tuple[float, float] | None:
    """(dx, dy) when the op's box puts the block somewhere else (✥ Move), else
    None. Only the box's top-left counts: a box grown to the right or down is a
    reflow, not a move."""
    if op.box is None:
        return None
    dx = op.box[0] - target_bbox[0]
    dy = op.box[1] - target_bbox[1]
    if abs(dx) <= MOVE_TOLERANCE_PT and abs(dy) <= MOVE_TOLERANCE_PT:
        return None
    return dx, dy


def _check_move(op: TextOp, move: tuple[float, float], target_bbox: Rect, fragments: list[dict]) -> None:
    """Verify that the new text starts at the requested horizontal offset."""
    if not fragments or op.align != "left":
        return
    dx, dy = move
    first = fragments[0]
    if abs(first["x"] - (target_bbox[0] + dx)) > 0.01:
        raise errors.EngineError(
            errors.TEXT_MOVE_NOT_APPLIED,
            "The text block could not be moved",
            {"op_id": op.id, "dx": round(dx, 3), "dy": round(dy, 3)},
        )


def plan_replace(resolved: Resolved, grid: _Grid, plan: PagePlan, page_size: tuple[float, float],
                 occupied: list[Rect], page: PageText | None = None) -> None:
    op = resolved.op = visible_runs(resolved.op)
    fonts = Fonts(page, resolved)
    check_glyphs(op, fonts)
    target_bbox = resolved.bbox
    first_baseline = resolved.lines[0].baseline
    if op.box is not None:
        box = op.box
        first_baseline += box[1] - target_bbox[1]
    else:
        box = target_bbox
    move = moved_by(op, target_bbox)
    if move is not None and page_size is not None:
        width, height = page_size
        if box[0] < -0.5 or box[1] < -0.5 or box[2] > width + 0.5 or box[3] > height + 0.5:
            raise errors.EngineError(
                errors.OP_OUTSIDE_PAGE, "The moved text would reach outside the page", {"op_id": op.id}
            )

    partial = None if op.align != "left" or op.line_height is not None else _line_edit(resolved, box, fonts, move)
    if partial is not None:
        removal, fragments = partial
        crossing = collisions(fragments, grid, occupied)
        if _outside_page(fragments, page_size) or (crossing and op.fit == "shrink"):
            # 2026-11-27: a tail that would touch a neighbour is not refused
            # outright when the user allowed shrinking -- the whole block is
            # laid out again below (smaller if need be).
            partial = None
    if partial is not None:
        if crossing and op.fit != "overflow":
            raise errors.EngineError(
                errors.TEXT_OVERFLOW,
                "The new text would overlap other text on the page",
                {"op_id": op.id, "reason": "collision", "lines_over": 0},
            )
        if crossing:
            plan.warnings.append(
                {"op_id": op.id, "code": errors.TEXT_OVERFLOW, "lines_over": 0, "collisions": crossing}
            )
        if move is not None:
            _check_move(op, move, target_bbox, fragments)
        plan.removal.extend(removal)
        plan.fragments.extend(fragments)
        _record(plan, op, resolved, target_bbox, fragments)
        return

    gap = _gap(resolved, op)
    scale = 1.0
    while True:
        line_gap = gap * scale if gap is not None else None
        if op.line_height is not None:
            line_gap = op.line_height * max(run.size for run in op.runs) * scale
        result = place(op.runs, box, first_baseline, line_gap, op.align, scale, fonts)
        crossing = collisions(result.fragments, grid, occupied)
        outside = _outside_page(result.fragments, page_size)
        exceeds_layout = op.fit == "preserve" and (
            result.lines_needed > len(resolved.lines) or
            any(f["x"] < box[0] - 0.05 or f["x"] + f["width"] > box[2] + 0.05 for f in result.fragments)
        )
        if result.fits_height and not crossing and not outside and not exceeds_layout:
            break
        if op.fit == "overflow" and not outside:
            plan.warnings.append(
                {
                    "op_id": op.id,
                    "code": errors.TEXT_OVERFLOW,
                    "lines_over": result.lines_over,
                    "collisions": crossing,
                }
            )
            break
        smallest = min(run.size for run in op.runs) * scale
        if op.fit == "shrink" and smallest - SHRINK_STEP_PT >= SHRINK_MIN_PT:
            scale = (smallest - SHRINK_STEP_PT) / min(run.size for run in op.runs)
            continue
        if op.fit == "shrink":
            # 2026-12-01 (fix 1): an edit that only needs more ROOM is never
            # refused. Even the smallest size does not fit the box: set the
            # text at its own size again, wrapped at the box's right edge (the
            # editor sends a box widened to the page margin). When that
            # touches no other text and stays on the page it is written, with
            # a warning. A real overlap with other text, or text that would
            # leave the page, is still refused below.
            full_gap = gap
            if op.line_height is not None:
                full_gap = op.line_height * max(run.size for run in op.runs)
            full = place(op.runs, box, first_baseline, full_gap, op.align, 1.0, fonts)
            if not collisions(full.fragments, grid, occupied) and not _outside_page(full.fragments, page_size):
                result, scale = full, 1.0
                plan.warnings.append(
                    {"op_id": op.id, "code": errors.TEXT_OVERFLOW, "lines_over": full.lines_over, "collisions": 0}
                )
                break
        details = {"op_id": op.id, "lines_over": result.lines_over, "needed_h_pt": result.needed_h_pt}
        if outside:
            details["reason"] = "page_edge"
        elif crossing:
            details["reason"] = "collision"
        elif exceeds_layout:
            details["reason"] = "layout"
        raise errors.EngineError(errors.TEXT_OVERFLOW, "The new text does not fit its box", details)
    if move is not None:
        _check_move(op, move, target_bbox, result.fragments)
    if scale != 1.0:
        plan.warnings.append({"op_id": op.id, "code": "text_shrunk", "size_scale": round(scale, 4)})
    tag_original_font(result.fragments, resolved, op.id)
    plan.removal.extend(resolved.chars)
    plan.fragments.extend(result.fragments)
    _record(plan, op, resolved, target_bbox, result.fragments)


def _record(plan: PagePlan, op: TextOp, resolved: Resolved, target_bbox: Rect, fragments: list[dict]) -> None:
    rects = [target_bbox]
    for fragment in fragments:
        if op.fit == "preserve":
            fragment["layout_right"] = (op.box or target_bbox)[2]
        size = fragment["size"]
        rects.append(
            (
                fragment["x"],
                fragment["baseline"] - size,
                fragment["x"] + fragment["width"],
                fragment["baseline"] + 0.3 * size,
            )
        )
    plan.changed_regions.append(union(rects))
    spans = {span.font for span, _char in resolved.chars}
    for run in op.runs:
        for original in sorted(spans):
            plan.substituted_from.append({"op_id": op.id, "family": run.family, "original_font": original})
            break


def _ink_after(item: Resolved, plan: PagePlan) -> tuple[list[Rect], list[Rect]]:
    """Original glyphs kept in place and newly drawn ink, in final page coordinates."""
    removed = {id(char) for _span, char in plan.removal}
    kept = [core_rect(span, char) for span, char in item.chars if id(char) not in removed
            and not char.c.isspace() and char.c not in WRITE_OVER and char.c not in IGNORABLE]
    written = [fragment_band(fragment) for fragment in plan.fragments if fragment["text"].strip()]
    return kept, written


def _check_edited_neighbors(replacements: list[Resolved], plans: dict[str, PagePlan],
                            grid: _Grid, size: tuple[float, float], page: PageText) -> None:
    # A neighboring edit can keep part of its original line, move it away, or
    # introduce new ink. Resolve those final positions before checking overlap.
    ink = {item.op.id: _ink_after(item, plans[item.op.id]) for item in replacements}
    for item in sorted(replacements, key=lambda entry: entry.op.fit != "shrink"):
        own = ink[item.op.id][1]
        if not own:
            continue
        area = union(own)
        obstacles = []
        for neighbor in replacements:
            if item is neighbor:
                continue
            kept, written = ink[neighbor.op.id]
            bands = kept if neighbor.op.fit == "overflow" else kept + written
            obstacles.extend(bands)
        nearby = [band for band in obstacles if intersects(area, band)]
        if not nearby or not any(intersects(band, other) for band in own for other in nearby):
            continue
        revised = PagePlan()
        plan_replace(item, grid, revised, size, obstacles, page)
        plans[item.op.id] = revised
        ink[item.op.id] = _ink_after(item, revised)


def plan_page(page: PageText, ops: list[TextOp]) -> PagePlan:
    """Resolve and lay out every op of one page, or raise the first refusal."""
    if page.scanned:
        raise errors.EngineError(
            errors.SCANNED_PAGE_NOT_EDITABLE,
            "This page is a scanned image; its text cannot be edited (OCR is a separate feature)",
            {"op_id": ops[0].id if ops else None},
        )
    resolved: list[Resolved] = []
    claimed: dict[str, str] = {}
    for op in ops:
        target = resolve_target(page, op)
        for line in target.lines:
            if line.id in claimed:
                raise errors.EngineError(
                    errors.DUPLICATE_TARGET,
                    "Two edits target the same line",
                    {"op_id": op.id, "other_op_id": claimed[line.id]},
                )
            claimed[line.id] = op.id
        resolved.append(target)
    target_ids = {id(char) for item in resolved for _span, char in item.chars}
    others = [
        pair for _block, line in page.all_lines() for pair in line.chars if id(pair[1]) not in target_ids
    ]
    grid = _Grid(others)
    size = (page.width, page.height)
    plans = {}
    replacements = []
    for item in resolved:
        part = plans[item.op.id] = PagePlan()
        if item.op.kind == "text.delete":
            part.removal.extend(item.chars)
            part.changed_regions.append(item.bbox)
        else:
            replacements.append(item)
            plan_replace(item, grid, part, size, [], page)
    if len(replacements) > 1:
        _check_edited_neighbors(replacements, plans, grid, size, page)
    plan = PagePlan()
    for op_id, part in plans.items():
        plan.removal.extend(part.removal)
        plan.fragments.extend(part.fragments)
        plan.changed_regions.extend(part.changed_regions)
        plan.warnings.extend(part.warnings)
        plan.substituted_from.extend(part.substituted_from)
        plan.owners.update({id(char): op_id for _span, char in part.removal})
    return plan
