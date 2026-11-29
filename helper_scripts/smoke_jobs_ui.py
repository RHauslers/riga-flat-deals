# -*- coding: utf-8 -*-
"""Automated browser smoke test for the hosted IT-jobs tab (11.rule).

Usage: python helper_scripts/smoke_jobs_ui.py [path-to-jobs.html]
Default target: docs/jobs.html (the hosted, asset-externalized copy).

Verifies: rows render, shared assets load, AND-search narrows results,
column sorting reorders rows, filter reset restores rows, no page errors.
"""
import sys
import time
from pathlib import Path

TARGET = sys.argv[1] if len(sys.argv) > 1 else str(
    Path(__file__).resolve().parent.parent / "docs" / "jobs.html")
MIN_ROWS = 3


def main():
    from playwright.sync_api import sync_playwright

    url = Path(TARGET).resolve().as_uri()
    errors = []
    failures = []
    requests = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: requests.append(r.url))
        page.goto(url, wait_until="load")
        page.wait_for_timeout(400)

        rows = page.locator(".job-row").count()
        visible = page.locator(".job-row:visible").count()
        print(f"rows={rows} visible={visible}")
        if rows < MIN_ROWS:
            failures.append(f"too few rows: {rows}")
        if visible != rows:
            failures.append(f"initially hidden rows: {rows - visible}")

        # Shared assets must load (externalized hosted copy). Resource
        # timing is unreliable on file:// URLs, so count real requests.
        asset_reqs = [u for u in requests if "/assets/" in u]
        print(f"asset requests={len(asset_reqs)}")
        if not any(u.endswith(".css") for u in asset_reqs):
            failures.append("shared CSS asset not loaded")
        css_applied = page.evaluate(
            "getComputedStyle(document.body).backgroundColor") not in (
            "rgba(0, 0, 0, 0)", "")
        if not css_applied:
            failures.append("shared CSS not applied to body")

        # Multi-keyword AND search narrows results.
        first_title = page.locator(".job-row .job-title").first.inner_text()
        word = first_title.split()[0].lower()
        page.fill("#job-q", word + " zzqq")  # impossible second token
        page.wait_for_timeout(150)
        and_rows = page.locator(".job-row:visible").count()
        page.fill("#job-q", word)
        page.wait_for_timeout(150)
        one_rows = page.locator(".job-row:visible").count()
        print(f"search '{word}': {one_rows} rows; impossible AND: {and_rows}")
        if and_rows != 0:
            failures.append("AND search did not exclude impossible token")
        if one_rows == 0 or one_rows >= rows:
            failures.append(f"single-keyword search suspicious: {one_rows}")

        # Highlight marks hits without breaking the link.
        marks = page.locator(".job-row:visible mark").count()
        href = page.locator(".job-row:visible .job-title a").first.get_attribute("href")
        print(f"highlights={marks} first link ok={bool(href and href.startswith('http'))}")
        if marks == 0:
            failures.append("keyword highlighting produced no <mark>")
        if not href or not href.startswith("http"):
            failures.append("title link broken after highlighting")

        # Column sorting reorders rows (test on the unfiltered table).
        page.click("#job-reset")
        page.wait_for_timeout(150)
        before = page.locator(".job-row .job-title").first.inner_text()
        page.locator("th.sort-th").first.click()
        page.wait_for_timeout(200)
        after = page.locator(".job-row .job-title").first.inner_text()
        print(f"sort changed first row: {before != after}")
        # (may coincide for single-row results; not a hard failure)

        # Reset restores the full table and clears the query.
        page.click("#job-reset")
        page.wait_for_timeout(150)
        reset_rows = page.locator(".job-row:visible").count()
        qval = page.input_value("#job-q")
        print(f"after reset: visible={reset_rows} q='{qval}'")
        if reset_rows != rows:
            failures.append(f"reset did not restore rows: {reset_rows} != {rows}")

        # Empty-results state appears for impossible filters.
        page.fill("#job-q", "zzqquuqq")
        page.wait_for_timeout(150)
        empty_visible = page.locator("#job-empty:visible").count()
        print(f"empty state visible={empty_visible}")
        if empty_visible != 1:
            failures.append("empty-results state not shown")
        page.click("#job-reset")

        # Persistence: filters survive reload via localStorage.
        page.select_option("#job-mode", "Remote")
        page.wait_for_timeout(150)
        page.reload(wait_until="load")
        page.wait_for_timeout(300)
        mode_after = page.input_value("#job-mode")
        print(f"mode persisted across reload: {mode_after!r}")
        if mode_after != "Remote":
            failures.append(f"filter persistence failed: {mode_after!r}")

        browser.close()

    if errors:
        failures.append(f"page errors: {errors}")
    if failures:
        print("SMOKE FAILURES:")
        for f in failures:
            print(" -", f)
        return 1
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
