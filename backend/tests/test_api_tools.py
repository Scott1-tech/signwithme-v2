"""PDF Tools: every tool through its route, on normal, rotated and cropped pages."""
from __future__ import annotations

import io
import json
import zipfile
from urllib.parse import unquote

import pymupdf
import pytest
from PIL import Image

from app.api import tools
from app.services import pdf_metadata as M
from app.services.pdf_engine import toolkit
from tests.conftest import auth

INFO = {"title": "Lease 2024", "author": "Original Author", "creator": "Microsoft Word",
        "creationDate": "D:20240105093000Z", "modDate": "D:20240106100000Z"}


def make(pages: int = 3, *, rotation: int = 0, crop=None, info=INFO, toc=None, size=(612, 792)) -> bytes:
    doc = pymupdf.open()
    for number in range(1, pages + 1):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((200, 300), f"Body {number}", fontsize=14, color=(1, 0, 0))
        if crop:
            page.set_cropbox(pymupdf.Rect(crop))
        page.set_rotation(rotation)
    if toc:
        doc.set_toc(toc)
    doc.set_metadata(info)
    return doc.tobytes()


def picture(width=60, height=40, fmt="PNG", **save) -> bytes:
    buffer = io.BytesIO()
    Image.effect_noise((width, height), 80).convert("RGB").save(buffer, fmt, **save)
    return buffer.getvalue()


@pytest.fixture
def run(api, contractor_token):
    def call(tool, *files, options=None, status=200, names=None):
        names = names or [f"file {i}.pdf" for i in range(1, len(files) + 1)]
        response = api.post(f"/api/tools/{tool}", headers=auth(contractor_token),
                            files=[("files", (name, data)) for name, data in zip(names, files)],
                            data={"options": json.dumps(options or {})})
        assert response.status_code == status, response.text[:500]
        return response
    return call


def opened(response) -> pymupdf.Document:
    return pymupdf.open(stream=response.content, filetype="pdf")


def bodies(doc) -> list[str]:
    return [" ".join(w for w in page.get_text().split() if w.isdigit() or w == "Body") for page in doc]


def notes(response) -> list[str]:
    return json.loads(unquote(response.headers["X-Tool-Notes"]))


def shown(page, text: str) -> pymupdf.Rect:
    """Where `text` is on the page AS DISPLAYED."""
    found = page.search_for(text)
    assert found, f"{text!r} not on page {page.number + 1}: {page.get_text()!r}"
    return found[0] * page.rotation_matrix


# -- the pages -----------------------------------------------------------------------


def test_merge_keeps_order_adds_bookmarks_and_has_its_own_metadata(run):
    result = run("merge", make(2, toc=[[1, "Inner", 2]]), make(1), names=["One.pdf", "Two.pdf"])
    doc = opened(result)
    assert bodies(doc) == ["Body 1", "Body 2", "Body 1"]
    assert doc.get_toc() == [[1, "One", 1], [2, "Inner", 2], [1, "Two", 3]]
    assert (doc.metadata["title"], doc.metadata["author"], doc.metadata["creator"]) == ("One", "", "SignWithMe")
    assert unquote(result.headers["X-Tool-Filename"]) == "One-merged.pdf"


def test_merge_alternate(run):
    doc = opened(run("merge", make(3), make(1), options={"mode": "alternate"}))
    assert bodies(doc) == ["Body 1", "Body 1", "Body 2", "Body 3"]


def test_organize_reorders_repeats_and_rotates_each_copy_alone(run):
    order = [{"page": 3}, {"page": 1, "rotate": 90}, {"page": 1}]
    doc = opened(run("organize", make(), options={"order": order}))
    assert bodies(doc) == ["Body 3", "Body 1", "Body 1"]
    assert [page.rotation for page in doc] == [0, 90, 0]


@pytest.mark.parametrize("tool, pages, expected", [
    ("extract", "3, 1-2", ["Body 3", "Body 1", "Body 2"]), ("extract", "3-1", ["Body 3", "Body 2", "Body 1"]),
    ("extract", "2-", ["Body 2", "Body 3"]), ("delete", "2", ["Body 1", "Body 3"]),
])
def test_extract_and_delete(run, tool, pages, expected):
    assert bodies(opened(run(tool, make(), options={"pages": pages}))) == expected


@pytest.mark.parametrize("tool, pages", [("extract", "4"), ("extract", "a"), ("extract", "-"), ("delete", "all")])
def test_bad_pages_are_refused_in_words(run, tool, pages):
    assert run(tool, make(), options={"pages": pages}, status=422).json()["message"]


@pytest.mark.parametrize("options, expected", [
    ({"mode": "ranges", "pages": "1, 2-3"}, [["Body 1"], ["Body 2", "Body 3"]]),
    ({"mode": "every", "every": 2}, [["Body 1", "Body 2"], ["Body 3"]]),
    ({"mode": "bookmarks"}, [["Body 1"], ["Body 2", "Body 3"]]),
    ({"mode": "text", "text": "Body 3"}, [["Body 1", "Body 2"], ["Body 3"]]),
])
def test_split(run, options, expected):
    result = run("split", make(toc=[[1, "First", 1], [1, "A/B", 2]]), options=options)
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        names = archive.namelist()
        parts = [bodies(pymupdf.open(stream=archive.read(name), filetype="pdf")) for name in names]
    assert parts == expected
    assert all("/" not in name for name in names)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_split_half_resize_and_n_up_draw_rotated_pages_upright(run, rotation):
    source = make(2, rotation=rotation)
    with pymupdf.open(stream=source, filetype="pdf") as before:
        at = shown(before[0], "Body 1")
        size = before[0].rect
    halves = opened(run("split-half", source))
    assert halves.page_count == 4 and abs(halves[0].rect.width - size.width / 2) < 1
    half = halves[0] if at.x0 < size.width / 2 else halves[1]
    moved = shown(half, "Body 1")
    assert abs(moved.y0 - at.y0) < 1 and abs(moved.x0 - at.x0 % (size.width / 2)) < 1

    resized = opened(run("resize", source, options={"size": "a4"}))
    assert (resized[0].rect.width > resized[0].rect.height) == (size.width > size.height)
    assert abs(shown(resized[0], "Body 1").x0 / resized[0].rect.width - at.x0 / size.width) < 0.03

    sheet = opened(run("n-up", source, options={"per_sheet": 2}))
    assert sheet.page_count == 1
    assert shown(sheet[0], "Body 1").x0 < sheet[0].rect.width / 2 < shown(sheet[0], "Body 2").x1


def test_rotate_only_the_chosen_pages(run):
    doc = opened(run("rotate", make(rotation=90), options={"pages": "2", "angle": 270}))
    assert [page.rotation for page in doc] == [90, 0, 90]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("cropped", [None, (50, 60, 550, 700)])
def test_crop_and_stamps_follow_the_page_as_displayed(run, rotation, cropped):
    source = make(1, rotation=rotation, crop=cropped)
    with pymupdf.open(stream=source, filetype="pdf") as before:
        at, size = shown(before[0], "Body 1"), before[0].rect
    page = opened(run("crop", source, options={"left": 10, "top": 20}))[0]
    moved = shown(page, "Body 1")
    assert abs(page.rect.width - (size.width - 10 * toolkit.MM)) < 0.5
    assert abs(page.rect.height - (size.height - 20 * toolkit.MM)) < 0.5
    assert abs(moved.x0 - (at.x0 - 10 * toolkit.MM)) < 0.5 and abs(moved.y0 - (at.y0 - 20 * toolkit.MM)) < 0.5

    page = opened(run("page-numbers", source, options={"format": "page_n_of", "position": "bottom-right"}))[0]
    number = shown(page, "Page 1 of 1")
    assert size.width - 32 < number.x1 < size.width - 24 and size.height - 45 < number.y0 < size.height - 20
    assert number.width > number.height, "upright"
    body = shown(page, "Body 1")
    assert abs(body.x0 - at.x0) < 0.5 and abs(body.y0 - at.y0) < 0.5, "the page itself did not move"


def test_header_footer_prints_cyrillic_and_page_variables(run):
    doc = opened(run("header-footer", make(2), options={"top_left": "Шартнома", "bottom_center": "{page} of {pages}"}))
    assert shown(doc[1], "Шартнома").y0 < 60
    assert shown(doc[1], "2 of 2").y0 > 700
    run("header-footer", make(1), options={}, status=422)
    run("header-footer", make(1), options={"top_left": "合同"}, status=422)


def test_bates_counts_on_across_files(run):
    result = run("bates", make(2), make(1), options={"prefix": "RMR-", "digits": 4, "start": 9})
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        docs = [pymupdf.open(stream=archive.read(name), filetype="pdf") for name in archive.namelist()]
    assert shown(docs[0][1], "RMR-0010") and shown(docs[1][0], "RMR-0011")


@pytest.mark.parametrize("layer", ["over", "under"])
def test_watermark_fits_and_can_be_seen(run, layer):
    source = make(1)
    page = opened(run("watermark", source, options={"text": "VERY LONG CONFIDENTIAL", "font_size": 200, "layer": layer}))[0]
    assert "CONFIDENTIAL" in page.get_text()
    before = pymupdf.open(stream=source, filetype="pdf")[0].get_pixmap()
    after = page.get_pixmap()
    old, new = before.samples, after.samples  # each access copies the whole picture
    changed = [i // 3 for i in range(0, len(new), 3) if new[i:i + 3] != old[i:i + 3]]
    xs, ys = [i % after.width for i in changed], [i // after.width for i in changed]
    assert min(xs) > 5 and max(xs) < after.width - 5 and min(ys) > 5 and max(ys) < after.height - 5, "inside the page"


# -- protection ----------------------------------------------------------------------


def test_protect_and_unlock(run):
    locked = run("protect", make(1), options={"open_password": "ключ", "allow_print": False, "owner_password": "boss"})
    doc = opened(locked)
    assert doc.needs_pass and doc.authenticate("ключ") == 2
    assert not doc.permissions & pymupdf.PDF_PERM_PRINT and doc.permissions & pymupdf.PDF_PERM_COPY
    assert run("rotate", locked.content, status=422).json()["details"]["reason"] == "protected"
    assert run("unlock", locked.content, options={"password": "no"}, status=422).json()["details"]["reason"] == "wrong_password"
    assert run("unlock", locked.content, options={"password": "ключ"}, status=422).json()["details"]["reason"] == "owner_needed"
    free = opened(run("unlock", locked.content, options={"password": "boss"}))
    assert not free.needs_pass and bodies(free) == ["Body 1"] and free.metadata["title"] == "Lease 2024"


def test_restrictions_are_not_dropped_without_the_owner_password(run):
    limited = run("protect", make(1), options={"owner_password": "boss", "allow_edit": False}).content
    assert not pymupdf.open(stream=limited, filetype="pdf").needs_pass
    run("rotate", limited, status=422)
    run("unlock", limited, options={"password": "guess"}, status=422)
    assert not opened(run("unlock", limited, options={"password": "boss"})).metadata["encryption"]


def test_one_password_opens_and_unlocks(run):
    locked = run("protect", make(1), options={"open_password": "a"}).content
    assert opened(run("unlock", locked, options={"password": "a"})).page_count == 1
    run("protect", make(1), options={}, status=422)
    run("unlock", make(1), options={"password": "a"}, status=422)


# -- content -------------------------------------------------------------------------


def with_field_and_comment() -> bytes:
    doc = pymupdf.open(stream=make(1), filetype="pdf")
    widget = pymupdf.Widget()
    widget.field_type, widget.field_name = pymupdf.PDF_WIDGET_TYPE_TEXT, "name"
    widget.field_value, widget.rect = "Filled value", pymupdf.Rect(100, 400, 300, 420)
    doc[0].add_widget(widget)
    doc[0].add_highlight_annot(pymupdf.Rect(200, 285, 260, 305))
    return doc.tobytes()


def test_flatten_and_remove_comments(run):
    doc = opened(run("flatten", with_field_and_comment()))
    assert not list(doc[0].widgets()) and not list(doc[0].annots()) and "Filled value" in doc[0].get_text()
    result = run("remove-comments", with_field_and_comment())
    doc = opened(result)
    assert not list(doc[0].annots()) and [w.field_value for w in doc[0].widgets()] == ["Filled value"]
    assert notes(result) == ["1 comment removed."]


def test_resize_bakes_fields_and_says_so(run):
    result = run("resize", with_field_and_comment())
    assert "Filled value" in opened(result)[0].get_text() and any("became part" in note for note in notes(result))


def test_compress_shrinks_pictures_and_never_grows(run):
    doc = pymupdf.open(stream=make(1), filetype="pdf")
    doc[0].insert_image(pymupdf.Rect(50, 50, 250, 200), stream=picture(1600, 1200, "JPEG", quality=98))
    big = doc.tobytes()
    small = run("compress", big, options={"level": "high"})
    assert len(small.content) < len(big) / 4 and bodies(opened(small)) == ["Body 1"]
    again = run("compress", small.content, options={"level": "low"})
    assert len(again.content) <= len(small.content)


def test_grayscale_has_no_colour_left(run):
    samples = opened(run("grayscale", make(1)))[0].get_pixmap(colorspace=pymupdf.csRGB).samples
    assert all(samples[i] == samples[i + 1] == samples[i + 2] for i in range(0, len(samples), 3))


def test_bookmarks_and_repair(run):
    doc = opened(run("bookmarks", make(), options={"lines": "1 Start\n-2 Terms: pay\n\n3. End"}))
    assert doc.get_toc() == [[1, "Start", 1], [2, "Terms: pay", 2], [1, "End", 3]]
    run("bookmarks", make(1), options={"lines": "Start"}, status=422)
    damaged = make(2)
    damaged = damaged[:damaged.rindex(b"startxref")]
    assert bodies(opened(run("repair", damaged))) == ["Body 1", "Body 2"]


# -- other formats -------------------------------------------------------------------


def test_pictures_to_pdf_turns_them_upright_and_drops_camera_data(run):
    exif = Image.Exif()
    exif[0x0112], exif[0x010F] = 6, "SecretCamera"
    result = run("images-to-pdf", picture(60, 40, "JPEG", exif=exif), picture(60, 40), names=["scan.jpg", "b.png"],
                 options={"size": "fit"})
    doc = opened(result)
    assert doc[0].rect.height > doc[0].rect.width and doc[1].rect.width > doc[1].rect.height
    assert b"SecretCamera" not in b"".join(doc.xref_stream_raw(x) or b"" for x in range(1, doc.xref_length()) if doc.xref_is_stream(x))
    assert unquote(result.headers["X-Tool-Filename"]) == "scan-pictures.pdf" and doc.metadata["title"] == "scan"
    run("images-to-pdf", b"not a picture", names=["x.jpg"], status=422)


def test_pdf_to_pictures_text_and_images(run):
    one = run("pdf-to-images", make(), options={"pages": "2", "format": "png", "dpi": 72})
    assert one.headers["content-type"] == "image/png" and Image.open(io.BytesIO(one.content)).size == (612, 792)
    many = run("pdf-to-images", make())
    assert len(zipfile.ZipFile(io.BytesIO(many.content)).namelist()) == 3
    assert "Body 2" in run("pdf-to-text", make()).content.decode("utf-8-sig")
    run("extract-images", make(1), status=422)
    doc = pymupdf.open(stream=make(1), filetype="pdf")
    doc[0].insert_image(pymupdf.Rect(50, 50, 250, 200), stream=picture())
    assert len(zipfile.ZipFile(io.BytesIO(run("extract-images", doc.tobytes()).content)).namelist()) == 1


# -- metadata ------------------------------------------------------------------------


@pytest.mark.parametrize("tool, options", [
    ("organize", {"order": [{"page": 1}]}), ("extract", {"pages": "1"}), ("delete", {"pages": "1"}), ("rotate", {}),
    ("crop", {"left": 5}), ("resize", {}), ("n-up", {}), ("split-half", {}), ("page-numbers", {}),
    ("header-footer", {"top_left": "x"}), ("bates", {}), ("watermark", {"text": "x"}), ("flatten", {}),
    ("grayscale", {}), ("remove-comments", {}), ("bookmarks", {}), ("repair", {}),
])
def test_a_changed_file_keeps_its_metadata(run, tool, options):
    doc = opened(run(tool, make(), options=options))
    for key in ("title", "author", "creator"):
        assert doc.metadata[key] == INFO[key]
    assert M.parse_pdf_date(doc.metadata["creationDate"]) == M.parse_pdf_date(INFO["creationDate"])
    assert M.parse_pdf_date(doc.metadata["modDate"]).year > 2024
    assert M.read_xmp(doc.get_xml_metadata()).title == INFO["title"]


def test_edit_and_clear_metadata(run, api, contractor_token):
    result = run("metadata", make(1), options={"title": "Новый", "author": ""})
    doc = opened(result)
    assert (doc.metadata["title"], doc.metadata["author"], doc.metadata["creator"]) == ("Новый", "", "Microsoft Word")
    seen = api.post("/api/tools/inspect", headers=auth(contractor_token), files={"file": ("a.pdf", result.content)}).json()
    assert seen["metadata"]["title"] == "Новый" and seen["page_count"] == 1
    assert seen["metadata"]["created"].startswith("2024-01-05")
    cleared = opened(run("metadata", make(1), options={"clear": True}))
    assert not any(cleared.metadata[k] for k in ("title", "author", "creator", "producer", "creationDate"))
    assert "Lease" not in cleared.get_xml_metadata() and cleared.metadata["modDate"]


# -- the route -----------------------------------------------------------------------


def test_the_route_refuses_what_it_should(run, api, contractor_token, monkeypatch):
    assert set(tools.OPTIONS) == set(toolkit.TOOLS)
    assert api.post("/api/tools/rotate", files={"files": ("a.pdf", make(1))}).status_code == 401
    run("nope", make(1), status=404)
    run("merge", make(1), status=422)
    run("rotate", make(1), make(1), status=422)
    run("rotate", b"hello", status=422)
    run("rotate", b"%PDF-1.7 nonsense", status=422)
    run("rotate", make(1), options={"angle": 45}, status=422)
    run("rotate", make(1), options={"typo": 1}, status=422)
    secret = run("protect", make(1), options={"open_password": "s3cret" * 40}, status=422)
    assert "s3cret" not in secret.text
    monkeypatch.setattr(tools.settings, "max_upload_bytes", 100)
    run("merge", make(1), make(1), status=413)


@pytest.mark.parametrize("name, expected", [
    ("a/b:c?.pdf", "a b c"), ("  .pdf", "document"), ("Шартнома.PDF", "Шартнома"), ("x\r\nSet-Cookie: a.pdf", "x Set-Cookie a"),
])
def test_file_names_are_safe(name, expected):
    assert toolkit.stem(name) == expected
