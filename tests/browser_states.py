"""The states a visitor rarely sees: slow wake, unreachable server, expired workspace, busy, injection, other faults.

    python tests/browser_states.py http://127.0.0.1:8000 [--shots DIR] [--width 1280] [--dark]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import Page, Route, expect, sync_playwright


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--shots", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--dark", action="store_true")
    args = parser.parse_args()
    tag = f"{args.width}-{'dark' if args.dark else 'light'}"

    def shot(page: Page, name: str) -> None:
        wide = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        assert wide <= 0, f"{name} scrolls sideways by {wide}px"
        if args.shots:
            args.shots.mkdir(parents=True, exist_ok=True)
            page.wait_for_timeout(400)
            page.screenshot(path=args.shots / f"{name}-{tag}.png", full_page=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")

        def visit() -> Page:
            context = browser.new_context(viewport={"width": args.width, "height": 900}, color_scheme="dark" if args.dark else "light")
            return context.new_page()

        # The server is asleep: the page is already readable, and says what it is waiting for.
        page = visit()
        held: list[Route] = []
        page.route("**/api/workspaces", held.append)
        page.goto(args.url)
        page.click("#investigate")
        expect(page.locator("#ask-status")).to_contain_text("waking up", timeout=8000)
        shot(page, "s1-waking")
        held[0].continue_()
        expect(page.locator("#finding s")).to_have_text("9 months", timeout=30_000)

        # A repair with nobody to pay.
        page = visit()
        page.goto(args.url)
        page.click("#examples li:nth-child(3) button")
        expect(page.locator("#finding s")).to_have_text("€600", timeout=30_000)
        shot(page, "s2-generous-fault")
        page.click("#repair-button")
        expect(page.locator("#status")).to_contain_text("nobody was paid", timeout=60_000)
        shot(page, "s3-generous-finished")

        # The storm limit, then the server disappears while it runs, and comes back.
        page = visit()
        page.goto(args.url)
        page.click("#examples li:nth-child(1) button")
        expect(page.locator("#finding b").first).to_have_text("No fixed limit", timeout=30_000)
        shot(page, "s4-storm-fault")
        page.click("#repair-button")
        expect(page.locator("#squares .r").first).to_be_visible(timeout=60_000)
        page.route("**/api/**", lambda route: route.abort())
        expect(page.locator("#notice")).to_contain_text("Cannot reach the server", timeout=20_000)
        shot(page, "s5-unreachable")
        page.unroute("**/api/**")
        expect(page.locator("#notice")).to_be_hidden(timeout=20_000)
        expect(page.locator("#status")).to_contain_text("Finished", timeout=120_000)
        page.click("#next-held")
        expect(page.locator(".hold")).to_contain_text("instruction to the system", timeout=10_000)
        shot(page, "s6-injection-held")

        # The host restarted and lost the workspace. Say so, and carry on with a new one.
        gone = json.dumps({"error": "expired", "message": "This workspace has expired."})
        page.route("**/incidents/**", lambda route: route.fulfill(status=410, content_type="application/json", body=gone))
        expect(page.locator("#notice")).to_contain_text("expired", timeout=20_000)
        expect(page.locator("#ask")).to_be_visible()
        assert page.locator("#complaint").bounding_box()["height"] > 90, "the complaint box collapsed"
        shot(page, "s7-expired")
        page.unroute("**/incidents/**")
        page.click("#investigate")
        expect(page.locator("#repair-button")).to_be_visible(timeout=20_000)
        browser.close()
    print(f"{tag}: every rare state behaves")
    return 0


if __name__ == "__main__":
    sys.exit(main())
