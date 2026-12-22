"""
Auto sign: nothing is signed before a date and a click; what is not certain
asks; one failure does not stop the rest and can be tried again.

The server's side is backend/tests/test_api_auto_sign.py.
Run: python tests/ui/test_auto_sign.py   (the dev server must be up).
"""

from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _harness import BASE, MockApi, Registry, cli_main, contains, equals, truthy  # noqa: E402

test = Registry("auto sign")

RMR, PTG = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63fcffff3f030005fe02fea72d1b8e0000000049454e44ae426082")


class Server:
    """The batch endpoints, in memory. A file's text decides what happens to it."""

    def __init__(self, page) -> None:
        self.rows: dict[str, dict] = {}
        self.signed: list[dict] = []
        self.uploads: list[str] = []
        self.fail_once: set[str] = set()
        page.route(re.compile(r"/api/(auto-sign|signatures|templates|contracts)(/|\?|$)"), self.handle)

    def handle(self, route) -> None:
        request = route.request
        path = request.url.split("/api/")[1].split("?")[0]
        body = (request.post_data_buffer or b"").decode("latin-1")
        say = lambda data, status=200: route.fulfill(status=status, content_type="application/json", body=json.dumps(data))  # noqa: E731
        if path == "templates":
            return say([{"id": i, "name": n, "status": "ready"} for i, n in ((RMR, "RMR"), (PTG, "PTG"))])
        if path == "signatures":
            return say([{"id": "s0", "label": "Initials", "is_default": False}, {"id": "s1", "label": "Me", "is_default": True}])
        if path.endswith("/image"):
            return route.fulfill(status=200, content_type="image/png", body=PIXEL)
        if path == "contracts/duplicates":
            return say({"duplicates": []})
        if path == "contracts" and request.method == "POST":
            name = re.search(r'filename="(.*?)\.pdf"', body)[1]
            self.uploads.append(re.search(r'name="template_id"\r\n\r\n(.*?)\r\n', body)[1])
            self.rows[name] = {"contract_id": name, "state": "needs_you" if "bad" in name else "ready",
                               "reasons": ["CDL is empty (page 1)"] if "bad" in name else [], "name": name.upper(),
                               "template_name": "RMR", "signatures": 3, "dates": 2}
            return say({"contract_id": name, "task_id": None, "status": "uploaded"}, 202)
        if path == "auto-sign/match":
            unsure = "unsure" in body
            return say({"scanned": False, "certain": not unsure,
                        "candidates": [{"template_id": RMR, "name": "RMR", "absent": ["rapid"] if unsure else []}]})
        if path == "auto-sign/status":
            return say([self.rows[i] for i in json.loads(body)["contract_ids"] if i in self.rows])
        if path == "auto-sign/download":
            return route.fulfill(status=200, content_type="application/zip", body=b"PK")
        if path.startswith("auto-sign/"):
            name = path.split("/")[1]
            self.signed.append({"id": name, **json.loads(body)})
            if name in self.fail_once:
                self.fail_once.discard(name)
                return say({"error": "conflict", "message": "Someone changed it."}, 409)
            self.rows[name] = {**self.rows[name], "state": "signed"}
            return say(self.rows[name])
        return route.fallback()


def open_with(page, *names: str) -> Server:
    server = Server(page)
    page.goto(f"{BASE}/auto-sign")
    page.wait_for_selector('button:has-text("Choose contracts"):enabled')
    page.set_input_files('[data-testid="batch-files"]', [
        {"name": f"{name}.pdf", "mimeType": "application/pdf", "buffer": f"%PDF-1.7 {name}".encode()} for name in names])
    return server


def group(page, name: str) -> list[str]:
    return page.locator(f'[data-group="{name}"] .autosign__main > strong').all_inner_texts()


def wait_group(page, name: str, count: int) -> None:
    page.wait_for_function("([g, n]) => document.querySelectorAll(`[data-group=${g}] .autosign__row`).length === n",
                           arg=[name, count], timeout=10000)


@test("a_batch_is_checked_then_signed_with_one_date_and_one_click")
def _(page, mock: MockApi) -> None:
    server = open_with(page, "anna", "bob", "bad")
    wait_group(page, "ready", 2)
    wait_group(page, "ask", 1)
    contains(page.locator('[data-group="ask"]').inner_text(), "CDL is empty (page 1)", "why it waits")
    go = page.locator('[data-testid="sign-all"]')
    equals(go.inner_text(), "Sign 2 contracts", "only the ready ones")
    truthy(go.is_disabled(), "no date is ever assumed")
    equals(server.signed, [], "nothing signed yet")
    page.fill('[data-testid="batch-date"]', "2026-12-22")
    go.click()
    wait_group(page, "signed", 2)
    equals(sorted(entry["id"] for entry in server.signed), ["anna", "bob"], "each once, the bad one never")
    equals({(entry["signature_id"], entry["contract_date"]) for entry in server.signed}, {("s1", "2026-12-22")},
           "the default signature (not the initials) and the chosen date")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download all").click()
    equals(download.value.suggested_filename, "signed-contracts.zip", "one file")
    page.reload()
    wait_group(page, "signed", 2)
    equals(group(page, "ask"), ["BAD"], "the list survives a reload")
    equals(mock.page_errors, [], "no uncaught error")


@test("an_uncertain_template_and_a_repeated_file_ask_first")
def _(page, mock: MockApi) -> None:
    server = open_with(page, "unsure")
    page.set_input_files('[data-testid="batch-files"]', [
        {"name": "again.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.7 unsure"}])
    wait_group(page, "ask", 2)
    equals(server.uploads, [], "nothing uploaded on a guess")
    contains(page.locator('[data-group="ask"]').inner_text(), "words this file does not: rapid", "why")
    contains(page.locator('[data-group="ask"]').inner_text(), "already in this list", "the repeated file")
    page.get_by_label("Template for unsure.pdf").select_option(PTG)
    page.get_by_role("button", name="Use this").click()
    wait_group(page, "ready", 1)
    equals(server.uploads, [PTG], "uploaded with the chosen template")


@test("one_failure_does_not_stop_the_rest_and_can_be_tried_again")
def _(page, mock: MockApi) -> None:
    server = open_with(page, "anna", "bob")
    server.fail_once.add("anna")
    wait_group(page, "ready", 2)
    page.fill('[data-testid="batch-date"]', "2026-12-22")
    page.locator('[data-testid="sign-all"]').click()
    wait_group(page, "signed", 1)
    wait_group(page, "ask", 1)
    contains(page.locator('[data-group="ask"]').inner_text(), "Someone changed it.", "its own reason")
    page.get_by_role("button", name="Try again").click()
    wait_group(page, "ready", 1)
    page.locator('[data-testid="sign-all"]').click()
    wait_group(page, "signed", 2)


if __name__ == "__main__":
    raise SystemExit(cli_main(test))
