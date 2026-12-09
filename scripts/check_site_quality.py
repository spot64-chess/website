"""Opt-in browser checks for the built site; independent of Pages validation."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from threading import Thread
from typing import Iterator
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BUDGETS = ROOT / "scripts/fixtures/site_quality.json"
VIEWPORTS = ((320, 740), (768, 1024), (1440, 900))
DESKTOP = VIEWPORTS[-1]
PAGES = ("/", "/docs/", "/docs/configuration.html", "/docs/user-guide.html")


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def serve(site: Path) -> Iterator[str]:
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(QuietHandler, directory=str(site))
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@contextmanager
def open_page(
    browser: Browser,
    origin: str,
    size: tuple[int, int],
    scheme: str = "light",
) -> Iterator[Page]:
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        device_scale_factor=1,
        color_scheme=scheme,
        reduced_motion="reduce",
        locale="en-US",
        service_workers="block",
    )
    # No external requests (including future third-party embeds); routing also
    # disables the HTTP cache, separately from creating a fresh context.
    context.route(
        "**/*",
        lambda route: route.continue_()
        if route.request.url.startswith(origin + "/")
        else route.abort(),
    )
    try:
        yield context.new_page()
    finally:
        context.close()


class Checks:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def require(self, condition: bool, message: str) -> None:
        if not condition:
            self.failures.append(message)

    def named(
        self, scope: Page | Locator, role: str, name: str, count: int = 1
    ) -> None:
        found = scope.get_by_role(role, name=name, exact=True).count()
        self.require(
            found == count, f"{role} {name!r}: expected {count}, found {found}"
        )

    def focus(self, page: Page, selector: str | None = None) -> None:
        state = page.evaluate(
            """selector => {
          const element = document.activeElement, style = getComputedStyle(element);
          const rect = element.getBoundingClientRect();
          return {
            matches: !selector || element.matches(selector),
            description: element.tagName + ' ' + element.textContent.trim().slice(0, 70),
            visible: element.matches(':focus-visible') && style.visibility === 'visible' &&
              Number(style.opacity) > 0 && rect.width > 1 && rect.height > 1 &&
              rect.right > 0 && rect.left < innerWidth && rect.bottom > 0 && rect.top < innerHeight,
            outline: style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 2 &&
              style.outlineColor !== 'rgba(0, 0, 0, 0)'
          };
        }""",
            selector,
        )
        self.require(
            state["matches"],
            f"expected focus on {selector}, got {state['description']}",
        )
        self.require(
            state["visible"] and state["outline"],
            f"{state['description']}: keyboard focus is not visibly outlined",
        )

    def contrast(self, page: Page, selector: str, minimum: float = 4.5) -> None:
        # Deliberately sample text on flat backgrounds, not screenshots of
        # artwork or arbitrary gradients. Walk through transparent ancestors.
        samples = page.locator(selector).evaluate_all("""elements => elements.map(element => {
          const rgb = value => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = value; ctx.fillRect(0, 0, 1, 1);
            return Array.from(ctx.getImageData(0, 0, 1, 1).data);
          };
          const lum = rgb => rgb.slice(0, 3).map(channel => {
            const s = channel / 255;
            return s <= .04045 ? s / 12.92 : ((s + .055) / 1.055) ** 2.4;
          }).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
          const fg = rgb(getComputedStyle(element).color);
          const label = element.textContent.trim().slice(0, 70);
          for (let node = element; node; node = node.parentElement) {
            const style = getComputedStyle(node), bg = rgb(style.backgroundColor);
            if (Number(style.opacity) !== 1 || fg[3] !== 255) return {label, ratio: null};
            if (style.backgroundImage !== 'none' && !style.backgroundImage.startsWith('linear-gradient('))
              return {label, ratio: null};
            // Running links use an underline gradient, not a text background.
            if (style.backgroundImage !== 'none' && !node.matches('a')) return {label, ratio: null};
            if (bg[3] === 0) continue;
            if (bg[3] !== 255) return {label, ratio: null};
            const l = [lum(fg), lum(bg)].sort((a,b) => a-b);
            return {label, ratio: (l[1] + .05)/(l[0] + .05)};
          }
          return {label, ratio: null};
        })""")
        self.require(bool(samples), f"contrast selector matched nothing: {selector}")
        for sample in samples:
            ratio = sample["ratio"]
            detail = "unsupported background" if ratio is None else f"{ratio:.2f}:1"
            self.require(
                ratio is not None and ratio >= minimum,
                f"contrast {selector} ({sample['label']}): {detail}; need {minimum}:1",
            )

    def layout(self, page: Page, selector: str) -> None:
        widths = page.evaluate(
            "() => [document.documentElement.scrollWidth, innerWidth]"
        )
        self.require(
            widths[0] <= widths[1] + 1,
            f"horizontal page overflow: {widths[0]}px at {widths[1]}px",
        )
        boxes = page.locator(selector).evaluate_all("""elements => elements.map(element => {
          const r = element.getBoundingClientRect();
          return [element.textContent.trim().slice(0, 50), r.left, r.right, r.width];
        })""")
        self.require(bool(boxes), f"layout selector matched nothing: {selector}")
        for name, left, right, width in boxes:
            self.require(
                width > 0 and left >= -1 and right <= widths[1] + 1,
                f"{selector} ({name}): outside viewport ({left:.0f}–{right:.0f}px)",
            )

    def table_words(self, page: Page, selector: str) -> None:
        # Inspect rendered text ranges, not table width: tables may (and should)
        # scroll locally rather than squeezing a column until prose fragments.
        words = page.locator(selector).evaluate_all("""cells => {
          const broken = [];
          const range = document.createRange();
          for (const cell of cells) {
            const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
            for (let node; (node = walker.nextNode());) {
              // Code, URLs and hyphenated identifiers have different wrap rules.
              if (node.parentElement.closest('code, pre')) continue;
              for (const match of node.data.matchAll(/\\S+/g)) {
                if (!/^[("'“‘]*[A-Za-z]+[)"'”’.,;:!?]*$/.test(match[0])) continue;
                range.setStart(node, match.index);
                range.setEnd(node, match.index + match[0].length);
                const lines = new Set(Array.from(range.getClientRects(),
                  rect => rect.top));
                if (lines.size > 1) broken.push(match[0]);
              }
            }
          }
          return broken;
        }""")
        self.require(
            not words,
            f"table cells break {len(words)} prose word(s) mid-word: {', '.join(words[:8])}",
        )

    def still(self, page: Page, selector: str) -> None:
        motion = page.locator(selector).evaluate_all("""elements => elements.map(element => {
          const style = getComputedStyle(element);
          return [element.tagName + '.' + element.className,
            style.opacity, style.transform, style.scale,
            Math.max(...[style.transitionDuration, style.animationDuration].flatMap(
              v => v.split(',').map(s => parseFloat(s) * (s.trim().endsWith('ms') ? 1 : 1000)))),
            element.getAnimations().some(a => a.playState === 'running' &&
              a.effect.getComputedTiming().endTime > 10)];
        })""")
        self.require(
            bool(motion), f"reduced-motion selector matched nothing: {selector}"
        )
        for label, opacity, transform, scale, milliseconds, running in motion:
            self.require(
                opacity == "1"
                and transform == "none"
                and scale == "none"
                and milliseconds <= 10
                and not running,
                f"reduced motion {label}: opacity={opacity}, transform={transform}, "
                f"scale={scale}, duration={milliseconds}ms, running={running}",
            )


def skip_to_content(page: Page, checks: Checks, target: str) -> None:
    page.keyboard.press("Tab")
    checks.focus(page, ".skip-link")
    page.keyboard.press("Enter")
    checks.require(
        urlsplit(page.url).fragment == target, f"skip link did not reach #{target}"
    )
    page.keyboard.press("Tab")
    checks.focus(page, f"#{target} *")


def landing_checks(page: Page, checks: Checks, width: int) -> None:
    initial_url = page.url
    checks.named(page, "link", "Spot64 source code on GitHub")
    checks.named(page, "link", "Download Spot64", 2)
    checks.named(page, "img", "Spot64 Play screen with a chess starting position")
    checks.named(
        page,
        "img",
        "Spot64 Analysis Board with its navigation, chessboard and move list",
    )
    checks.named(page, "link", "Read the documentation")
    if width >= 640:
        checks.named(page, "navigation", "Main navigation")
        checks.named(page, "link", "Game review")
        checks.named(page, "link", "Practice")
    checks.contrast(
        page,
        "h1, .hero__lead, .download-platform, .small, [data-download], #practice summary, .footer-links a",
    )
    checks.layout(
        page,
        "h1, .hero__cta, [data-download], .github-link, .app-frame, #practice summary, .footer-links a",
    )
    checks.require(
        page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"),
        "reduced-motion browser preference inactive",
    )
    checks.still(page, "h1, .hero__lead, .hero [data-download], .ly-collage")
    skip_to_content(page, checks, "main")
    checks.focus(page, ".hero [data-download]")
    # Reach the FAQ and documentation using keyboard only; check each focus,
    # and use the native details control without clicking an element.
    summary = page.locator("#practice summary").first
    reached_docs = False
    toggled = False
    for _ in range(30):
        page.keyboard.press("Tab")
        checks.focus(page)
        if summary.evaluate("element => element === document.activeElement"):
            was_open = summary.evaluate("element => element.parentElement.open")
            page.keyboard.press("Space")
            toggled = (
                summary.evaluate("element => element.parentElement.open") != was_open
            )
        if page.evaluate(
            "document.activeElement.matches('.footer-links a[href=\"docs/\"]')"
        ):
            reached_docs = True
            page.keyboard.press("Enter")
            page.wait_for_url("**/docs/")
            break
    checks.require(toggled, "FAQ summary was not reached and toggled with the keyboard")
    checks.require(reached_docs, "documentation link was not reached with the keyboard")
    if reached_docs:
        checks.named(page, "heading", "Spot64 documentation")
    # A separate keyboard walk exercises the header controls skipped above.
    page.goto("about:blank")
    page.goto(initial_url, wait_until="networkidle")
    for selector in (
        ".skip-link",
        ".nav__logo",
        *(
            (".nav__links a[href='#review']", ".nav__links a[href='#practice']")
            if width >= 640
            else ()
        ),
        ".github-link",
    ):
        page.keyboard.press("Tab")
        checks.focus(page, selector)
    page.locator("#practice h2").evaluate("element => element.scrollIntoView()")
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    checks.still(page, "#practice h2, #practice h2 span, #practice .mo-la__sub")


def docs_checks(page: Page, checks: Checks, path: str, width: int) -> None:
    checks.named(page, "link", "Spot64 documentation")
    checks.named(page, "navigation", "Site")
    checks.named(page, "navigation", "Documentation")
    checks.named(page.locator(".docs-nav"), "link", "User guide")
    checks.contrast(
        page,
        ".docs-home, .docs-nav h2, .docs-nav a, .docs-content h1, .docs-content a, .docs-footer p",
    )
    checks.table_words(page, ".docs-content :is(td, th)")
    checks.layout(page, ".docs-home, .docs-content, .docs-content h1, .docs-nav")
    if path != "/docs/":
        checks.require(
            page.locator(".docs-nav a[aria-current=page]").count() == 1,
            "documentation page must have one current navigation link",
        )
    initial_url = page.url
    skip_to_content(page, checks, "content")
    if width <= 860:
        # Drop the fragment and document's tab starting point. Reloading the
        # content fragment would start the new keyboard walk inside main.
        page.goto("about:blank")
        page.goto(initial_url, wait_until="networkidle")
        page.keyboard.press("Tab")
        checks.focus(page, ".skip-link")
        page.keyboard.press("Tab")
        checks.focus(page, ".docs-home")
        page.keyboard.press("Tab")
        checks.focus(page, ".docs-pages")
        page.keyboard.press("Enter")
        checks.require(
            urlsplit(page.url).fragment == "pages",
            "Pages link did not reach navigation",
        )
        page.keyboard.press("Tab")
        checks.focus(page, ".docs-nav a")


def accessibility(browser: Browser, origin: str) -> list[str]:
    failures = []
    for path in PAGES:
        for size in VIEWPORTS:
            for scheme in ("light",) if path == "/" else ("light", "dark"):
                checks = Checks()
                with open_page(browser, origin, size, scheme) as page:
                    page.goto(origin + path, wait_until="domcontentloaded")
                    if path == "/":
                        checks.still(
                            page, "h1, .hero__lead, .hero [data-download], .ly-collage"
                        )
                    page.wait_for_load_state("networkidle")
                    page.evaluate("document.fonts.ready.then(() => true)")
                    if path == "/":
                        landing_checks(page, checks, size[0])
                    else:
                        docs_checks(page, checks, path, size[0])
                failures.extend(
                    f"{path} {size[0]}x{size[1]} {scheme}: {failure}"
                    for failure in checks.failures
                )
    return failures


def measure(browser: Browser, origin: str, path: str) -> dict[str, int | float]:
    with open_page(browser, origin, DESKTOP) as page:
        errors: list[str] = []
        page.on(
            "response",
            lambda response: errors.append(f"{response.status} {response.url}")
            if response.status >= 400
            else None,
        )
        page.on(
            "requestfailed",
            lambda request: errors.append(f"failed {request.url}")
            if request.url.startswith(origin + "/")
            else None,
        )
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(origin + path, wait_until="networkidle")
        page.evaluate("document.fonts.ready.then(() => true)")
        if errors:
            raise RuntimeError(f"{path}: " + "; ".join(errors))
        return page.evaluate("""() => {
          const navigation = performance.getEntriesByType('navigation')[0];
          const entries = [navigation, ...performance.getEntriesByType('resource')];
          if (entries.some(e => !e.name.startsWith(location.origin + '/') || !e.encodedBodySize))
            throw new Error('expected nonempty, local cold-load resources only');
          return {
            requests: entries.length,
            content_bytes: entries.reduce((sum,e) => sum + e.encodedBodySize, 0),
            dom_content_loaded_ms: navigation.domContentLoadedEventEnd,
            load_ms: navigation.loadEventEnd
          };
        }""")


def budget_failures(
    path: str, samples: list[dict[str, int | float]], budget: dict[str, int]
) -> list[str]:
    failures = []
    for field, limit in budget.items():
        actual = max(sample[field] for sample in samples)
        if actual > limit:
            failures.append(
                f"{path}: {field} {actual} exceeds budget {limit}; inspect newly loaded resources"
            )
    return failures


def tree_digest(site: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(site.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(site).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=ROOT / "site")
    parser.add_argument(
        "--product-commit", required=True, help="commit used to build the documentation"
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--report", type=Path, required=True, help="JSON output path, outside site/"
    )
    args = parser.parse_args()
    if args.runs < 3:
        parser.error("--runs must be at least 3")
    site = args.site.resolve()
    if args.report.resolve().is_relative_to(site):
        parser.error("the report must not be written into the published site")
    if not all(
        (site / path.lstrip("/") / "index.html").is_file()
        if path.endswith("/")
        else (site / path.lstrip("/")).is_file()
        for path in PAGES
    ):
        parser.error("built pages are missing; run scripts/build_docs.py first")
    budget_bytes = BUDGETS.read_bytes()
    budgets = json.loads(budget_bytes)
    report = {
        "checker_commit": git("rev-parse", "HEAD"),
        "checker_dirty": bool(git("status", "--porcelain")),
        "site_path": str(site),
        "product_commit": args.product_commit,
        "site_sha256": tree_digest(site),
        "budget_sha256": hashlib.sha256(budget_bytes).hexdigest(),
        "checker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "playwright": version("playwright"),
        "markdown": version("markdown"),
        "viewport": list(DESKTOP),
        "accessibility_viewports": [list(size) for size in VIEWPORTS],
        "condition": "headless Chromium; localhost HTTP; fresh context; cache disabled; scale 1; light; reduced motion; no throttling; external requests blocked",
        "pages": {},
    }
    with serve(site) as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            report["chromium"] = browser.version
            failures = []
            for path in PAGES:
                samples = [measure(browser, origin, path) for _ in range(args.runs)]
                report["pages"][path] = {
                    "samples": samples,
                    "median": {
                        key: median(sample[key] for sample in samples)
                        for key in samples[0]
                    },
                    "budget": budgets[path],
                }
                failures.extend(budget_failures(path, samples, budgets[path]))
            failures.extend(accessibility(browser, origin))
        finally:
            browser.close()
    report["failures"] = failures
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for failure in failures:
        print(f"FAIL: {failure}")
    print(f"{'FAIL' if failures else 'PASS'}: site quality; report: {args.report}")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
