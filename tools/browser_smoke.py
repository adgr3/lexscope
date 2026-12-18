"""Playwright smoke test of a running local web reader at desktop and 390 px widths.

Needs a full release with DU/2010/857 and DU/2023/920; the judgment steps run with
--judgment CASE_NUMBER of a case in the local judgments.
Playwright is not a project dependency; run with any Python that has it installed.
Exit status 1 when a step fails, a JS error is logged, a request fails (HTTP 400+)
or the page overflows horizontally.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

JUDGMENT = None
VIEWPORTS = {"desktop": (1280, 800), "mobile": (390, 844)}


def browser(pw, executable):
    if executable:
        return pw.chromium.launch(executable_path=executable)
    try:
        return pw.chromium.launch()
    except Exception:
        cache = Path.home() / ".cache/ms-playwright"
        shells = sorted(cache.glob("chromium_headless_shell-*/*/chrome-headless-shell"))
        if not shells:
            raise
        return pw.chromium.launch(executable_path=str(shells[-1]))


def steps(page, url, shot):
    def heading(selector, text):
        page.locator(selector, has_text=text).first.wait_for()

    def view(route, selector, text):
        page.goto(f"{url}/#{route}")
        heading(selector, text)

    page.goto(url + "/")
    heading("h1", "Przeszukaj polskie prawo")
    shot("home")

    page.fill(".hero input", "art. 52 kp")
    page.keyboard.press("Enter")
    heading(".pagehead h1", "Przepisy")
    heading(".result .tag", "Art. 52")
    first = page.locator(".result").first.inner_text()
    assert "Kodeks pracy" in first and "Art. 52" in first, first
    shot("find")

    view(
        "act?eli=DU/2010/857&label=Art.+38a",
        ".pagehead .eyebrow",
        "Dz.U. 2010 poz. 857",
    )
    items = page.locator(".item", has_text="Art. 38a")
    assert items.count() == 2, items.count()
    shot("act-38a")
    items.nth(1).click()
    heading(".content h2", "Art. 38a")
    heading(".body", "Sędzia sportowy")
    shot("unit-38a-second")

    page.locator(".tab", has_text="Powiązania").click()
    heading(".tab.active", "Wszystkie")
    page.locator(".result").first.wait_for()
    shot("links")

    view("notice?eli=DU/2023/920", ".pagehead .eyebrow", "Tekst jednolity")
    heading("p", "Strona 1 z")
    page.locator("a", has_text="Dalej →").click()
    heading("p", "Strona 2 z")
    shot("notice")

    view("coverage", "h1", "Co obejmuje wyszukiwarka?")
    heading("h2", "Teksty jednolite")
    shot("coverage")

    if not JUDGMENT:  # --judgment: a case number present in the local judgments
        return
    view("judgments?" + urlencode({"q": JUDGMENT}), ".result h3", JUDGMENT)
    page.locator(".result", has_text=JUDGMENT).first.click()
    heading(".pagehead h1", JUDGMENT)
    body = page.locator(".body").inner_text()
    assert not re.search(r"</?(p|div|br|span)\b", body), "HTML tags in judgment"
    shot("judgment")
    page.locator("a", has_text="Dalej →").click()
    page.wait_for_url(re.compile("offset=20000"))
    page.wait_for_function(
        "t => document.querySelector('.body')?.innerText !== t", arg=body
    )
    heading("a", "← Wstecz")
    shot("judgment-page2")


def run(url, out, prefix, executable):
    from playwright.sync_api import Error, sync_playwright

    report = {}
    with sync_playwright() as pw:
        b = browser(pw, executable)
        for name, (width, height) in VIEWPORTS.items():
            page = b.new_page(viewport={"width": width, "height": height})
            page.set_default_timeout(20000)
            errors, overflow, shots, failed = [], [], [], []
            page.on(
                "response",
                lambda r, failed=failed: (
                    r.status >= 400 and failed.append(f"{r.status} {r.url}")
                ),
            )
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.on(
                "console",
                lambda m, errors=errors: m.type == "error" and errors.append(m.text),
            )

            def shot(step, page=page, name=name, overflow=overflow, shots=shots):
                wide = page.evaluate(
                    "document.documentElement.scrollWidth - window.innerWidth"
                )
                if wide > 0:
                    overflow.append({"step": step, "px": wide})
                path = out / f"{prefix}-{name}-{step}.png"
                page.screenshot(path=str(path))
                shots.append(str(path))

            failure = None
            try:
                steps(page, url, shot)
            except (AssertionError, Error) as err:  # next viewport still runs
                failure = f"{type(err).__name__}: {err}"
            report[name] = {
                "viewport": [width, height],
                "failure": failure,
                "errors": errors,
                "failed_requests": failed,
                "overflow": overflow,
                "screenshots": shots,
            }
            page.close()
        b.close()
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8754")
    p.add_argument("--out", type=Path, default=Path("data"))
    p.add_argument("--prefix", default="smoke")
    p.add_argument("--executable", help="Chromium binary, if not Playwright's own")
    p.add_argument("--judgment", help="case number in the local judgments")
    a = p.parse_args()
    global JUDGMENT
    JUDGMENT = a.judgment
    report = run(a.url.rstrip("/"), a.out, a.prefix, a.executable)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    bad = any(
        r["failure"] or r["errors"] or r["failed_requests"] or r["overflow"]
        for r in report.values()
    )
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
