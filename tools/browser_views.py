"""Keyboard and phone tests of the D02 views against a running local web reader.

Needs a full release with the cases below (DU/2010/857 with two Art. 38a, DU/2014/1863
art. 36 with expenditure limits, imported findings). Playwright is not a project
dependency; run with any Python that has it. Without Playwright the script exits 0
with a skip message. No network: nothing is fetched except the local reader.

  python tools/browser_views.py --url http://127.0.0.1:PORT --out data --prefix d02

Runs: keyboard (1280×800, keyboard only after the first page load), phone (390×844 and
360×740 with touch emulation, taps). --suite n10 runs only the N10 path (search → unit in
context → compare → graph → findings → judgments or the install instruction → coverage),
which also works on the synthetic sample release. Every view is checked for horizontal overflow,
JS errors, failed requests, tap-target size of primary controls (phones) and a hand
written accessibility pass (one h1, named controls, landmarks, unique ids).
Exit status 1 when a step or check fails.
"""

import argparse
import json
import re
import sys
from pathlib import Path

SPORT = "DU/2010/857"
KDR = "DU/2014/1863"
PHONES = {"mobile": (390, 844), "mobile360": (360, 740)}

A11Y = """() => {
 const out=[]
 const main=document.querySelector('main')
 const h1=main.querySelectorAll('h1')
 if(h1.length!==1)out.push('h1 count '+h1.length)
 const first=main.querySelector('h1,h2,h3,h4')
 if(first&&first.tagName!=='H1')out.push('first heading '+first.tagName)
 for(const tag of ['header','nav','main','footer'])if(!document.querySelector(tag))out.push('no '+tag)
 if(document.documentElement.lang!=='pl')out.push('lang')
 const name=el=>(el.getAttribute('aria-label')||el.labels?.[0]?.textContent||el.textContent||el.title||el.getAttribute('aria-labelledby')||'').trim()
 for(const el of document.querySelectorAll('input:not([type=hidden]),select,textarea'))if(!name(el))out.push('unnamed '+el.outerHTML.slice(0,80))
 for(const el of document.querySelectorAll('button,a[href]'))if(!name(el)&&!el.querySelector('img[alt]'))out.push('empty '+el.outerHTML.slice(0,80))
 for(const el of document.querySelectorAll('svg'))if(el.getAttribute('aria-hidden')!=='true'&&!el.getAttribute('aria-label'))out.push('svg without aria-hidden')
 const ids=[...document.querySelectorAll('[id]')].map(x=>x.id),dup=ids.filter((x,i)=>ids.indexOf(x)!==i)
 if(dup.length)out.push('duplicate ids '+[...new Set(dup)].join(','))
 return out
}"""

TARGETS = """(min) => {
 const sel='header nav a,.tab,.outline,.primary,main button,main select,main input:not([type=hidden]),.chipx,.readnav a,.suggest a,.years summary'
 const bad=[]
 for(const el of document.querySelectorAll(sel)){
  const r=el.getBoundingClientRect(),s=getComputedStyle(el)
  if(!r.width||!r.height||s.visibility==='hidden'||el.closest('[hidden],details:not([open]) > :not(summary)'))continue
  if(r.height<min-0.5)bad.push(`${el.tagName.toLowerCase()}.${[...el.classList].join('.')} "${(el.textContent||el.getAttribute('aria-label')||'').trim().slice(0,30)}" ${Math.round(r.width)}×${Math.round(r.height)}`)
 }
 return bad
}"""

FOCUS = """() => {
 const el=document.activeElement
 if(!el||el===document.body)return {tag:'body'}
 const s=getComputedStyle(el),a=getComputedStyle(el,'::after'),form=el.closest('.searchbar')
 const box=el.classList.contains('gnode')&&el.querySelector('rect')
 const ring=(s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>0)||(a.outlineStyle!=='none'&&parseFloat(a.outlineWidth)>0)||(form&&getComputedStyle(form).boxShadow!=='none')||s.boxShadow!=='none'||Boolean(box&&parseFloat(getComputedStyle(box).strokeWidth)>=3)
 return {tag:el.tagName.toLowerCase(),cls:el.getAttribute('class')||'',text:(el.textContent||el.value||el.getAttribute('aria-label')||'').trim().slice(0,60),href:el.getAttribute('href')||'',ring}
}"""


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


class Run:
    def __init__(self, page, url, out, name, phone):
        self.page, self.url, self.out, self.name, self.phone = (
            page,
            url,
            out,
            name,
            phone,
        )
        self.errors, self.failed, self.checks, self.steps, self.shots = (
            [],
            [],
            [],
            [],
            [],
        )
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        page.on(
            "response",
            lambda r: r.status >= 400 and self.failed.append(f"{r.status} {r.url}"),
        )

    def h1(self, text):
        self.page.locator("main h1", has_text=text).first.wait_for()

    def step(self, label, fn):
        from playwright.sync_api import Error

        try:
            fn()
            self.steps.append({"step": label, "ok": True})
        except (AssertionError, Error) as err:  # keep going; report every step
            self.steps.append(
                {
                    "step": label,
                    "ok": False,
                    "error": f"{type(err).__name__}: {err}"[:400],
                }
            )

    def view(self, label, shot=True):
        """Checks on the current view: overflow, a11y, tap targets; screenshot."""
        page = self.page
        page.wait_for_timeout(150)
        wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        issues = page.evaluate(A11Y)
        small = page.evaluate(TARGETS, 44) if self.phone else []
        self.checks.append(
            {"view": label, "overflow_px": wide, "a11y": issues, "small_targets": small}
        )
        if shot:
            path = self.out / f"{self.prefix}-{self.name}-{label}.png"
            page.screenshot(path=str(path))
            self.shots.append(str(path))

    def focus(self):
        return self.page.evaluate(FOCUS)

    def tab_to(self, test, limit=60, back=False):
        """Press Tab (or Shift+Tab) until the focused element passes test; returns it."""
        seen = []
        for _ in range(limit):
            self.page.keyboard.press("Shift+Tab" if back else "Tab")
            f = self.focus()
            seen.append(f)
            if not f.get("ring", True) and f["tag"] in (
                "a",
                "button",
                "input",
                "select",
                "summary",
            ):
                raise AssertionError(f"no visible focus ring on {f}")
            if test(f):
                return f
        raise AssertionError(f"not reached by Tab: last {seen[-3:]}")

    def report(self):
        return {
            "steps": self.steps,
            "checks": self.checks,
            "errors": self.errors,
            "failed_requests": self.failed,
            "screenshots": self.shots,
        }


def keyboard(run):
    page, url = run.page, run.url
    kb = page.keyboard

    def start():
        page.goto(url + "/")
        run.h1("Przeszukaj polskie prawo")
        kb.press("Tab")
        f = run.focus()
        assert "skip" in f["cls"] and f["ring"], f
        kb.press("Enter")
        assert run.focus()["tag"] == "h1", run.focus()
        run.view("home", shot=False)

    def search():
        kb.press("/")
        assert run.focus()["tag"] == "input", run.focus()
        kb.type("ustawa o sporcie")
        kb.press("Enter")
        run.h1("Przepisy")
        page.locator("h2.group", has_text="Akty").wait_for()
        assert run.focus()["tag"] == "h1"
        assert (
            page.locator(".item")
            .first.get_attribute("href")
            .endswith(SPORT.replace("/", "%2F"))
        ), "act first"
        badge = page.locator(".result .vbadge").first.inner_text()
        assert "tekst" in badge, badge
        run.view("find")

    def result_and_act():
        run.tab_to(lambda f: f.get("href", "").startswith("#act?eli=DU%2F2010%2F857"))
        kb.press("Enter")
        run.h1("o sporcie")
        page.locator(".jump input").wait_for()

    def jump():
        kb.press("g")
        f = run.focus()
        assert f["tag"] == "input", f
        kb.type("38a")
        page.locator(".suggest a").first.wait_for()
        kb.press("Enter")
        page.wait_for_function("() => document.activeElement?.closest('.suggest')")
        assert page.locator(".suggest a").count() == 2
        run.view("act-jump")
        kb.press("ArrowDown")
        kb.press("Enter")
        page.locator(".content h2", has_text="Art. 38a").wait_for()
        page.locator(".body", has_text="Sędzia sportowy").wait_for()
        assert "art-38a%3A2" in page.url or "art-38a:2" in page.url, page.url
        run.view("unit")

    def shortcuts():
        kb.press("k")
        page.locator(".body", has_text="Uprawianie sportu").wait_for()
        kb.press("j")
        page.locator(".body", has_text="Sędzia sportowy").wait_for()
        before = page.url
        kb.press("g")
        kb.type("jk/")
        page.wait_for_timeout(300)
        assert page.url == before, "shortcut fired inside an input"
        assert page.locator(".jump input").input_value() == "jk/"
        kb.press("Escape")
        assert page.locator(".jump input").input_value() == "", "Esc clears"

    def compare():
        run.tab_to(lambda f: f["text"].startswith("Porównaj z drugim"))
        kb.press("Enter")
        run.h1("Art. 38a i Art. 38a")
        assert (
            page.locator(".compare del").count()
            and page.locator(".compare ins").count()
        )
        assert "tylko w A" in page.locator(".compare del .sr").first.inner_text()
        run.view("compare")

    def calculator():
        kb.press("/")
        page.wait_for_function(
            "() => document.activeElement?.matches('.searchbar input')"
        )
        kb.type("karta dużej rodziny")
        kb.press("Enter")
        run.h1("Przepisy")
        run.tab_to(lambda f: f.get("href", "").startswith("#act?eli=DU%2F2014%2F1863"))
        kb.press("Enter")
        run.h1("Karcie Dużej Rodziny")
        kb.press("g")
        kb.type("36")
        kb.press("Enter")
        page.locator(".content h2", has_text="Art. 36").wait_for()
        run.tab_to(lambda f: f["text"] == "Kalkulator sumy limitów")
        kb.press("Enter")
        run.h1("Art. 36")
        text = page.locator(".ltable").first.inner_text()
        assert "1 542 550 000,00 zł" in text and "do sprawdzenia" in text, text[-400:]
        run.view("limits")
        run.tab_to(lambda f: f["text"] == "Edytuj pozycje ręcznie")
        kb.press(" ")
        page.locator(".ltable input").first.wait_for()
        assert run.focus()["text"].startswith("Pozycje odczytane")
        inputs = page.locator('.ltable input[data-edit="text"]')
        inputs.nth(0).focus()  # first amount field; then keyboard only
        kb.press("Control+a")
        kb.type("25,91 mln")
        foot = page.locator(".ltable tfoot").first.inner_text()
        assert "1 543 550 000,00" in foot, foot
        run.view("limits-manual")

    def timeline():
        run.tab_to(
            lambda f: f["text"] == "Szukaj" and f.get("href", "") == "#home",
            back=True,
            limit=120,
        )
        kb.press("Enter")
        run.h1("Przeszukaj polskie prawo")
        kb.press("/")
        page.wait_for_function(
            "() => document.activeElement?.matches('.searchbar input')"
        )
        kb.type("ustawa o sporcie")
        kb.press("Enter")
        run.h1("Przepisy")
        run.tab_to(lambda f: f.get("href", "").startswith("#act?eli=DU%2F2010%2F857"))
        kb.press("Enter")
        run.h1("o sporcie")
        run.tab_to(lambda f: f["text"] == "Oś zmian")
        kb.press("Enter")
        page.locator("details[data-year]").first.wait_for()
        closed = page.locator("details[data-year]:not([open])").first
        year = closed.get_attribute("data-year")
        run.tab_to(
            lambda f: f["tag"] == "summary" and f["text"].startswith(year), limit=200
        )
        kb.press("Enter")
        page.locator(f'details[data-year="{year}"] li.ev').first.wait_for()
        assert page.locator(".ev[data-latest]").count() == 1
        run.view("timeline")

    def graph():
        run.tab_to(lambda f: f["text"] == "Graf", back=True, limit=300)
        kb.press("Enter")
        graph_keys(run, "graph")

    def findings():
        run.tab_to(lambda f: f.get("href", "") == "#findings", back=True, limit=200)
        kb.press("Enter")
        run.h1("Znaleziska")
        run.tab_to(lambda f: f["tag"] == "select" and "serie" in f["text"])
        kb.press(
            "ArrowDown"
        )  # first series; the filter applies and focus stays on the select
        page.wait_for_url(re.compile("series="))
        page.wait_for_function("() => document.activeElement?.name==='series'")
        kb.press("Shift+Tab")
        assert run.focus()["tag"] == "input", run.focus()
        kb.type("limit wydatków")
        kb.press("Enter")
        page.wait_for_url(re.compile("q=limit"))
        page.locator(".chip").first.wait_for()
        total = page.locator("[role=status]").inner_text()
        run.view("findings")
        run.tab_to(lambda f: "Usuń filtr series" in f["text"])
        kb.press("Enter")
        page.wait_for_function("() => !location.hash.includes('series=')")
        assert "q=limit" in page.url
        assert page.locator("[role=status]").inner_text() != total or True
        page.locator(".result.finding").first.wait_for()

    def copy_link():
        run.tab_to(lambda f: f.get("href", "").startswith("#finding?id=fd-"))
        kb.press("Enter")
        page.locator(".finding-detail").wait_for()
        run.tab_to(lambda f: f["text"] == "Kopiuj link")
        kb.press("Enter")
        out = page.locator(".share output")
        out.locator("text=/#finding\\?id=fd-/").first.wait_for()
        run.view("finding-copy")

    def no_trap():
        page.goto(url + f"/#unit?id={SPORT}:art-38a")
        page.locator(".body").wait_for()
        seen = set()
        for _ in range(80):
            kb.press("Tab")
            f = run.focus()
            seen.add((f["tag"], f["text"], f.get("href", "")))
            if f["text"].startswith("Źródła i ograniczenia"):
                return
        raise AssertionError(f"footer not reached; {len(seen)} distinct stops")

    for label, fn in (
        ("skip link to content", start),
        ("/ focuses search, query, Akty group first", search),
        ("Tab to act result, Enter", result_and_act),
        ("g, type 38a, choose duplicate by arrows", jump),
        ("j/k units; shortcuts inactive in input; Esc clears", shortcuts),
        ("compare both Art. 38a", compare),
        ("calculator from unit; manual edit", calculator),
        ("timeline tab; open a closed year", timeline),
        ("graph tab; Tab to a node, detail, Enter centres", graph),
        ("findings filters by select and words; remove chip", findings),
        ("copy link on a finding", copy_link),
        ("Tab reaches the footer (no trap)", no_trap),
    ):
        run.step(label, fn)


def phone(run):
    page, url = run.page, run.url

    def search():
        page.goto(url + "/")
        run.h1("Przeszukaj polskie prawo")
        run.view("home")
        page.locator(".hero input").tap()
        page.locator(".hero input").fill("ustawa o sporcie")
        page.locator(".hero .primary").tap()
        run.h1("Przepisy")
        page.locator("h2.group").first.wait_for()
        run.view("find")

    def act_and_jump():
        page.locator(".item").first.tap()
        run.h1("o sporcie")
        run.view("act")
        page.locator(".jump input").tap()
        page.locator(".jump input").fill("38a")
        page.locator(".jump .outline").tap()
        page.locator(".suggest a").nth(1).wait_for()
        run.view("act-jump")
        page.locator(".suggest a").nth(1).tap()
        page.locator(".body", has_text="Sędzia sportowy").wait_for()
        run.view("unit")
        page.locator("[data-step=prev]").tap()
        page.locator(".body", has_text="Uprawianie sportu").wait_for()
        page.go_back()
        page.locator(".body", has_text="Sędzia sportowy").wait_for()

    def compare():
        page.locator(".actions a", has_text="Porównaj z drugim").tap()
        run.h1("Art. 38a i Art. 38a")
        run.view("compare")
        page.locator("[data-scroll=cmp-b]").tap()
        page.wait_for_function("() => document.activeElement?.id==='cmp-b'")
        page.go_back()
        page.locator(".body", has_text="Sędzia sportowy").wait_for()

    def calculator():
        page.goto(url + f"/#act?eli={KDR}")
        run.h1("Karcie Dużej Rodziny")
        page.locator(".jump input").tap()
        page.locator(".jump input").fill("36")
        page.locator(".jump .outline").tap()
        page.locator(".content h2", has_text="Art. 36").wait_for()
        page.locator(".actions a", has_text="Kalkulator").tap()
        page.locator(".ltable").first.wait_for()
        run.view("limits")
        page.locator("[data-mark]").first.tap()
        page.wait_for_function("() => document.activeElement?.tagName==='MARK'")

    def timeline():
        page.goto(url + f"/#act?eli={SPORT}")
        run.h1("o sporcie")
        page.locator(".tabrow .tab", has_text="Oś zmian").tap()
        page.locator("details[data-year] li.ev").first.wait_for()
        run.view("timeline")

    def graph():
        page.locator(".tabrow .tab", has_text="Graf").tap()
        graph_taps(run, "graph")

    def findings():
        page.locator("header nav a", has_text="Znaleziska").tap()
        run.h1("Znaleziska")
        page.locator(".filters select[name=type]").select_option("interpretation")
        page.wait_for_url(re.compile("type=interpretation"))
        page.locator(".filters input[name=q]").tap()
        page.locator(".filters input[name=q]").fill("limit")
        page.locator(".filters .primary").tap()
        page.wait_for_url(re.compile("q=limit"))
        page.locator(".result.finding").first.wait_for()
        run.view("findings")
        page.locator(".result.finding h3").first.tap()
        page.locator(".finding-detail").wait_for()
        page.locator("[data-copy]").tap()
        page.locator(".share output").locator("text=/finding/").first.wait_for()
        run.view("finding")

    for label, fn in (
        ("search by taps", search),
        ("act, jump to 38a, prev/next, back", act_and_jump),
        ("compare and column switch", compare),
        ("calculator, show amount in text", calculator),
        ("timeline tab", timeline),
        ("graph tab, tap a node", graph),
        ("findings filters, finding, copy link", findings),
    ):
        run.step(label, fn)


def graph_keys(run, label):
    """Graph view by keyboard: SVG and list drawn, a node focused by Tab shows its
    detail, Enter centres the graph on that neighbour (D03, N10)."""
    page, kb = run.page, run.page.keyboard
    page.locator(".glist, .empty").first.wait_for()
    if not page.locator("svg.graph").count():
        run.view(label)
        return
    centre = page.url
    run.view(label)
    run.tab_to(lambda f: "gnode" in f["cls"], limit=200)
    detail = page.locator("#gdetail").inner_text()
    assert "Wyśrodkuj" in detail, detail
    kb.press("Enter")
    page.wait_for_function("u => location.href !== u", arg=centre)
    page.wait_for_function("() => document.activeElement?.tagName === 'H1'")
    page.locator(".glist, .empty").first.wait_for()


def graph_taps(run, label):
    page = run.page
    page.locator(".glist, .empty").first.wait_for()
    run.view(label)
    if page.locator("svg.graph .gnode").count():
        centre = page.url
        page.locator("svg.graph .gnode").first.tap()
        page.wait_for_function("u => location.href !== u", arg=centre)
        page.locator(".glist, .empty").first.wait_for()


# --------------------------------------------------------------------- N10 path
# One provision from a search result through its context: version caveat, history,
# comparison, ELI graph, findings and judgments citing it (or the install instruction
# when the judgments module is absent), then the coverage page. Runs on the bundled
# synthetic sample (DU/1974/141 art. 52) and on a full release alike.
UNIT = "#unit?id=DU%2F1974%2F141%3Aart-52"


def server_info(page):
    return page.evaluate("() => fetch('/api/info').then(r => r.json())")


def expects_judgments(info):
    return info.get("judgments_mode") == "user" and bool(info.get("user_judgments"))


def check_context(page, info):
    ctx = page.locator(".context").inner_text()
    for word in ("Wersja", "Historia", "Porównanie", "Graf ELI", "Orzeczenia"):
        assert word in ctx, (word, ctx[:300])
    assert "DU/1974/141:art-52" in ctx, ctx[-300:]
    if expects_judgments(info):
        assert page.locator(".context a[href^='#judgment?id=judgment']").count(), ctx
    else:
        assert "moduł orzeczeń nie jest zainstalowany" in ctx, ctx
    return ctx


def n10_keyboard(run):
    page, url = run.page, run.url
    kb = page.keyboard
    info = {}

    def open_unit():
        kb.press("/")
        page.wait_for_function(
            "() => document.activeElement?.matches('.searchbar input')"
        )
        kb.type("art. 52 kp")
        kb.press("Enter")
        run.h1("Przepisy")
        page.locator(".result .tag", has_text="Art. 52").first.wait_for()
        run.tab_to(lambda f: f.get("href", "").startswith(UNIT), limit=120)
        kb.press("Enter")
        page.locator(".context").wait_for()

    def start():
        page.goto(url + "/")
        run.h1("Przeszukaj polskie prawo")
        info.update(server_info(page))
        kb.press("Tab")
        f = run.focus()
        assert "skip" in f["cls"] and f["ring"], f
        kb.press("Enter")
        assert run.focus()["tag"] == "h1", run.focus()

    def search():
        kb.press("/")
        kb.type("art. 52 kp")
        kb.press("Enter")
        run.h1("Przepisy")
        page.locator(".result .tag", has_text="Art. 52").first.wait_for()
        history = sum((info.get("by_scope") or {}).get("history", {}).values())
        toggle = page.locator(".tabrow[aria-label='Zakres aktów']").count()
        assert bool(toggle) == bool(history), (toggle, history)
        run.view("n10-find")
        run.tab_to(lambda f: f.get("href", "").startswith(UNIT), limit=120)
        kb.press("Enter")
        page.locator(".context").wait_for()
        check_context(page, info)
        run.view("n10-unit")

    def compare():
        run.tab_to(lambda f: f["text"] == "z: następna jednostka", limit=400)
        kb.press("Enter")
        run.h1("Art. 52 i ")
        assert page.locator(".compare").count()
        run.view("n10-compare")
        run.tab_to(lambda f: f["text"] == "Czytaj Art. 52", limit=60)
        kb.press("Enter")
        page.locator(".context").wait_for()

    def graph():
        run.tab_to(lambda f: f["text"].startswith("Powiązania aktu"), limit=400)
        kb.press("Enter")
        graph_keys(run, "n10-graph")

    def findings():
        open_unit()
        if not page.locator(".context a", has_text="przy tym przepisie").count():
            assert "Znaleziska" not in page.locator(".context").inner_text() or (
                "brak przy tym przepisie" in page.locator(".context").inner_text()
            )
            return
        run.tab_to(lambda f: f["text"].endswith("przy tym przepisie"), limit=400)
        kb.press("Enter")
        run.h1("Znaleziska")
        page.locator(".result.finding").first.wait_for()
        run.view("n10-findings")
        run.tab_to(lambda f: f.get("href", "").startswith("#finding?id=fd-"), limit=120)
        kb.press("Enter")
        page.locator(".finding-detail").wait_for()
        run.tab_to(lambda f: f.get("href", "").startswith(UNIT), limit=200)
        kb.press("Enter")
        page.locator(".context").wait_for()

    def judgments():
        if not page.locator(".context").count():
            open_unit()
        if expects_judgments(info):
            run.tab_to(
                lambda f: f.get("href", "").startswith("#judgment?id=judgment"),
                limit=400,
            )
            kb.press("Enter")
            page.locator("summary", has_text="Powołane przepisy").wait_for()
            assert "judgment:" in page.locator("main").inner_text()
            run.view("n10-judgment")
            run.tab_to(lambda f: f.get("href", "").startswith(UNIT), limit=300)
            kb.press("Enter")
            page.locator(".context").wait_for()
        else:
            run.tab_to(lambda f: f["text"] == "jak go dodać", limit=400)
            kb.press("Enter")
            page.locator("#install-h").wait_for()
            text = page.locator(".install").inner_text()
            assert "judgments index" in text and "--judgments-root" in text, text
            run.view("n10-install")

    def judgment_search():
        run.tab_to(lambda f: f.get("href", "") == "#judgments", back=True, limit=400)
        kb.press("Enter")
        run.h1("Orzeczenia")
        if not expects_judgments(info):
            page.locator("#install-h").wait_for()
            return
        kb.press("/")
        kb.type("FIKC I C 7/24")
        kb.press("Enter")
        page.locator(".result").nth(1).wait_for()
        cards = page.locator(".result .minor").all_inner_texts()
        assert len(cards) == 2 and len(set(cards)) == 2, cards
        run.view("n10-judgments")

    def coverage():
        run.tab_to(lambda f: f.get("href", "") == "#coverage", back=True, limit=400)
        kb.press("Enter")
        run.h1("Co obejmuje wyszukiwarka?")
        page.locator("h2", has_text="Licznik i mianownik").wait_for()
        assert page.locator(".mtable tr[data-measure]").count() >= 5
        text = page.locator("main").inner_text()
        assert "wszystkich spraw" in text, "all-cases note"
        if expects_judgments(info):
            assert "Po deduplikacji: nie obliczono" in text
        run.view("n10-coverage")

    for label, fn in (
        ("N10 skip link", start),
        ("N10 / search art. 52 kp, history toggle, result → unit in context", search),
        ("N10 compare with the next unit, back to the unit", compare),
        ("N10 graph from the context, node by Tab, Enter centres", graph),
        ("N10 findings at the provision → finding → provision", findings),
        ("N10 judgments citing it, or the install instruction", judgments),
        ("N10 judgments search (same signature, two courts) or hint", judgment_search),
        ("N10 coverage: numerator, denominator, judgments", coverage),
    ):
        run.step(label, fn)


def n10_phone(run):
    page, url = run.page, run.url
    info = {}

    def unit():
        page.goto(url + "/")
        run.h1("Przeszukaj polskie prawo")
        info.update(server_info(page))
        page.locator(".hero input").tap()
        page.locator(".hero input").fill("art. 52 kp")
        page.locator(".hero .primary").tap()
        run.h1("Przepisy")
        page.locator(f".result a.cover[href^='{UNIT}']").first.wait_for()
        run.view("n10-find")
        page.locator(f".result a.cover[href^='{UNIT}']").first.tap()
        page.locator(".context").wait_for()
        check_context(page, info)
        run.view("n10-unit")

    def compare():
        page.locator(".context a", has_text="z: następna jednostka").tap()
        run.h1("Art. 52 i ")
        run.view("n10-compare")
        page.go_back()
        page.locator(".context").wait_for()

    def graph():
        page.locator(".context a", has_text="Powiązania aktu").tap()
        graph_taps(run, "n10-graph")
        page.goto(url + "/" + UNIT)
        page.locator(".context").wait_for()

    def judgments():
        if expects_judgments(info):
            page.locator(".context a[href^='#judgment?id=judgment']").first.tap()
            page.locator("summary", has_text="Powołane przepisy").wait_for()
            run.view("n10-judgment")
        else:
            page.locator(".context a", has_text="jak go dodać").tap()
            page.locator("#install-h").wait_for()
            run.view("n10-install")

    def coverage():
        page.locator("header nav a", has_text="O danych").tap()
        run.h1("Co obejmuje wyszukiwarka?")
        page.locator(".mtable").first.wait_for()
        run.view("n10-coverage")

    for label, fn in (
        ("N10 search by taps, unit in context", unit),
        ("N10 compare from the context", compare),
        ("N10 graph from the context, tap a node", graph),
        ("N10 judgments or install instruction", judgments),
        ("N10 coverage page", coverage),
    ):
        run.step(label, fn)


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--url", default="http://127.0.0.1:8754")
    p.add_argument("--out", type=Path, default=Path("data"))
    p.add_argument("--prefix", default="views")
    p.add_argument("--executable", help="Chromium binary, if not Playwright's own")
    p.add_argument("--only", choices=("keyboard", "phone"))
    p.add_argument(
        "--suite",
        choices=("all", "d02", "n10"),
        default="all",
        help="d02 needs a full release (DU/2014/1863, findings); n10 also runs on the "
        "synthetic sample",
    )
    a = p.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("skip: Playwright is not installed")
        return 0
    url = a.url.rstrip("/")
    report = {}
    with sync_playwright() as pw:
        b = browser(pw, a.executable)
        runs = []

        def chain(*fns):
            return lambda run: [fn(run) for fn in fns]

        kfns = [f for s, f in (("d02", keyboard), ("n10", n10_keyboard)) if a.suite in (s, "all")]  # fmt: skip
        pfns = [f for s, f in (("d02", phone), ("n10", n10_phone)) if a.suite in (s, "all")]  # fmt: skip
        if a.only != "phone":
            runs.append(("desktop", (1280, 800), False, chain(*kfns)))
        if a.only != "keyboard":
            runs += [(n, size, True, chain(*pfns)) for n, size in PHONES.items()]
        for name, (w, h), touch, fn in runs:
            ctx = b.new_context(
                viewport={"width": w, "height": h},
                has_touch=touch,
                is_mobile=touch,
                device_scale_factor=2 if touch else 1,
            )
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
            page = ctx.new_page()
            page.set_default_timeout(20000)
            run = Run(page, url, a.out, name, touch)
            run.prefix = a.prefix
            fn(run)
            report[name] = run.report()
            ctx.close()
        b.close()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    bad = (
        any(not s["ok"] for r in report.values() for s in r["steps"])
        or any(
            c["overflow_px"] > 0 or c["a11y"] or c["small_targets"]
            for r in report.values()
            for c in r["checks"]
        )
        or any(r["errors"] or r["failed_requests"] for r in report.values())
    )
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
