"""Check static pages offline by default; opt in to live release metadata.

Every local link must be relative, so the site works under any base path: the
project Pages path /website/ today and the root of a custom domain later.
"""

import argparse
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from release_links import ReleaseCheck, fixture_lookup, live_lookup

ROOT = Path(__file__).resolve().parents[1] / "site"


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.installers: list[tuple[str, str]] = []
        self.downloads: list[str] = []
        self.release_notes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(str(values["id"]))
        for key in ("src", "href"):
            if values.get(key):
                self.links.append(str(values[key]))
        if tag == "a":
            href = values.get("href") or ""
            if "data-installer" in values:
                self.installers.append((values["data-installer"] or "", href))
            if "data-download" in values:
                self.downloads.append(href)
            if "data-release-notes" in values:
                self.release_notes.append(href)


def parse(path: Path) -> Page:
    page = Page()
    page.feed(path.read_text(encoding="utf-8"))
    return page


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live-releases",
        action="store_true",
        help="Use public GitHub release metadata instead of the offline fixture.",
    )
    args = parser.parse_args()
    # Published pages: the landing page and the documentation site.
    sources = [ROOT / "index.html", *sorted((ROOT / "docs").rglob("*.html"))]
    pages = {path.resolve(): parse(path) for path in sources}
    count = 0
    releases = ReleaseCheck(live_lookup() if args.live_releases else fixture_lookup())
    landing = pages[ROOT / "index.html"]
    releases.check_landing(landing.installers, landing.downloads, landing.release_notes)
    for path, page in pages.items():
        name = path.relative_to(ROOT).as_posix()
        for link in page.links:
            count += 1
            url = urlsplit(link)
            if url.scheme or url.netloc:
                assert url.scheme == "https", f"{name}: non-HTTPS resource: {link}"
                releases.check_link(name, link)
                continue
            assert not url.path.startswith("/"), f"{name}: not sub-path safe: {link}"
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            assert target.is_relative_to(ROOT), f"{name}: resource escapes site: {link}"
            assert target.exists(), f"{name}: missing resource: {link}"
            if url.fragment:
                linked = pages.get(target / "index.html" if target.is_dir() else target)
                assert linked is not None, f"{name}: anchor on a non-page: {link}"
                assert url.fragment in linked.ids, f"{name}: missing anchor: {link}"
    print(f"PASS: {count} links in {len(pages)} pages; every local link is relative.")
    print(
        "Release metadata: live GitHub API."
        if args.live_releases
        else "Release metadata: offline fixture."
    )
    return releases.finish()


if __name__ == "__main__":
    raise SystemExit(main())
