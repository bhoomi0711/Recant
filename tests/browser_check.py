"""Drives the real dashboard: investigate, repair, kill, resume, approve. Fails on any console error.

    python tests/browser_check.py http://127.0.0.1:8000 [--shots DIR] [--width 1280] [--dark]
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def number(page: Page, selector: str) -> int:
    return int(re.sub(r"\D", "", page.inner_text(selector)) or 0)


def payments(page: Page) -> tuple[int, int]:
    sent, repeated = re.findall(r"\d+", page.inner_text("#n-payments"))
    return int(sent), int(repeated)


def wait_until(page: Page, ready: Callable[[], bool], seconds: float) -> None:
    """Polls from here, because the page's security policy rightly refuses injected code."""
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "timed out"
        page.wait_for_timeout(100)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--shots", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--dark", action="store_true")
    args = parser.parse_args()
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        context = browser.new_context(viewport={"width": args.width, "height": 900 if args.width > 600 else 844},
                                      color_scheme="dark" if args.dark else "light", has_touch=args.width < 600)
        page = context.new_page()
        page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        tag = f"{args.width}-{'dark' if args.dark else 'light'}"

        def shot(name: str) -> None:
            if args.shots:
                args.shots.mkdir(parents=True, exist_ok=True)
                page.wait_for_timeout(450)
                page.screenshot(path=args.shots / f"{name}-{tag}.png", full_page=True)
            wide = page.evaluate("document.documentElement.scrollWidth - innerWidth")
            if wide > 0:
                problems.append(f"{name}: the page scrolls sideways by {wide}px")

        page.goto(args.url, timeout=120_000)
        shot("1-first-load")
        page.fill("#complaint", "The seat was dirty and nobody smiled.")
        page.click("#investigate")
        expect(page.locator("#finding")).to_contain_text("No fault found", timeout=90_000)
        shot("2-no-fault")
        page.reload()
        page.click("#investigate")
        expect(page.locator("#finding s")).to_have_text("9 months", timeout=90_000)
        expect(page.locator("#finding b").first).to_have_text("6 years")
        shot("3-fault-found")

        page.click("#repair-button")
        wait_until(page, lambda: payments(page)[0] >= 8, 90)
        shot("4-running")
        page.click("#worker-button")
        expect(page.locator("#status")).to_contain_text("was killed", timeout=20_000)
        page.wait_for_timeout(1500)
        at_kill = payments(page)
        expect(page.locator("#case")).to_contain_text("Paid €277", timeout=5000)  # the open booking is up to date
        shot("5-killed")
        page.wait_for_timeout(1500)
        assert payments(page) == at_kill, "payments went on after the worker was killed"

        page.click("#worker-button")
        expect(page.locator(".worker")).to_have_attribute("data-state", re.compile("waiting|working"), timeout=20_000)
        shot("6-resuming")
        expect(page.locator("#status")).to_contain_text("Finished", timeout=180_000)
        after = payments(page)
        assert after[0] > at_kill[0] and after[1] == 0, (at_kill, after)
        expect(page.locator("#result")).to_contain_text("Duplicate payments")
        cells = dict(zip(page.locator("#result th").all_inner_texts(), page.locator("#result td").all_inner_texts(), strict=True))
        for name in ("Harmed and missed without a flag", "Wrong payments", "Duplicate payments"):
            assert cells[name] == "0", (name, cells)
        shot("7-finished")

        held = number(page, "#n-held")
        for _ in range(held):
            page.click("#next-held")
            page.wait_for_timeout(250)
            if page.locator("#approve").count():
                break
        shot("8-held")
        page.click("#approve")
        wait_until(page, lambda: number(page, "#n-held") == held - 1, 60)
        expect(page.locator("#status")).to_contain_text("Finished", timeout=60_000)
        expect(page.locator("#case")).to_contain_text("A person approved", timeout=20_000)
        shot("9-approved")
        assert payments(page)[1] == 0
        print(f"{tag}: {at_kill[0]} payments at the kill, {after[0]} at the end, 0 repeated, {held} held, then 1 approved. {cells}")
        browser.close()
    if problems:
        print("PROBLEMS", *problems, sep="\n  ")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
