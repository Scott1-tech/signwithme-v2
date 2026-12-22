"""PDF Tools: a file in, a new file out.

    POST /api/tools/inspect   one PDF -> page count, metadata, bookmarks
    POST /api/tools/{tool}    file(s) + `options` (JSON) -> the result

Stateless: nothing is stored, no contract is read or changed. Any signed-in
user. What each tool does is in `pdf_engine.toolkit`; the options are checked
here, so an unknown or out-of-range one is a 422 before any PDF work.
"""
from __future__ import annotations

import json
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticError

from app.api.deps import PDF_MAGIC
from app.config import settings
from app.core.exceptions import NotFoundError, PayloadTooLargeError, ValidationError
from app.core.security import get_current_user
from app.models.user import User
from app.services.pdf_engine import toolkit

router = APIRouter(prefix="/api/tools", tags=["tools"])

MAX_FILES = 50

Position = Literal["top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right"]
PageSize = Literal["letter", "a4", "legal", "a3", "a5"]
Color = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")
Text = Field(default="", max_length=300)
Pages = Field(default="", max_length=2000)
SomePages = Field(min_length=1, max_length=2000)
FontSize = Field(default=11, ge=4, le=72)
Margin = Field(default=0, ge=0, le=1000)


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Merge(Options):
    mode: Literal["append", "alternate"] = "append"
    bookmarks: bool = True
    title: str = Text


class Placed(Options):
    page: int = Field(ge=1)
    rotate: Literal[0, 90, 180, 270] = 0


class Organize(Options):
    order: list[Placed] = Field(min_length=1, max_length=toolkit.MAX_PAGES)


class ChosenPages(Options):
    pages: str = SomePages


class Split(Options):
    mode: Literal["ranges", "every", "bookmarks", "text"] = "ranges"
    pages: str = Pages
    every: int = Field(default=1, ge=1, le=toolkit.MAX_PAGES)
    text: str = Text


class SplitHalf(Options):
    direction: Literal["vertical", "horizontal"] = "vertical"


class Rotate(Options):
    pages: str = Pages
    angle: Literal[90, 180, 270] = 90


class Crop(Options):
    pages: str = Pages
    left: float = Margin
    top: float = Margin
    right: float = Margin
    bottom: float = Margin


class Resize(Options):
    size: PageSize = "letter"
    margin: float = Field(default=0, ge=0, le=50)


class NUp(Options):
    per_sheet: Literal[2, 4, 6, 9] = 2
    size: PageSize = "letter"


class PageNumbers(Options):
    pages: str = Pages
    start: int = Field(default=1, ge=0, le=1_000_000)
    format: Literal["n", "page_n", "n_of", "page_n_of"] = "n"
    position: Position = "bottom-center"
    font_size: float = FontSize
    color: str = Color


class HeaderFooter(Options):
    pages: str = Pages
    top_left: str = Text
    top_center: str = Text
    top_right: str = Text
    bottom_left: str = Text
    bottom_center: str = Text
    bottom_right: str = Text
    font_size: float = FontSize
    color: str = Color


class Bates(Options):
    prefix: str = Field(default="", max_length=40)
    suffix: str = Field(default="", max_length=40)
    start: int = Field(default=1, ge=0, le=10**9)
    digits: int = Field(default=6, ge=1, le=12)
    position: Position = "bottom-right"
    font_size: float = FontSize
    color: str = Color


class Watermark(Options):
    pages: str = Pages
    text: str = Field(min_length=1, max_length=100)
    font_size: float = Field(default=60, ge=8, le=300)
    angle: int = Field(default=45, ge=-180, le=180)
    opacity: int = Field(default=25, ge=5, le=100)
    color: str = Field(default="#b42318", pattern=r"^#[0-9a-fA-F]{6}$")
    layer: Literal["over", "under"] = "over"


class Protect(Options):
    open_password: str = Field(default="", max_length=127)
    owner_password: str = Field(default="", max_length=127)
    allow_print: bool = True
    allow_copy: bool = True
    allow_edit: bool = True


class Unlock(Options):
    password: str = Field(min_length=1, max_length=127)


class Flatten(Options):
    forms: bool = True
    comments: bool = True


class Compress(Options):
    level: Literal["low", "medium", "high"] = "medium"


class Metadata(Options):
    title: str | None = Field(default=None, max_length=1000)
    author: str | None = Field(default=None, max_length=1000)
    subject: str | None = Field(default=None, max_length=2000)
    keywords: str | None = Field(default=None, max_length=2000)
    creator: str | None = Field(default=None, max_length=1000)
    clear: bool = False


class Bookmarks(Options):
    lines: str = Field(default="", max_length=200_000)


class ImagesToPdf(Options):
    size: Literal["letter", "a4", "legal", "a3", "a5", "fit"] = "letter"
    margin: float = Field(default=0, ge=0, le=50)


class PdfToImages(Options):
    pages: str = Pages
    format: Literal["jpg", "png"] = "jpg"
    dpi: Literal[72, 150, 200, 300] = 150


class PdfToText(Options):
    pages: str = Pages


OPTIONS: dict[str, type[Options]] = {
    "merge": Merge, "organize": Organize, "extract": ChosenPages, "delete": ChosenPages, "split": Split,
    "split-half": SplitHalf, "rotate": Rotate, "crop": Crop, "resize": Resize, "n-up": NUp,
    "page-numbers": PageNumbers, "header-footer": HeaderFooter, "bates": Bates, "watermark": Watermark,
    "protect": Protect, "unlock": Unlock, "flatten": Flatten, "compress": Compress, "grayscale": Options,
    "metadata": Metadata, "remove-comments": Options, "bookmarks": Bookmarks, "repair": Options,
    "images-to-pdf": ImagesToPdf, "pdf-to-images": PdfToImages, "pdf-to-text": PdfToText,
    "extract-images": Options,
}
# Everything else takes exactly one file.
MANY_FILES = {"merge": 2, "bates": 1, "images-to-pdf": 1}


def _read(files: list[UploadFile], *, pdf: bool = True) -> list[toolkit.Source]:
    limit, total, sources = settings.max_upload_bytes, 0, []
    for file in files:
        data = file.file.read(limit - total + 1)
        total += len(data)
        name = (file.filename or "document.pdf")[:200]
        if total > limit:
            raise PayloadTooLargeError(f"Choose at most {limit // (1024 * 1024)} MB in total.")
        if not data:
            raise ValidationError(f"“{name}” is empty.")
        if pdf and PDF_MAGIC not in data[:1024]:
            raise ValidationError(f"“{name}” is not a PDF.")
        sources.append(toolkit.Source(name, data))
    return sources


def _options(tool: str, raw: str) -> dict:
    try:
        return OPTIONS[tool].model_validate_json(raw or "{}").model_dump()
    except PydanticError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "options"
        # Never quoted back: an option can be a password.
        raise ValidationError(f"{where}: {first['msg']}") from None


@router.post("/inspect")
def inspect(file: UploadFile = File(...), _user: User = Depends(get_current_user)) -> dict:
    return toolkit.inspect(_read([file])[0])


@router.post("/{tool}")
def run_tool(
    tool: str,
    files: list[UploadFile] = File(...),
    options: str = Form(default="{}", max_length=1_000_000),
    _user: User = Depends(get_current_user),
) -> Response:
    if tool not in OPTIONS:
        raise NotFoundError("There is no such tool")
    checked = _options(tool, options)
    least = MANY_FILES.get(tool, 1)
    if len(files) < least:
        raise ValidationError(f"Choose at least {least} files.")
    if len(files) > (MAX_FILES if tool in MANY_FILES else 1):
        raise ValidationError(f"Choose at most {MAX_FILES} files." if tool in MANY_FILES else "Choose one file.")
    sources = _read(files, pdf=tool != "images-to-pdf")
    result = toolkit.run(tool, sources, checked)
    base = toolkit.stem(sources[0].name)
    if tool == "images-to-pdf" and "." in base:
        base = base.rsplit(".", 1)[0] or base
    name = quote(f"{base}-{result.suffix}.{result.ext}")
    return Response(
        content=result.data,
        media_type=result.media_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
            "Cache-Control": "no-store",
            "X-Tool-Filename": name,
            "X-Tool-Notes": quote(json.dumps(result.notes)),
        },
    )
