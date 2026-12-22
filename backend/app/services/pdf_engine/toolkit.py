"""The standalone PDF tools (merge, split, watermark, protect ...).

The second and last module that imports PyMuPDF (see `adapter`). Pure
functions: bytes in, bytes out. Nothing is stored and no contract is touched.

* A tool that changes a document keeps what the document says about itself and
  moves only its modified date; a tool that makes a new document (merge,
  pictures to PDF) gives it metadata of its own (`pdf_metadata`).
* Text is drawn by `_stamp` on an overlay page of the DISPLAYED size, so a
  page with /Rotate or a CropBox gets it upright and in the right place.
* A password-protected or restricted file is refused by every tool except
  `unlock`, which needs its password: no tool quietly drops a restriction.
"""
from __future__ import annotations

import contextlib
import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import pymupdf
from PIL import Image, ImageOps

from app.core.exceptions import AppError
from app.services import pdf_metadata
from app.services.fonts import EMBEDDED_FONT_FILES
from app.services.pdf_engine.adapter import LOCK, read_info, write_info

MAX_PAGES = 3000
MAX_IMAGE_PAGES = 200
MAX_PARTS = 500
MAX_IMAGE_PIXELS = 60_000_000
MM = 72 / 25.4
PAGE_SIZES = {"a4": (595.28, 841.89), "letter": (612.0, 792.0), "legal": (612.0, 1008.0),
              "a3": (841.89, 1190.55), "a5": (419.53, 595.28)}


class ToolError(AppError):
    """Something about the file or the options the user can fix."""

    status_code = 422
    code = "tool_refused"


@dataclass
class Output:
    data: bytes
    suffix: str  # added to the first file's name: "contract-merged"
    ext: str = "pdf"
    notes: list[str] = field(default_factory=list)

    @property
    def media_type(self) -> str:
        return {"pdf": "application/pdf", "zip": "application/zip", "txt": "text/plain; charset=utf-8",
                "jpg": "image/jpeg", "png": "image/png"}[self.ext]


@dataclass
class Source:
    name: str
    data: bytes


# -- opening and saving --------------------------------------------------------------


@contextlib.contextmanager
def _open(source: Source):
    with LOCK:
        try:
            doc = pymupdf.open(stream=source.data, filetype="pdf")
        except Exception as exc:  # noqa: BLE001 - MuPDF raises several types
            raise ToolError(f"“{source.name}” could not be opened: it is damaged or not a PDF.") from exc
        try:
            if doc.needs_pass or (doc.metadata or {}).get("encryption"):
                raise ToolError(f"“{source.name}” is protected with a password. Use Unlock first.",
                                {"reason": "protected"})
            if doc.page_count == 0:
                raise ToolError(f"“{source.name}” has no pages.")
            if doc.page_count > MAX_PAGES:
                raise ToolError(f"“{source.name}” has {doc.page_count} pages; the limit is {MAX_PAGES}.")
            yield doc
        finally:
            doc.close()


def _notes(doc) -> list[str]:
    """What the user should know about changing this file."""
    for page in doc:
        for widget in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]) or []:
            if doc.xref_get_key(widget.xref, "V")[0] not in ("null", ""):
                return ["This file carried a digital signature. Any change makes that signature invalid."]
    return []


def _save(doc, info: pdf_metadata.DocInfo | None = None, **options) -> bytes:
    """`info=None`: the same document, changed now."""
    write_info(doc, info or pdf_metadata.revised(read_info(doc)))
    return doc.tobytes(**{"garbage": 3, "deflate": True, **options})


def _pdf(doc, suffix: str, notes: list[str] | None = None, **save) -> Output:
    return Output(_save(doc, **save), suffix, notes=notes or [])


def _zip(files: list[tuple[str, bytes]], suffix: str, notes: list[str] | None = None) -> Output:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return Output(buffer.getvalue(), suffix, "zip", notes or [])


def stem(name: str) -> str:
    base = " ".join(re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", name).split())
    base = re.sub(r"\.pdf$", "", base, flags=re.IGNORECASE).strip(" .")
    return base[:120] or "document"


# -- page lists ----------------------------------------------------------------------


def parse_groups(text: str, count: int) -> list[list[int]]:
    """"1-3, 5, 8-" -> [[0,1,2],[4],[7..]]. Blank or "all" -> every page."""
    text = (text or "").strip().lower()
    if text in ("", "all"):
        return [list(range(count))]
    groups: list[list[int]] = []
    for part in re.split(r"[,;\s]+", re.sub(r"\s*[-–]\s*", "-", text)):
        if not part:
            continue
        match = re.fullmatch(r"(\d+)?(-)?(\d+)?", part)
        if not match or not (match[1] or match[3]):
            raise ToolError(f"“{part}” is not a page or a range. Write pages like 1-3, 5, 8.")
        first = int(match[1] or 1)
        last = int(match[3] or count) if match[2] else first
        if not (1 <= first <= count and 1 <= last <= count):
            raise ToolError(f"“{part}”: this file has pages 1 to {count}.")
        step = 1 if last >= first else -1
        groups.append([n - 1 for n in range(first, last + step, step)])
    return groups


def parse_pages(text: str, count: int) -> list[int]:
    return [index for group in parse_groups(text, count) for index in group]


def _page_set(options: dict, count: int) -> list[int]:
    return sorted(set(parse_pages(options.get("pages", ""), count)))


# -- drawing over pages --------------------------------------------------------------


def _font(bold: bool = False) -> pymupdf.Font:
    return pymupdf.Font(fontfile=str(EMBEDDED_FONT_FILES["LiberationSans-Bold" if bold else "LiberationSans"]))


def _color(value: str) -> tuple[float, float, float]:
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _check_drawable(font: pymupdf.Font, text: str) -> None:
    for char in text:
        if not font.has_glyph(ord(char)):
            raise ToolError(f"The character “{char}” cannot be printed with this font.")


def _stamp(doc, pages: list[int], draw: Callable, *, under: bool = False) -> None:
    """`draw(overlay_page, index)` on a blank page of the displayed size, laid
    over (or under) every page of `pages`."""
    layer = pymupdf.open()
    try:
        for index in pages:
            rect = doc[index].rect
            draw(layer.new_page(width=rect.width, height=rect.height), index)
        layer.subset_fonts()
        for position, index in enumerate(pages):
            page = doc[index]
            # Drawn with /Rotate off: MuPDF misplaces it on a page that is both
            # rotated and cropped.
            turn = page.rotation
            page.set_rotation(0)
            page.show_pdf_page(page.rect, layer, position, keep_proportion=False, overlay=not under, rotate=turn)
            page.set_rotation(turn)
    finally:
        layer.close()


def _place(page, text: str, font: pymupdf.Font, *, size: float, position: str, margin: float,
           color: str, line: int = 0) -> None:
    vertical, horizontal = position.split("-")
    width = font.text_length(text, size)
    x = {"left": margin, "center": (page.rect.width - width) / 2,
         "right": page.rect.width - margin - width}[horizontal]
    y = margin + size * (0.8 + 1.2 * line) if vertical == "top" else page.rect.height - margin - size * 1.2 * line
    writer = pymupdf.TextWriter(page.rect)
    writer.append((x, y), text, font=font, fontsize=size)
    writer.write_text(page, color=_color(color))


# -- tools ---------------------------------------------------------------------------


def merge(files: list[Source], options: dict) -> Output:
    notes: list[str] = []
    out = pymupdf.open()
    with LOCK:
        try:
            outline: list[list] = []
            if options.get("mode") == "alternate":
                with contextlib.ExitStack() as stack:
                    docs = [stack.enter_context(_open(source)) for source in files]
                    for doc in docs:
                        notes += _notes(doc)
                    for index in range(max(doc.page_count for doc in docs)):
                        for doc in docs:
                            if index < doc.page_count:
                                out.insert_pdf(doc, from_page=index, to_page=index)
            else:
                for source in files:
                    with _open(source) as doc:
                        notes += _notes(doc)
                        if options.get("bookmarks", True):
                            outline.append([1, stem(source.name), out.page_count + 1])
                            outline += [[level + 1, title, page + out.page_count]
                                        for level, title, page in doc.get_toc() if page > 0]
                        out.insert_pdf(doc)
            if outline:
                out.set_toc(outline)
            title = (options.get("title") or "").strip() or stem(files[0].name)
            info = pdf_metadata.fresh(title)
            return Output(_save(out, info), "merged", notes=sorted(set(notes)))
        finally:
            out.close()


def organize(files: list[Source], options: dict) -> Output:
    """`order`: [{page: 1-based, rotate: 0/90/180/270}] -- what the grid shows."""
    order = options["order"]
    with _open(files[0]) as doc:
        notes = _notes(doc)
        if any(item["page"] > doc.page_count for item in order):
            raise ToolError(f"This file has pages 1 to {doc.page_count}.")
        doc.select([item["page"] - 1 for item in order])
        if len({item["page"] for item in order}) != len(order):
            # A repeated page is ONE object after `select`: give each its own.
            for index in range(doc.page_count):
                doc.fullcopy_page(index)
            count = doc.page_count // 2
            doc.select(list(range(count, 2 * count)))
        for index, item in enumerate(order):
            if item.get("rotate"):
                doc[index].set_rotation((doc[index].rotation + item["rotate"]) % 360)
        return _pdf(doc, "organized", notes)


def extract(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        doc.select(parse_pages(options["pages"], doc.page_count))
        return _pdf(doc, "pages", notes)


def delete_pages(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        gone = set(parse_pages(options["pages"], doc.page_count))
        keep = [index for index in range(doc.page_count) if index not in gone]
        if not keep:
            raise ToolError("That would delete every page. Keep at least one.")
        doc.select(keep)
        return _pdf(doc, "edited", notes)


def _split_groups(doc, options: dict) -> list[tuple[str, list[int]]]:
    count, mode = doc.page_count, options.get("mode", "ranges")
    if mode == "every":
        size = options["every"]
        groups = [list(range(i, min(i + size, count))) for i in range(0, count, size)]
    elif mode == "bookmarks":
        starts = [(page - 1, title) for level, title, page in doc.get_toc() if level == 1 and page > 0]
        starts = sorted({page: title for page, title in reversed(starts)}.items())
        if not starts:
            raise ToolError("This file has no bookmarks to split at.")
        if starts[0][0] > 0:
            starts.insert(0, (0, "Start"))
        ends = [page for page, _ in starts[1:]] + [count]
        return [(f"{number:02d} {stem(title)[:60]}", list(range(page, end)))
                for number, ((page, title), end) in enumerate(zip(starts, ends), 1)]
    elif mode == "text":
        needle = options["text"].strip()
        if not needle:
            raise ToolError("Write the text that starts each new file.")
        starts = [page.number for page in doc if page.search_for(needle)]
        if not starts:
            raise ToolError(f"“{needle}” was not found in this file.")
        starts = sorted({0, *starts})
        groups = [list(range(a, b)) for a, b in zip(starts, starts[1:] + [count])]
    else:
        groups = parse_groups(options["pages"], count)
    label = lambda g: f"page {g[0] + 1}" if len(g) == 1 else f"pages {g[0] + 1}-{g[-1] + 1}"  # noqa: E731
    return [(f"{number:02d} {label(group)}", group) for number, group in enumerate(groups, 1)]


def split(files: list[Source], options: dict) -> Output:
    source = files[0]
    with _open(source) as doc:
        notes = _notes(doc)
        groups = _split_groups(doc, options)
    if len(groups) > MAX_PARTS:
        raise ToolError(f"That makes {len(groups)} files; the limit is {MAX_PARTS}.")
    parts = []
    for label, group in groups:
        with _open(source) as doc:
            doc.select(group)
            parts.append((f"{stem(source.name)} - {label}.pdf", _save(doc)))
    return _zip(parts, "split", notes)


def rotate(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        for index in _page_set(options, doc.page_count):
            doc[index].set_rotation((doc[index].rotation + options["angle"]) % 360)
        return _pdf(doc, "rotated", notes)


def crop(files: list[Source], options: dict) -> Output:
    left, top, right, bottom = (options.get(k, 0) * MM for k in ("left", "top", "right", "bottom"))
    with _open(files[0]) as doc:
        notes = _notes(doc)
        for index in _page_set(options, doc.page_count):
            page = doc[index]
            shown = page.rect
            box = pymupdf.Rect(left, top, shown.width - right, shown.height - bottom)
            if box.width < 36 or box.height < 36:
                raise ToolError(f"Those margins leave nothing of page {index + 1}.")
            inner = box * page.derotation_matrix
            inner.normalize()
            origin = page.cropbox.tl
            page.set_cropbox(pymupdf.Rect(inner) + (origin.x, origin.y, origin.x, origin.y))
        notes.append("Cropping hides the edges; it does not delete what is there.")
        return _pdf(doc, "cropped", notes)


def _redrawn(source: Source, build: Callable, suffix: str) -> Output:
    """A tool that draws the old pages onto new ones. Fields and comments are
    baked in first: they cannot travel to a page of another size."""
    with _open(source) as doc:
        notes = _notes(doc)
        info = pdf_metadata.revised(read_info(doc))
        xmp = doc.get_xml_metadata()
        if doc.is_form_pdf or doc.has_annots():
            doc.bake()
            notes.append("Form fields and comments became part of the page.")
        out = pymupdf.open()
        try:
            build(doc, out)
            if xmp:
                out.set_xml_metadata(xmp)
            return Output(_save(out, info), suffix, notes=notes)
        finally:
            out.close()


def split_half(files: list[Source], options: dict) -> Output:
    sideways = options.get("direction") == "horizontal"

    def build(doc, out):
        for page in doc:
            full = page.rect
            halves = (
                [(0, 0, full.width, full.height / 2), (0, full.height / 2, full.width, full.height)]
                if sideways else
                [(0, 0, full.width / 2, full.height), (full.width / 2, 0, full.width, full.height)]
            )
            for half in halves:
                _draw_page(out, None, page, clip=pymupdf.Rect(half))

    return _redrawn(files[0], build, "halves")


def _draw_page(out, target: tuple | None, page, clip=None, onto=None) -> None:
    """Draw `page` as it is DISPLAYED into `target` (a rect on `onto`), or on a
    new page exactly its size."""
    shown = clip or page.rect
    if onto is None:
        onto = out.new_page(width=shown.width, height=shown.height)
        target = onto.rect
    if not page.get_contents():
        return
    turn = page.rotation
    inner = pymupdf.Rect(shown) * page.derotation_matrix
    inner.normalize()
    page.set_rotation(0)
    try:
        onto.show_pdf_page(target, page.parent, page.number, clip=inner, rotate=-turn)
    finally:
        page.set_rotation(turn)


def resize(files: list[Source], options: dict) -> Output:
    width, height = PAGE_SIZES[options["size"]]
    margin = options.get("margin", 0) * MM

    def build(doc, out):
        for page in doc:
            w, h = (height, width) if page.rect.width > page.rect.height else (width, height)
            onto = out.new_page(width=w, height=h)
            _draw_page(out, pymupdf.Rect(margin, margin, w - margin, h - margin), page, onto=onto)

    return _redrawn(files[0], build, "resized")


def n_up(files: list[Source], options: dict) -> Output:
    per_sheet = options["per_sheet"]
    cols, rows = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[per_sheet]
    short, long = PAGE_SIZES[options.get("size", "letter")]
    width, height = (long, short) if cols > rows else (short, long)
    gap = 12

    def build(doc, out):
        cell_w = (width - gap * (cols + 1)) / cols
        cell_h = (height - gap * (rows + 1)) / rows
        sheet = None
        for page in doc:
            slot = page.number % per_sheet
            if slot == 0:
                sheet = out.new_page(width=width, height=height)
            x = gap + (slot % cols) * (cell_w + gap)
            y = gap + (slot // cols) * (cell_h + gap)
            _draw_page(out, pymupdf.Rect(x, y, x + cell_w, y + cell_h), page, onto=sheet)

    return _redrawn(files[0], build, f"{per_sheet}-per-sheet")


def page_numbers(files: list[Source], options: dict) -> Output:
    font, start = _font(), options.get("start", 1)
    with _open(files[0]) as doc:
        notes = _notes(doc)
        pages = _page_set(options, doc.page_count)
        total = start + len(pages) - 1

        def draw(page, index):
            number = start + pages.index(index)
            text = {"n": f"{number}", "page_n": f"Page {number}", "n_of": f"{number} / {total}",
                    "page_n_of": f"Page {number} of {total}"}[options.get("format", "n")]
            _place(page, text, font, size=options.get("font_size", 11), margin=28,
                   position=options.get("position", "bottom-center"), color=options.get("color", "#000000"))

        _stamp(doc, pages, draw)
        return _pdf(doc, "numbered", notes)


def header_footer(files: list[Source], options: dict) -> Output:
    font = _font()
    cells = [(where, options.get(where.replace("-", "_"), "").strip())
             for where in ("top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right")]
    cells = [(where, text) for where, text in cells if text]
    if not cells:
        raise ToolError("Write at least one header or footer text.")
    for _, text in cells:
        _check_drawable(font, text)
    with _open(files[0]) as doc:
        notes = _notes(doc)
        total = doc.page_count

        def draw(page, index):
            for where, text in cells:
                text = text.replace("{page}", str(index + 1)).replace("{pages}", str(total))
                _place(page, text, font, size=options.get("font_size", 10), margin=28, position=where,
                       color=options.get("color", "#000000"))

        _stamp(doc, _page_set(options, total), draw)
        return _pdf(doc, "header-footer", notes)


def bates(files: list[Source], options: dict) -> Output:
    font = _font()
    prefix, ending = options.get("prefix", ""), options.get("suffix", "")
    _check_drawable(font, prefix + ending)
    number = options.get("start", 1)
    done: list[tuple[str, bytes]] = []
    notes: list[str] = []
    for source in files:
        with _open(source) as doc:
            notes += _notes(doc)
            first = number

            def draw(page, index, first=first):
                _place(page, f"{prefix}{first + index:0{options.get('digits', 6)}d}{ending}", font,
                       size=options.get("font_size", 10), margin=28,
                       position=options.get("position", "bottom-right"), color=options.get("color", "#000000"))

            _stamp(doc, list(range(doc.page_count)), draw)
            number += doc.page_count
            done.append((source.name, _save(doc)))
    notes = sorted(set(notes))
    if len(done) == 1:
        return Output(done[0][1], "bates", notes=notes)
    return _zip([(f"{i:02d} {stem(name)}-bates.pdf", data) for i, (name, data) in enumerate(done, 1)], "bates", notes)


def watermark(files: list[Source], options: dict) -> Output:
    font = _font(bold=True)
    text = options["text"].strip()
    if not text:
        raise ToolError("Write the watermark text.")
    _check_drawable(font, text)
    size, angle = options.get("font_size", 60), options.get("angle", 45)
    with _open(files[0]) as doc:
        notes = _notes(doc)

        def draw(page, _index):
            center = pymupdf.Point(page.rect.width / 2, page.rect.height / 2)
            width = font.text_length(text, size)
            room = (page.rect.width ** 2 + page.rect.height ** 2) ** 0.5 if angle % 90 else page.rect.width
            fitted = min(size, size * room * 0.8 / width)
            width *= fitted / size
            writer = pymupdf.TextWriter(page.rect)
            writer.append((center.x - width / 2, center.y + fitted * 0.35), text, font=font, fontsize=fitted)
            writer.write_text(page, color=_color(options.get("color", "#b42318")),
                              opacity=options.get("opacity", 25) / 100,
                              morph=(center, pymupdf.Matrix(angle)))

        _stamp(doc, _page_set(options, doc.page_count), draw, under=options.get("layer") == "under")
        return _pdf(doc, "watermarked", notes)


def protect(files: list[Source], options: dict) -> Output:
    opening, owner = options.get("open_password", ""), options.get("owner_password", "")
    if not opening and not owner:
        raise ToolError("Write a password to open the file, or one that locks its permissions.")
    if owner and owner == opening:
        raise ToolError("The two passwords must be different.")
    if any(len(p.encode("utf-8")) > 127 for p in (opening, owner)):
        raise ToolError("That password is too long.")
    allowed = pymupdf.PDF_PERM_ACCESSIBILITY
    for option, bits in (("allow_print", pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ),
                         ("allow_copy", pymupdf.PDF_PERM_COPY),
                         ("allow_edit", pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE
                          | pymupdf.PDF_PERM_FORM | pymupdf.PDF_PERM_ASSEMBLE)):
        if options.get(option, True):
            allowed |= bits
    with _open(files[0]) as doc:
        notes = _notes(doc)
        return _pdf(doc, "protected", notes, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                    user_pw=opening, owner_pw=owner or opening, permissions=allowed)


_FULL = (pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE
         | pymupdf.PDF_PERM_FORM | pymupdf.PDF_PERM_ASSEMBLE)


def unlock(files: list[Source], options: dict) -> Output:
    source = files[0]
    with LOCK:
        try:
            doc = pymupdf.open(stream=source.data, filetype="pdf")
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"“{source.name}” could not be opened: it is damaged or not a PDF.") from exc
        try:
            if not doc.needs_pass and not (doc.metadata or {}).get("encryption"):
                raise ToolError("This file is not protected.")
            # 1: no password needed (restrictions only) -- the owner's is asked for.
            granted = doc.authenticate(options.get("password", ""))
            if not granted or granted == 1:
                raise ToolError("That password does not open this file. A file that opens by itself but limits "
                                "printing or editing needs its owner password.", {"reason": "wrong_password"})
            if granted == 2 and doc.permissions & _FULL != _FULL:
                raise ToolError("That password opens the file, but its owner has limited what may be done with "
                                "it. Removing that needs the owner password.", {"reason": "owner_needed"})
            return _pdf(doc, "unlocked", encryption=pymupdf.PDF_ENCRYPT_NONE)
        finally:
            doc.close()


def flatten(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        doc.bake(annots=options.get("comments", True), widgets=options.get("forms", True))
        return _pdf(doc, "flattened", notes)


def compress(files: list[Source], options: dict) -> Output:
    level = options.get("level", "medium")
    dpi, quality = {"low": (200, 85), "medium": (150, 70), "high": (100, 50)}[level]
    with _open(files[0]) as doc:
        notes = _notes(doc)
        doc.rewrite_images(dpi_threshold=dpi + 20, dpi_target=dpi, quality=quality)
        doc.subset_fonts()
        output = _pdf(doc, "compressed", notes, garbage=4, use_objstms=1, clean=False)
    if len(output.data) >= len(files[0].data):
        return Output(files[0].data, "compressed", notes=["This file is already as small as it gets; it was not changed."])
    return output


def grayscale(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        doc.recolor(components=1)
        return _pdf(doc, "grayscale", notes)


def edit_metadata(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        if options.get("clear"):
            doc.set_metadata({})
            doc.del_xml_metadata()
            return _pdf(doc, "metadata", notes, info=pdf_metadata.DocInfo(modified=pdf_metadata.pdf_date()))
        changes = {name: options.get(name) or "" for name in ("title", "author", "subject", "keywords", "creator")
                   if options.get(name) is not None}
        return _pdf(doc, "metadata", notes, info=pdf_metadata.revised(replace(read_info(doc), **changes)))


def remove_comments(files: list[Source], options: dict) -> Output:
    keep = {pymupdf.PDF_ANNOT_WIDGET, pymupdf.PDF_ANNOT_LINK}
    with _open(files[0]) as doc:
        notes, removed = _notes(doc), 0
        for page in doc:
            for annot in list(page.annots() or []):
                if annot.type[0] not in keep:
                    page.delete_annot(annot)
                    removed += 1
        notes.append(f"{removed} comment{'' if removed == 1 else 's'} removed.")
        return _pdf(doc, "no-comments", notes)


def bookmarks(files: list[Source], options: dict) -> Output:
    """One per line: "1 Introduction"; leading dashes or tabs go a level deeper."""
    outline, previous = [], 0
    with _open(files[0]) as doc:
        notes = _notes(doc)
        for line in options["lines"].splitlines():
            if not line.strip():
                continue
            match = re.fullmatch(r"([\t-]*)\s*(\d+)[\s.:)]+(.+?)\s*", line)
            if not match:
                raise ToolError(f"“{line.strip()[:60]}”: start the line with the page number, like “3 Payment terms”.")
            page = int(match[2])
            if not 1 <= page <= doc.page_count:
                raise ToolError(f"“{line.strip()[:60]}”: this file has pages 1 to {doc.page_count}.")
            previous = min(len(match[1]) + 1, previous + 1)
            outline.append([previous, match[3], page])
        doc.set_toc(outline)
        return _pdf(doc, "bookmarks", notes)


def repair(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        notes = _notes(doc)
        notes.append("Errors were found and fixed." if doc.is_repaired else "No damage was found; the file was written anew.")
        return _pdf(doc, "repaired", notes, garbage=4)


# -- to and from other formats -------------------------------------------------------


def images_to_pdf(files: list[Source], options: dict) -> Output:
    size = options.get("size", "letter")
    margin = options.get("margin", 0) * MM
    out = pymupdf.open()
    with LOCK:
        try:
            for source in files:
                data, width, height = _picture(source)
                if size == "fit":
                    # 150 px an inch, never past what PDF readers accept.
                    scale = min(72 / 150, 14000 / max(width, height))
                    w, h = width * scale + 2 * margin, height * scale + 2 * margin
                else:
                    w, h = PAGE_SIZES[size]
                    if width > height:
                        w, h = h, w
                page = out.new_page(width=w, height=h)
                page.insert_image(pymupdf.Rect(margin, margin, w - margin, h - margin), stream=data)
            info = pdf_metadata.fresh(re.sub(r"\.[a-z0-9]{2,5}$", "", stem(files[0].name), flags=re.IGNORECASE))
            return Output(_save(out, info), "pictures")
        finally:
            out.close()


def _picture(source: Source) -> tuple[bytes, int, int]:
    """Decoded and written again: upright, and without the camera's own data
    (place, device)."""
    refusal = ToolError(f"“{source.name}” is not a picture this tool can read. Use JPG, PNG, WEBP, TIFF or BMP.")
    try:
        with Image.open(io.BytesIO(source.data), formats=("JPEG", "PNG", "WEBP", "TIFF", "BMP", "GIF")) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ToolError(f"“{source.name}” is too large ({image.width} × {image.height}).")
            is_jpeg = image.format == "JPEG"
            image = ImageOps.exif_transpose(image)
            buffer = io.BytesIO()
            if is_jpeg:
                image.convert("RGB").save(buffer, "JPEG", quality=92)
            else:
                if image.mode not in ("RGB", "RGBA", "L", "1"):
                    image = image.convert("RGBA" if "transparency" in image.info or image.mode in ("LA", "PA") else "RGB")
                image.info.clear()
                image.save(buffer, "PNG")
            return buffer.getvalue(), image.width, image.height
    except ToolError:
        raise
    except Image.DecompressionBombError as exc:
        raise ToolError(f"“{source.name}” is too large.") from exc
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types on bad input
        raise refusal from exc


def pdf_to_images(files: list[Source], options: dict) -> Output:
    source, ext, dpi = files[0], options.get("format", "jpg"), options.get("dpi", 150)
    with _open(source) as doc:
        pages = _page_set(options, doc.page_count)
        if len(pages) > MAX_IMAGE_PAGES:
            raise ToolError(f"Choose at most {MAX_IMAGE_PAGES} pages at a time.")
        pictures = []
        for index in pages:
            page = doc[index]
            if page.rect.width * page.rect.height * (dpi / 72) ** 2 > MAX_IMAGE_PIXELS:
                raise ToolError(f"Page {index + 1} is too large for {dpi} DPI. Choose a lower one.")
            pixels = page.get_pixmap(dpi=dpi)
            data = pixels.tobytes("jpg", jpg_quality=90) if ext == "jpg" else pixels.tobytes("png")
            pictures.append((f"{stem(source.name)} - page {index + 1}.{ext}", data))
    if len(pictures) == 1:
        return Output(pictures[0][1], f"page-{pages[0] + 1}", ext)
    return _zip(pictures, "pictures")


def pdf_to_text(files: list[Source], options: dict) -> Output:
    with _open(files[0]) as doc:
        text = "\n\n".join(doc[index].get_text(sort=True).rstrip() for index in _page_set(options, doc.page_count))
    if not text.strip():
        raise ToolError("There is no text in these pages: they are scanned pictures.")
    return Output(("\ufeff" + text + "\n").encode("utf-8"), "text", "txt")


def extract_images(files: list[Source], options: dict) -> Output:
    source, seen, pictures = files[0], set(), []
    with _open(source) as doc:
        for index in range(doc.page_count):
            for entry in doc.get_page_images(index, full=True):
                if entry[0] in seen:
                    continue
                seen.add(entry[0])
                try:
                    image = doc.extract_image(entry[0])
                except Exception:  # noqa: BLE001 - one broken picture must not lose the rest
                    continue
                if image and image["width"] >= 16 and image["height"] >= 16:
                    pictures.append((f"{stem(source.name)} - page {index + 1} - {len(pictures) + 1}.{image['ext']}",
                                     image["image"]))
    if not pictures:
        raise ToolError("There are no pictures in this file.")
    return _zip(pictures, "images")


def document_text(source: Source) -> str:
    with _open(source) as doc:
        return "\n".join(page.get_text() for page in doc)


def inspect(source: Source) -> dict:
    with _open(source) as doc:
        info = read_info(doc)
        dates = {name: pdf_metadata.parse_pdf_date(getattr(info, name)) for name in ("created", "modified")}
        return {
            "page_count": doc.page_count,
            "metadata": {**{k: v or "" for k, v in info.__dict__.items() if k not in dates},
                         **{k: v.isoformat() if v else None for k, v in dates.items()}},
            "bookmarks": "\n".join(f"{'-' * (level - 1)}{page} {title}" for level, title, page in doc.get_toc() if page > 0),
            "notes": _notes(doc),
        }


TOOLS: dict[str, Callable[[list[Source], dict], Output]] = {
    "merge": merge, "organize": organize, "extract": extract, "delete": delete_pages, "split": split,
    "split-half": split_half, "rotate": rotate, "crop": crop, "resize": resize, "n-up": n_up,
    "page-numbers": page_numbers, "header-footer": header_footer, "bates": bates, "watermark": watermark,
    "protect": protect, "unlock": unlock, "flatten": flatten, "compress": compress, "grayscale": grayscale,
    "metadata": edit_metadata, "remove-comments": remove_comments, "bookmarks": bookmarks, "repair": repair,
    "images-to-pdf": images_to_pdf, "pdf-to-images": pdf_to_images, "pdf-to-text": pdf_to_text,
    "extract-images": extract_images,
}


def run(tool: str, files: list[Source], options: dict) -> Output:
    # MuPDF is not thread safe: one tool, preview or save at a time.
    with LOCK:
        return TOOLS[tool](files, options)
