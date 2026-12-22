"""
PDF Tools: the list, picking pages, organizing them, and what is sent.

The server's side (what each tool does to a PDF) is backend/tests/test_api_tools.py.
Run: python tests/ui/test_tools.py   (the dev server must be up).
"""

from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _docmock import Line, build_pdf  # noqa: E402
from _harness import BASE, MockApi, Registry, cli_main, contains, equals, truthy  # noqa: E402

test = Registry("PDF tools")

PDF = build_pdf([[Line(f"Page {n}", 72, 150)] for n in range(1, 5)])


def upload(name: str) -> dict:
    return {"name": name, "mimeType": "application/pdf", "buffer": PDF}


def open_tool(page, tool: str, names: list[str], answer: dict | None = None) -> list[tuple[str, dict]]:
    """Open `tool` with files chosen; returns the (path, options) of each run."""
    sent: list[tuple[str, dict]] = []

    def reply(route) -> None:
        raw = route.request.post_data_buffer.decode("latin-1")
        options = re.search(r'name="options"\r\n\r\n(.*?)\r\n--', raw, re.S)
        sent.append((route.request.url.split("/api/tools/")[1], json.loads(options[1])))
        if answer:
            return route.fulfill(status=422, content_type="application/json", body=json.dumps(answer))
        return route.fulfill(status=200, content_type="application/pdf", body=PDF, headers={
            "X-Tool-Filename": "a-result.pdf", "X-Tool-Notes": "%5B%22A%20note%22%5D"})

    page.route("**/api/tools/*", reply)
    page.goto(f"{BASE}/tools/{tool}")
    page.set_input_files('[data-testid="tool-files"]', [upload(name) for name in names])
    return sent


@test("the_list_is_searchable_and_opens_a_tool")
def _(page, mock: MockApi) -> None:
    page.goto(f"{BASE}/")
    page.get_by_role("link", name="PDF tools").click()
    page.wait_for_selector(".tools__link")
    truthy(page.locator(".tools__link").count() >= 27, "every tool is listed")
    page.get_by_label("Find a tool").fill("password")
    equals(page.locator(".tools__link strong").all_inner_texts(), ["Protect", "Unlock"], "found by what they do")
    page.get_by_role("link", name="Unlock").click()
    page.wait_for_selector("h1:has-text('Unlock')")
    equals(mock.page_errors, [], "no uncaught error")


@test("clicked_pages_become_ranges_and_the_result_downloads")
def _(page, mock: MockApi) -> None:
    sent = open_tool(page, "extract", ["a.pdf"])
    run = page.locator(".tools__run")
    truthy(run.is_disabled(), "nothing picked yet")
    for number in (1, 2, 4):
        page.get_by_role("button", name=f"Page {number}", exact=True).click()
    with page.expect_download() as download:
        run.click()
    equals(download.value.suggested_filename, "a-result.pdf", "the server's name")
    equals(sent, [("extract", {"pages": "1-2, 4"})], "what was asked")
    contains(page.locator(".alert--good").inner_text(), "A note", "the note is shown")
    page.get_by_role("button", name="Page 4", exact=True).click()
    page.locator(".alert--good").wait_for(state="detached", timeout=3000)  # a change drops the old result
    equals(mock.page_errors, [], "no uncaught error")


@test("organize_sends_the_order_as_arranged")
def _(page, mock: MockApi) -> None:
    sent = open_tool(page, "organize", ["a.pdf"])
    cards = page.locator('[data-testid="arrange-page"]')
    cards.nth(3).wait_for()
    cards.nth(0).drag_to(cards.nth(2))
    page.get_by_label("Rotate page 2").click()
    page.get_by_label("Copy page 4").click()
    page.get_by_label("Delete page 3").click()
    with page.expect_download():
        page.locator(".tools__run").click()
    equals(sent[0][1]["order"], [{"page": 2, "rotate": 90}, {"page": 1, "rotate": 0}, {"page": 4, "rotate": 0},
                                 {"page": 4, "rotate": 0}], "2 turned, 1, 4 twice")


@test("merge_needs_two_files_and_a_refusal_is_said")
def _(page, mock: MockApi) -> None:
    open_tool(page, "merge", ["a.pdf"], answer={"error": "tool_refused", "message": "It is protected."})
    truthy(page.locator(".tools__run").is_disabled(), "one file is not a merge")
    page.set_input_files('[data-testid="tool-files"]', [upload("b.pdf")])
    page.get_by_label("Move b.pdf up").click()
    equals(page.locator(".tools__file-name").all_inner_texts(), ["b.pdf", "a.pdf"], "reordered")
    page.locator(".tools__run").click()
    page.wait_for_selector('[role="alert"]')
    contains(page.locator('[role="alert"]').inner_text(), "It is protected.", "the server's reason")
    page.set_input_files('[data-testid="tool-files"]', [{"name": "x.docx", "mimeType": "", "buffer": b"x"}])
    contains(page.locator('[role="alert"]').inner_text(), "Choose PDF files", "not a PDF")


if __name__ == "__main__":
    raise SystemExit(cli_main(test))
