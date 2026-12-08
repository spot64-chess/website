# Spot64 website

The Spot64 landing page and documentation site, published with GitHub Pages at https://spot64-chess.github.io/website/.

- `site/` is the landing page and its assets.
- The documentation pages are built from the Markdown in [`docs/`](https://github.com/spot64-chess/spot64/tree/main/docs) of the product repository, the single source of the documentation. They are never committed here.
- `scripts/docs.toml` lists the documentation pages and their order.

The Pages workflow checks out the product repository into `product/`, builds the pages into `site/docs/`, validates every link and deploys `site/`. It runs on every push to `main`, on pull requests (build and validation only), daily, and on demand.

Build and check locally:

```sh
git clone https://github.com/spot64-chess/spot64 product
python3 -m pip install markdown==3.11.3
python3 scripts/build_docs.py --source product
python3 scripts/validate.py
```

Every local link must be relative, so the site works under any base path.

### Release links

The public site directs downloads to **Stable**, not Preview or unpromoted release candidates:

- The hero and footer download buttons (including the no-JavaScript/unsupported-device fallback) and the release notes use GitHub's `/releases/latest` page. The generated documentation's latest-release links have the same meaning.
- The landing page declares four Stable installer links: Apple silicon `.dmg`, Windows x64 `-setup.exe`, Linux x64 `.AppImage` and Linux x64 `.deb`. JavaScript selects the matching installer for the main buttons without constructing another URL.
- The documentation's general `/releases` link is the release catalog, which includes both Stable and Preview. The rolling `/releases/tag/preview` release is Preview, not a Stable download. A numeric version alone does not identify Stable: GitHub must mark the release as published and not a pre-release.

`python3 scripts/validate.py` checks these links against `scripts/fixtures/releases.json` without network access, including in PR validation. The fixture records the public release metadata needed by the site; the current snapshot includes promoted `v0.3.0`, a legacy Preview and the rolling Preview tag. On a new promoted Stable release, update the four HTML installer URLs and the fixture together using the new published metadata (never the candidate metadata).

Separately, check current public metadata and run the focused regression tests:

```sh
python3 scripts/validate.py --live-releases
python3 -m unittest discover -s scripts -p 'test_release_links.py'
```

The intended separate freshness check is a **manual run after each Stable promotion** and whenever the website's release links change. It makes anonymous, read-only GitHub API metadata requests (at most four, with an eight-second network timeout and no retries). It does not request installer bytes, sign, publish or promote anything. Exit 1 means a link or published-release requirement failed; exit 2 means metadata was unavailable and no definite defect was established. An unavailable result is not proof that an asset is missing. The daily Pages and PR release checks use only the offline fixture.

### Branding

`site/share.jpg` is the link preview. It is the product repository's `assets/social-preview.png`, which `scripts/build-brand-assets.py` renders from `assets/banner.svg`, saved as JPEG: `sips -s format jpeg -s formatOptions 88 product/assets/social-preview.png --out site/share.jpg`. Regenerate it whenever the banner changes. Its address and `og:url` in `site/index.html` are absolute on the Pages address until spot64.app is live.

The site is licensed under the [GNU General Public License v3.0](LICENSE). The piece images in `site/pieces/` and the fonts in `site/fonts/` carry their own licences; see the notices next to them.
