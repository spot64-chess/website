"""Capture two built website trees in Chromium and write an advisory visual report."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import platform
import threading
from urllib.parse import quote

from PIL import Image, ImageChops, ImageOps
from playwright.sync_api import Error, sync_playwright

from deployment import is_commit

PROFILES = {
    "desktop": {"device": "Desktop Chrome", "width": 1440, "height": 900},
    "phone": {"device": "Pixel 7", "width": 390, "height": 844},
}
# Initial visual aid, not a calibrated noise detector: 15 unchanged Chromium
# captures (105 pairs per profile) on macOS peaked at a channel delta of 8 on
# desktop and 2 on phone. Use twice the observed maximum; retain all raw deltas.
CHANNEL_TOLERANCE = 16


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def serve(root):
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=root)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def inventory(root):
    return sorted(path.relative_to(root).as_posix() for path in (
        root / "index.html", *root.joinpath("docs").rglob("*.html"),
    ) if path.is_file())


def provenance(root, expected_commit, expected_product, allow_dirty):
    result = {"expected_website": expected_commit, "expected_product": expected_product,
              "website": None, "product": None, "issues": []}
    try:
        receipt = json.loads((root / "docs/deployment.json").read_text(encoding="utf-8"))
        for source in ("website", "product"):
            entry = receipt[source]
            if not is_commit(entry["commit"]) or type(entry["clean"]) is not bool:
                raise ValueError(f"invalid {source} identity")
            result[source] = {key: entry[key] for key in ("commit", "clean")}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["issues"].append(f"Build receipt unavailable or invalid: {exc}")
        return result
    for source, expected in (("website", expected_commit), ("product", expected_product)):
        entry = result[source]
        if expected is not None and entry["commit"] != expected:
            result["issues"].append(f"{source} checkout does not match the requested commit")
        if not entry["clean"] and not allow_dirty:
            result["issues"].append(f"{source} was dirty at build time")
    return result


def file_id(route, profile):
    return f"{profile}-{sha256(route.encode()).hexdigest()[:16]}"


def capture_side(browser, devices, root, output, name, metadata):
    pages = inventory(root)
    records = {}
    if not pages:
        metadata["issues"].append("No built landing or documentation pages found")
        return {"provenance": metadata, "pages": pages, "records": records}
    for profile, settings in PROFILES.items():
        context = browser.new_context(
            **(devices[settings["device"]] | {
                "viewport": {"width": settings["width"], "height": settings["height"]},
                "device_scale_factor": 1, "locale": "en-US", "timezone_id": "UTC",
                "color_scheme": "light", "reduced_motion": "reduce", "service_workers": "block",
            })
        )
        with serve(root) as origin:
            for route in pages:
                page = context.new_page()
                errors = []
                filename = f"{name}/{file_id(route, profile)}.png"
                path = output / filename
                path.parent.mkdir(exist_ok=True)

                def local_only(request_route):
                    if request_route.request.url.startswith(origin + "/"):
                        request_route.continue_()
                    else:
                        errors.append(f"External resource excluded: {request_route.request.url}")
                        request_route.abort()

                page.route("**/*", local_only)
                page.on("pageerror", lambda error: errors.append(f"Script error: {error}"))
                page.on("requestfailed", lambda request: errors.append(f"Request failed: {request.url}"))
                page.on("response", lambda response: errors.append(
                    f"HTTP {response.status}: {response.url}") if response.status >= 400 else None)
                try:
                    response = page.goto(f"{origin}/{quote(route)}", wait_until="networkidle", timeout=15_000)
                    if response is None or not response.ok:
                        errors.append("Document response unavailable or unsuccessful")
                    if page.url != f"{origin}/{quote(route)}":
                        errors.append("Document redirected away from the requested route")
                    page.wait_for_function("document.fonts.status === 'loaded'", timeout=10_000)
                    page.screenshot(path=path, animations="disabled", caret="hide", scale="css", timeout=10_000)
                except Error as exc:
                    errors.append(f"Capture failed: {exc}")
                finally:
                    page.close()
                records[(route, profile)] = {"image": filename if path.is_file() else None,
                                             "issues": list(dict.fromkeys(errors))}
        context.close()
    return {"provenance": metadata, "pages": pages, "records": records}


def pixels(before, after, difference):
    """Compare decoded RGB pixels, retaining low-amplitude differences."""
    with Image.open(before) as a, Image.open(after) as b:
        a, b = a.convert("RGB"), b.convert("RGB")
        if a.size != b.size:
            raise ValueError(f"Screenshot dimensions differ: {a.size} vs {b.size}")
        delta = ImageChops.difference(a, b)
        red, green, blue = delta.split()
        peak = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        raw = peak.point(lambda x: 255 if x else 0)
        mask = peak.point(lambda x: 255 if x > CHANNEL_TOLERANCE else 0)
        count = mask.histogram()[255]
        raw_count = raw.histogram()[255]
        result = {"changed_pixels": count, "raw_changed_pixels": raw_count,
                  "total_pixels": a.width * a.height, "region": mask.getbbox()}
        if raw_count:
            picture = ImageOps.grayscale(a).convert("RGB")
            picture.paste((255, 180, 0), mask=raw)
            picture.paste((255, 0, 125), mask=mask)
            picture.save(difference)
        return result


def compare(base, head, output):
    rows = []
    base_product, head_product = (side["provenance"]["product"] for side in (base, head))
    different_products = (
        base_product is not None and head_product is not None
        and base_product["commit"] != head_product["commit"]
    )
    for route in sorted(set(base["pages"]) | set(head["pages"])):
        for profile in PROFILES:
            sides = [side["records"].get((route, profile)) for side in (base, head)]
            row = {"page": route, "profile": profile, "before": None, "after": None,
                   "difference": None, "pixels": None, "issues": []}
            if different_products:
                row["issues"].append("Product documentation commits differ; rebuild both sites from the same product commit")
            for label, key, side, capture in zip(("Base", "Head"), ("before", "after"), (base, head), sides):
                row["issues"].extend(f"{label}: {problem}" for problem in side["provenance"]["issues"])
                if capture:
                    row[key] = capture["image"]
                    row["issues"].extend(f"{label}: {problem}" for problem in capture["issues"])
                    if not capture["image"]:
                        row["issues"].append(f"{label}: Screenshot unavailable")
                elif route in side["pages"]:
                    row["issues"].append(f"{label}: Capture record missing")
            if row["issues"]:
                row["status"] = "incomparable"
            elif route not in base["pages"]:
                row["status"] = "added"
            elif route not in head["pages"]:
                row["status"] = "missing-page"
            else:
                name = f"difference/{file_id(route, profile)}.png"
                path = output / name
                path.parent.mkdir(exist_ok=True)
                try:
                    row["pixels"] = pixels(output / row["before"], output / row["after"], path)
                    row["status"] = "changed" if row["pixels"]["changed_pixels"] else "unchanged"
                    if row["pixels"]["raw_changed_pixels"]:
                        row["difference"] = name
                except (OSError, ValueError) as exc:
                    row["status"] = "incomparable"
                    row["issues"].append(str(exc))
            rows.append(row)
    return rows


def render_report(report):
    def text(value):
        return escape(str(value))

    def picture(filename):
        if not filename:
            return "Unavailable"
        link = escape(filename, quote=True)
        return f'<a href="{link}"><img src="{link}" loading="lazy" alt="Full-size PNG"></a>'

    identities = []
    for name in ("base", "head"):
        side = report[name]
        lines = []
        for source in ("website", "product"):
            entry = side[source]
            identity = f'{entry["commit"]} ({"clean" if entry["clean"] else "DIRTY SNAPSHOT"})' if entry else "Unavailable"
            lines.append(f"{source}: <code>{text(identity)}</code> (requested: {text(side['expected_' + source] or 'not specified')})")
        identities.append(f"<h2>{name.title()}</h2><p>" + "<br>".join(lines + [text(issue) for issue in side["issues"]]) + "</p>")
    entries = []
    for row in report["rows"]:
        delta = row["pixels"]
        detail = "<br>".join(text(issue) for issue in row["issues"])
        if delta:
            detail = (f'{delta["changed_pixels"]:,} / {delta["total_pixels"]:,} pixels above tolerance'
                      f' ({delta["raw_changed_pixels"]:,} exact differences)')
            if delta["region"]:
                x, y, right, bottom = delta["region"]
                detail += f"<br>Region: x={x}, y={y}, {right-x}×{bottom-y} CSS pixels"
        entries.append(f'<section><h2>{text(row["page"])} · {text(row["profile"])}</h2>'
                       f'<p><strong>{text(row["status"])}</strong> {detail}</p><div class="pictures">'
                       + "".join(f'<figure><figcaption>{label}</figcaption>{picture(row[key])}</figure>'
                                 for label, key in (("Base", "before"), ("Head", "after"), ("Difference", "difference")))
                       + "</div></section>")
    counts = ", ".join(f"{count} {status}" for status, count in report["counts"].items())
    if not report["rows"]:
        counts = "Incomparable: no pages available for capture."
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Website visual report</title><style>
body{{font:16px system-ui,sans-serif;margin:2rem;color:#222}} code{{overflow-wrap:anywhere}}
section{{border-top:1px solid #ccc;margin:2rem 0}} .pictures{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1rem}}
figure{{margin:0;min-width:0}} img{{width:100%;height:auto;border:1px solid #ddd}}
@media(max-width:700px){{.pictures{{grid-template-columns:1fr}}}}
</style><h1>Website visual report — advisory only</h1><p>{text(counts)}</p>
<p>Pixel changes are observed appearance changes, not proof of a regression. Unchanged screenshots do not establish navigation correctness.
Only initial viewports are included; offscreen and interactive content is outside coverage.
Unchanged means no RGB channel delta above {CHANNEL_TOLERANCE}, not necessarily pixel identity.
Magenta marks changes above tolerance; amber marks smaller deltas, which may reflect rendering noise or a real subtle change.
<a href="report.json">Machine-readable report and image paths</a>; click any image for the full PNG.</p>
<p>Capture settings: {text(report["settings"])}</p>{''.join(identities)}{''.join(entries)}</html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "head"):
        parser.add_argument(f"--{name}", required=True, type=Path, help="built site/ directory")
        parser.add_argument(f"--{name}-commit", required=True, help="exact expected website commit")
    parser.add_argument("--product-commit", help="expected shared product documentation commit")
    parser.add_argument("--allow-dirty", action="store_true", help="local experiments only; label dirty receipt identities")
    parser.add_argument("--out", required=True, type=Path, help="new artifact directory")
    args = parser.parse_args()
    if not all(is_commit(value) for value in (args.base_commit, args.head_commit)) or (
        args.product_commit is not None and not is_commit(args.product_commit)
    ):
        parser.error("commit arguments must be full 40-character Git SHAs")
    args.out.mkdir(parents=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        settings = {"chromium": browser.version, "platform": platform.system(), "profiles": PROFILES,
                    "device_scale_factor": 1, "locale": "en-US", "timezone": "UTC", "color_scheme": "light",
                    "reduced_motion": "reduce", "network": "built site only", "full_page": False,
                    "channel_tolerance": CHANNEL_TOLERANCE}
        sides = []
        for name in ("base", "head"):
            root = getattr(args, name).resolve()
            metadata = provenance(root, getattr(args, f"{name}_commit"), args.product_commit, args.allow_dirty)
            sides.append(capture_side(browser, playwright.devices, root, args.out, name, metadata))
        browser.close()
    rows = compare(*sides, args.out)
    counts = {status: sum(row["status"] == status for row in rows) for status in (
        "unchanged", "changed", "added", "missing-page", "incomparable")}
    report = {"base": sides[0]["provenance"], "head": sides[1]["provenance"], "settings": settings,
              "counts": counts, "rows": rows}
    (args.out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out / "index.html").write_text(render_report(report), encoding="utf-8")
    print(f"Advisory visual report: {args.out / 'index.html'}; {counts}")


if __name__ == "__main__":
    main()
