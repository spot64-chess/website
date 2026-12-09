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

### Deployment freshness

Every documentation build generates `site/docs/deployment.json` alongside the pages.
It records the exact website and product checkout commits, whether each checkout
was clean at build time, and the Git blob identities of the product Markdown and
media actually consumed, plus the existence checks for other local links. It
contains no environment or machine information and is never committed.

Check what is actually published, without triggering a deployment:

```sh
python3 scripts/deployment.py
python3 -m unittest discover -s scripts -p 'test_deployment.py'
```

The check compares the website commit with its current `main` head. For the
product, it verifies the receipt against the deployed documentation manifest and
product Git tree, then compares only the recorded inputs against the current
product `main` Git tree. A change to a published Markdown file, copied media or
required local link target matters; unrelated commits (including unpublished
documents) do not. Missing or truncated metadata cannot establish freshness.
The Pages CDN may serve the preceding receipt for up to ten minutes after a deploy.

The check also reads public Pages workflow history (scheduled, push and manual
runs on `main`, not PRs) and obtains the daily UTC schedule from the current
website workflow. GitHub has created scheduled runs 8–11 hours late. A run not
yet created is pending until the next daily slot; only after a full daily period
with no recorded run is the schedule considered missed. A later manual run does
not hide a missed or failed scheduled run. GitHub reports creation times, not
the intended cron slot, so a run delayed across slots is ambiguous. This is a
reporting threshold, not a change to the Pages policy.

Exit 0 means the website and documentation inputs match and the workflow checks passed; exit 1 means
confirmed drift, missed schedule or failed run; exit 2 means the result could not
be verified (including a pending run). A missing receipt on a deployment from
before this feature is unavailable evidence, not proof of freshness or staleness.
If both a known failure and unavailable evidence exist, exit 1 takes precedence.
The checker makes only anonymous, read-only requests with eight-second timeouts
and does not dispatch, publish or change any workflow.

### Browser accessibility and performance checks (local)

Run these checks in addition to `validate.py`, after building the documentation
from a clean product checkout. They are opt-in; neither the Pages workflow nor
its existing required check is changed.

```sh
python3 -m pip install playwright==1.51.0
python3 -m playwright install chromium
python3 -m unittest discover -s scripts -p 'test_site_quality.py'
python3 scripts/check_site_quality.py \
  --product-commit "$(git -C product rev-parse HEAD)" \
  --report /tmp/spot64-site-quality.json
```

The checker serves the actual built `site/` from a temporary loopback HTTP
server and launches its own headless Chromium. It checks:

- The landing page, documentation index, configuration page and user guide at
  320 × 740, 768 × 1024 and 1440 × 900; the docs are checked in light and dark modes.
- Tab order and visible outlines on the landing header, skip links, FAQ and
  documentation navigation, including activation by keyboard. Named links,
  navigation landmarks and the landing-page product illustrations are checked
  using browser role and accessible-name queries.
- At least 4.5:1 text contrast for representative computed text/background
  colours, including the docs navigation, links, dark footer and download
  buttons. This is not a pixel audit of arbitrary gradients, images or all states.
- Horizontal page overflow and key content bounds at all three widths. The
  configuration page exercises locally scrollable tables and checks that
  ordinary prose words stay intact in table cells; the user guide covers
  images and long links. With reduced motion enabled, the landing's entrance and
  practice heading are checked for visibility and absence of sustained motion.

The measurement runs three cold desktop loads per page by default (`--runs`
can increase the count). Each uses a new browser context with the HTTP cache
disabled, light mode, reduced motion, device scale 1, no network throttling,
and all external requests blocked. The report contains each raw sample and
its per-metric median: document and resource timing entry count, encoded
content bytes, DOM-content-loaded time and load time. The byte/count ceilings
in `scripts/fixtures/site_quality.json` include headroom over the observed
baseline; exceeding any ceiling fails with the page and metric. A new asset or
larger documentation page may justify a reviewed budget adjustment. Timing is
reported, not a pass/fail threshold, because local machine load varies.

Save reports separately for before/after comparisons. Use matching product and
website inputs (apart from the change being measured), browser and host, and
the same build/measurement commands. The report records the declared product
commit, checker's website checkout commit and dirty flag, built-site path,
built-tree/checker/budget digests and tool versions. The checker commit does
not identify an external build passed via `--site`. The report gives local,
uncompressed initial-load measurements, not
production CDN performance, Core Web Vitals or user-experience percentiles.
Browser caching, late/lazy loads, other browsers and real assistive technology
are outside this focused regression check; it does not certify WCAG conformance.
The negative browser fixture proves the checks catch a missing accessible
name, invisible keyboard focus, low contrast, overflow, fragmented table
words, excessive motion duration and exceeded byte/request budgets.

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

The intended separate freshness check is a **manual run after each Stable promotion** and whenever the website's release links change; the organisation's weekly advisory campaigns also run it. It makes read-only GitHub API metadata requests (at most four, with an eight-second network timeout and no retries). They are anonymous unless `GH_TOKEN` or `GITHUB_TOKEN` is set (`GH_TOKEN` first, as in the `gh` CLI), in which case that token authenticates them; hosted CI runners share the anonymous rate limit. A rejected token shows as `HTTP 401 (token rejected)`, and the token never appears in the output. It does not request installer bytes, sign, publish or promote anything. Exit 1 means a link or published-release requirement failed; exit 2 means metadata was unavailable and no definite defect was established. An unavailable result is not proof that an asset is missing. The daily Pages and PR release checks use only the offline fixture.

### Advisory pull-request screenshots

The **Website visual report** workflow runs these steps on every pull request:
it builds the exact base and head SHAs against one product checkout, compares
them with the base's copy of `scripts/visual_report.py`, uploads the full report
and screenshots as an artifact for 14 days, and links it from the job summary.
The job is advisory and never replaces `Validate site`. To reproduce it locally:

Build the site in two separate, clean website checkouts (`base` and `head`),
pinned to the PR's reviewed base and head SHAs, with a single pinned product
checkout (`product`). Use fresh checkouts so deleted generated pages cannot
survive from older builds:

```sh
uv run --no-project --python 3.12 --with markdown==3.11.3 python base/scripts/build_docs.py --source product
uv run --no-project --python 3.12 --with markdown==3.11.3 python head/scripts/build_docs.py --source product
uv run --no-project --python 3.12 --with playwright==1.59.0 playwright install chromium
uv run --no-project --python 3.12 --with playwright==1.59.0 --with pillow==12.2.0 \
  python base/scripts/visual_report.py \
  --base base/site --head head/site \
  --base-commit "$(git -C base rev-parse HEAD)" \
  --head-commit "$(git -C head rev-parse HEAD)" \
  --product-commit "$(git -C product rev-parse HEAD)" \
  --out visual-report
```

Open `visual-report/index.html` or share the entire directory as an artifact,
including `report.json` and all PNG files (click any thumbnail to open the
full-size image). The report records the exact website and product commits
from both builds' deployment receipts, including checkout cleanliness. By
default, dirty, missing, or mismatched provenance is incomparable. Both sites
must consume the same product commit even without `--product-commit`, so a
product-documentation change is not attributed to a website change. For a
local experiment, `--allow-dirty` explicitly labels dirty snapshots rather
than presenting them as evidence of the committed tree.

The report captures the landing page and every built documentation HTML page
at 1440×900 (desktop Chrome) and 390×844 (emulated Android phone). Both sides
use the same pinned Chromium, device scale 1, English (US), UTC, light
colour scheme, reduced motion, disabled screenshot animations, and bundled
resources served over loopback only. The report covers the initial viewport,
not offscreen content or interactive states. External resource requests,
failed renders and dimension mismatches are reported as incomparable. A
page present in only one successful build is classified as added or missing.

Decoded PNG pixel differences are advisory. The report gives exact and
above-tolerance pixel counts, the enclosing above-tolerance changed region,
and an overlay (magenta above tolerance, amber for smaller deltas). The
tolerance of 16 RGB channel levels gives a twofold margin over the largest
observed unchanged-render delta: 15 repeated captures of the landing page
in Chromium 147.0.7727.15 on macOS (105 pairs per profile) peaked at eight
levels on desktop and two on phone. It is not a calibrated noise detector.
An unchanged result means no pixel exceeded that tolerance, not necessarily
pixel identity. Neither
changed nor unchanged pixels establish navigation correctness; continue to
run `scripts/validate.py` independently. No screenshot comparison status
fails the command; a tool execution failure is not an unchanged result.

Focused tests (synthetic images and build receipts):

```sh
uv run --no-project --python 3.12 --with playwright==1.59.0 --with pillow==12.2.0 \
  python -m unittest discover -s head/scripts -p 'test_visual_report.py'
```

### Branding

`site/share.jpg` is the link preview. It is the product repository's `assets/social-preview.png`, which `scripts/build-brand-assets.py` renders from `assets/banner.svg`, saved as JPEG: `sips -s format jpeg -s formatOptions 88 product/assets/social-preview.png --out site/share.jpg`. Regenerate it whenever the banner changes. Its address and `og:url` in `site/index.html` are absolute on the Pages address until spot64.app is live.

The site is licensed under the [GNU General Public License v3.0](LICENSE). The piece images in `site/pieces/` and the fonts in `site/fonts/` carry their own licences; see the notices next to them.
