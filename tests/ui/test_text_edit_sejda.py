"""
2026-12-01: editing the PDF's own text the Sejda way (fixes 1, 2 and 5).

  * opening the Edit page, and clicking a line, start NO draft on the server;
  * typed words extend the line to the right: the op carries the line's own
    place widened to the page margin, with fit "shrink";
  * Esc, Enter and a click elsewhere all KEEP the edit; Ctrl+Z takes it back;
  * «Apply changes» saves a new version, even pressed with the editor open.

Same mocked server as `test_text_edit_v2.py` (`_docmock.DocMock`).
Run: python tests/ui/test_text_edit_sejda.py   (the dev server must be up).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _docmock import Line, enable_document, wait_until  # noqa: E402
from _harness import BASE, MockApi, Registry, approx, arm_tool, cli_main, equals, truthy  # noqa: E402

test = Registry("text edit, the Sejda way")

CARRIER = "Carrier: ABC Transportation LLC"
TERMS = "Payment terms: net thirty days"
PAGE_W = 612.0
MARGIN = 20.0
EDITOR = '[data-testid="text-block-editor"]'


def install(mock: MockApi):
    mock.set_slots([], signed=[])
    return enable_document(mock, [[Line(CARRIER, 72, 150, "Helvetica", 12), Line(TERMS, 72, 190, "Times-Roman", 12)]])


def open_edit_page(page, mock: MockApi) -> None:
    page.goto(f"{BASE}/contracts/{mock.contract_id}/edit")
    page.wait_for_selector('[data-testid="editor-toolbar"]', timeout=30000)
    page.wait_for_selector('.pdf-page[data-page-number="1"][data-rendered]', timeout=30000)
    page.wait_for_selector('[data-testid="workspace"][data-editor="ready"]', timeout=15000)
    layer = '[data-testid="text-block-layer-1"][data-state="ready"]'
    try:  # the Edit page arms Edit text itself
        page.wait_for_selector(layer, timeout=8000)
    except Exception:  # noqa: BLE001 - an older build: arm it by hand
        arm_tool(page, "edit-text")
        page.wait_for_selector(layer, timeout=15000)
    page.wait_for_timeout(250)


def click_line(page, text: str) -> None:
    box = page.locator(f'.tb-block[data-text="{text}"]').bounding_box()
    truthy(box is not None, f"the line {text!r} is on the page")
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_selector(EDITOR, timeout=10000)
    page.wait_for_timeout(80)


def add_words(page, text: str, words: str = " (edited)") -> None:
    click_line(page, text)
    page.keyboard.press("End")
    page.keyboard.type(words)
    page.wait_for_timeout(80)


def ops_of(doc) -> list:
    return doc.draft["ops"] if doc.draft else []


def wait_ops(page, doc, count: int) -> None:
    truthy(wait_until(page, lambda: doc.draft is not None and len(doc.draft["ops"]) == count, 8000),
           f"the draft holds {count} op(s) (has {ops_of(doc)})")


def check_edit_op(doc, text: str) -> None:
    op = ops_of(doc)[0]
    equals(op["kind"], "text.replace", "one text.replace")
    equals("".join(run["text"] for run in op["runs"]), text, "the text as typed")
    equals(op.get("fit"), "shrink", 'fit "shrink"')
    bbox, box = op["target"]["bbox"], op.get("box")
    truthy(box is not None, "the op carries a box")
    approx(box["x_pt"], bbox["x_pt"], 0.01, "the box starts where the line starts (not a move)")
    approx(box["y_pt"], bbox["y_pt"], 0.01, "same top")
    approx(box["h_pt"], bbox["h_pt"], 0.01, "same height")
    approx(box["w_pt"], PAGE_W - MARGIN - bbox["x_pt"], 0.01, "widened to the page's right margin")


@test("opening_the_edit_page_and_clicking_a_line_start_no_draft")
def _(page, mock: MockApi) -> None:
    doc = install(mock)
    open_edit_page(page, mock)
    page.wait_for_timeout(1200)
    equals(doc.draft_posts, [], "no draft started by opening the page")
    equals(page.locator('[data-testid="workspace"]').get_attribute("data-session"), "view", "nothing is being edited")
    equals(page.locator('[data-testid="editor-save-status"]').count(), 0, "no «Draft saved» without a change")
    truthy(page.locator('[data-testid="editor-save"]').is_disabled(), "«Apply changes» has nothing to apply yet")
    click_line(page, CARRIER)
    page.wait_for_timeout(800)
    equals(doc.draft_posts, [], "clicking a line starts no draft either")
    equals(doc.previews, [], "and asks the server for no preview")
    page.keyboard.press("Escape")  # nothing changed: closes, still no draft
    page.wait_for_timeout(600)
    equals(page.locator(EDITOR).count(), 0, "Esc closed the editor")
    equals(doc.draft_posts, [], "an unchanged line is not a change")
    equals(mock.page_errors, [], "no uncaught error")


@test("added_words_extend_the_line_and_esc_keeps_them")
def _(page, mock: MockApi) -> None:
    doc = install(mock)
    open_edit_page(page, mock)
    add_words(page, CARRIER)
    frame = page.locator('[data-testid="text-block-editor-frame"]')
    equals(frame.get_attribute("data-hug"), "true", "the frame grows with its text")
    line_px = page.locator(EDITOR).evaluate("(el) => parseFloat(getComputedStyle(el).lineHeight)")
    truthy(frame.bounding_box()["height"] < 1.6 * line_px, "still ONE line: the added words went to the right")
    truthy(page.locator(".tb-toolbar").count() >= 1, "the text toolbar is shown while editing")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    equals(page.locator(EDITOR).count(), 0, "Esc closed the editor")
    equals(page.locator(".tb-toolbar").count(), 0, "and its toolbar")
    wait_ops(page, doc, 1)  # ... and KEPT the edit
    check_edit_op(doc, CARRIER + " (edited)")
    equals(len(doc.draft_posts), 1, "the draft was started by this first change, once")
    # Ctrl+Z takes it back.
    page.wait_for_selector('[data-testid="editor-save-status"][data-status="saved"]', timeout=10000)
    page.keyboard.press("Control+z")
    truthy(wait_until(page, lambda: doc.draft is not None and doc.draft["ops"] == [], 8000), "Ctrl+Z undid the edit")
    equals(mock.page_errors, [], "no uncaught error")


@test("enter_and_a_click_elsewhere_keep_the_edit_too")
def _(page, mock: MockApi) -> None:
    doc = install(mock)
    open_edit_page(page, mock)
    add_words(page, CARRIER)
    page.keyboard.press("Enter")
    wait_ops(page, doc, 1)
    check_edit_op(doc, CARRIER + " (edited)")
    page.wait_for_selector('[data-testid="editor-save-status"][data-status="saved"]', timeout=10000)
    add_words(page, TERMS, " or sooner")
    page.locator('[data-testid="editor-toolbar"]').click(position={"x": 4, "y": 4})  # anywhere else
    wait_ops(page, doc, 2)
    texts = sorted("".join(run["text"] for run in op["runs"]) for op in ops_of(doc))
    equals(texts, sorted([CARRIER + " (edited)", TERMS + " or sooner"]), "both edits are in the draft")
    equals(len(doc.draft_posts), 1, "one draft for both")
    equals(mock.page_errors, [], "no uncaught error")


@test("apply_changes_with_the_editor_open_saves_a_new_version")
def _(page, mock: MockApi) -> None:
    doc = install(mock)
    open_edit_page(page, mock)
    add_words(page, CARRIER)
    page.locator('[data-testid="editor-save"]').click()
    truthy(wait_until(page, lambda: doc.current == 2, 15000), "version 2 was saved")
    equals(len(doc.commit_bodies), 1, "one commit")
    saved = [line.text for line in doc.versions[2]["pages"][0]]
    truthy(CARRIER + " (edited)" in saved, f"the new version has the added words ({saved})")
    truthy(CARRIER in [line.text for line in doc.versions[1]["pages"][0]], "version 1 is still the upload")
    page.wait_for_selector('[data-testid="workspace"][data-session="view"]', timeout=10000)
    equals(mock.page_errors, [], "no uncaught error")


if __name__ == "__main__":
    raise SystemExit(cli_main(test))
