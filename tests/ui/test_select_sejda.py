"""
2026-12-02: every object is selected the same way (Sejda).

  * a selected shape / annotation gets its formatting in a toolbar that
    floats right above it -- the same place as the selected text's;
  * the main row then keeps only the tools (and Undo / Redo);
  * Delete removes the selected object; Esc lets it go.

Run: python tests/ui/test_select_sejda.py   (the dev server must be up).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _f2 import clean, drag_pt, install, open_doc, select_tool, wait_markup  # noqa: E402
from _harness import MockApi, Registry, cli_main, equals, truthy  # noqa: E402

test = Registry("select every object the Sejda way")


def kinds(elements, kind):
    return [element for element in elements if element.get("kind") == kind]


@test("a_selected_shape_has_its_toolbar_floating_above_it")
def _(page, mock: MockApi) -> None:
    doc = install(mock)
    open_doc(page, mock)
    select_tool(page, "rect")
    drag_pt(page, 120, 320, 260, 380)
    wait_markup(page, doc, lambda els: len(kinds(els, "rect")) == 1)
    selected = page.locator(".swm-ann.is-selected")
    truthy(wait_until_visible(page, '[data-testid="object-toolbar"]'), "the object toolbar is shown")
    bar = page.locator('[data-testid="object-toolbar"]').bounding_box()
    shape = selected.first.bounding_box()
    truthy(bar["y"] + bar["height"] <= shape["y"] + 1, f"above the shape ({bar} / {shape})")
    truthy(shape["y"] - (bar["y"] + bar["height"]) < 30, "right above it")
    truthy(bar["x"] < shape["x"] + shape["width"] and shape["x"] < bar["x"] + bar["width"], "over it, horizontally")
    equals(page.locator('[data-testid="editor-toolbar"] [data-testid="ann-style"]').count(), 0,
           "the formatting is not in the main row")
    truthy(page.locator('[data-testid="object-toolbar"] [data-testid="ann-style"]').count() == 1,
           "it is in the floating toolbar")
    page.keyboard.press("Delete")
    left = wait_markup(page, doc, lambda els: len(kinds(els, "rect")) == 0)
    equals(kinds(left, "rect"), [], "Delete removed the selected shape")
    page.wait_for_timeout(150)
    truthy(not page.locator('[data-testid="object-toolbar"]').is_visible(), "its toolbar went with it")
    clean(mock)


def wait_until_visible(page, selector: str) -> bool:
    try:
        page.wait_for_selector(selector, state="visible", timeout=5000)
        return True
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    raise SystemExit(cli_main(test))
