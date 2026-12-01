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

`site/share.jpg` is the link preview. It is the product repository's `assets/social-preview.png`, which `scripts/build-brand-assets.py` renders from `assets/banner.svg`, saved as JPEG: `sips -s format jpeg -s formatOptions 88 product/assets/social-preview.png --out site/share.jpg`. Regenerate it whenever the banner changes. Its address and `og:url` in `site/index.html` are absolute on the Pages address until spot64.app is live.

The site is licensed under the [GNU General Public License v3.0](LICENSE). The piece images in `site/pieces/` and the fonts in `site/fonts/` carry their own licences; see the notices next to them.
