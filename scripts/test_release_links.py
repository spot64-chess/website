"""Offline regressions against the landing page and release metadata contract."""

from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from release_links import (
    API,
    FIXTURE,
    LATEST,
    RELEASES,
    MetadataError,
    ReleaseCheck,
    fixture_lookup,
    installer_url,
    live_lookup,
)
from validate import ROOT, Page, parse


class ReleaseLinksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixture_lookup()
        self.stable = self.fixture(None)
        self.page = parse(ROOT / "index.html")

    def run_check(self, page=None, lookup=None):
        page = page or self.page
        check = ReleaseCheck(lookup or self.fixture)
        check.check_landing(page.installers, page.downloads, page.release_notes)
        for link in page.links:
            check.check_link("index.html", link)
        with redirect_stdout(io.StringIO()):
            status = check.finish()
        return status, {finding.status for finding in check.findings}

    def test_landing_and_release_catalog(self):
        self.page.links.extend([RELEASES, LATEST])
        self.assertEqual(self.run_check(), (0, set()))

    def test_missing_platform_and_bad_fallback(self):
        self.page.installers.pop()
        self.page.downloads[0] = RELEASES
        self.assertEqual(self.run_check(), (1, {"INVALID_LINK"}))

    def test_swapped_platform_links_are_not_valid_even_if_both_exist(self):
        mac, windows = self.page.installers[:2]
        self.page.installers[:2] = [(mac[0], windows[1]), (windows[0], mac[1])]
        self.assertEqual(self.run_check(), (1, {"INVALID_LINK"}))

    def test_missing_and_not_uploaded_assets(self):
        for assets in (
            self.stable.assets[:-1],
            (*self.stable.assets[:-1], replace(self.stable.assets[-1], state="new")),
        ):
            with self.subTest(assets=assets):
                release = replace(self.stable, assets=assets)
                self.assertEqual(
                    self.run_check(lookup=lambda tag: release), (1, {"MISSING"})
                )

    def test_asset_url_must_match_metadata(self):
        asset = replace(self.stable.assets[0], url=self.stable.assets[0].url + ".sig")
        release = replace(self.stable, assets=(asset, *self.stable.assets[1:]))
        self.assertEqual(self.run_check(lookup=lambda tag: release), (1, {"MISSING"}))

    def test_numeric_pre_release_is_never_stable(self):
        candidate_tag = "v999.999.999"
        candidate = replace(
            self.stable,
            tag=candidate_tag,
            url=f"{RELEASES}/tag/{candidate_tag}",
            prerelease=True,
        )
        self.page.links.append(candidate.url)
        self.assertEqual(
            self.run_check(
                lookup=lambda tag: candidate if tag == candidate_tag else self.stable
            ),
            (1, {"WRONG_CHANNEL"}),
        )
        self.assertEqual(
            self.run_check(
                lookup=lambda tag: (
                    candidate if tag is None or tag == candidate_tag else self.stable
                )
            ),
            (1, {"WRONG_CHANNEL"}),
        )

    def test_old_published_installer_becomes_stale_after_promotion(self):
        new_tag = "v999.0.0"
        assets = tuple(
            replace(
                asset,
                name=asset.name.replace(self.stable.tag[1:], new_tag[1:]),
                url=asset.url.replace(self.stable.tag[1:], new_tag[1:]),
            )
            for asset in self.stable.assets
        )
        promoted = replace(
            self.stable, tag=new_tag, url=f"{RELEASES}/tag/{new_tag}", assets=assets
        )
        self.assertEqual(
            self.run_check(lookup=lambda tag: promoted if tag is None else self.stable),
            (1, {"STALE"}),
        )

    def test_preview_asset_does_not_become_stable_download(self):
        preview = self.fixture("v0.3.0-preview.20261208.1")
        self.page.installers[0] = ("mac", installer_url(preview.tag, "mac"))
        self.page.links.append(self.page.installers[0][1])
        self.assertEqual(self.run_check(), (1, {"STALE", "WRONG_CHANNEL"}))

    def test_rolling_preview_is_wrong_channel_offline_and_live(self):
        fixture_data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        releases = {record["tag_name"]: record for record in fixture_data["releases"]}

        def response(request, timeout):
            tag = request.full_url.rsplit("/", 1)[-1]
            if tag == "latest":
                tag = fixture_data["latest"]
            return io.BytesIO(json.dumps(releases[tag]).encode("utf-8"))

        for link in (
            f"{RELEASES}/tag/preview",
            f"{RELEASES}/download/preview/latest.json",
        ):
            with self.subTest(link=link):
                page = parse(ROOT / "index.html")
                page.links.append(link)
                self.assertEqual(self.run_check(page=page), (1, {"WRONG_CHANNEL"}))
                with patch("release_links.urlopen", side_effect=response):
                    self.assertEqual(
                        self.run_check(page=page, lookup=live_lookup()),
                        (1, {"WRONG_CHANNEL"}),
                    )

    def test_draft_and_unpublished_tag(self):
        self.assertEqual(
            self.run_check(lookup=lambda tag: replace(self.stable, draft=True)),
            (1, {"MISSING"}),
        )
        self.page.links.append(f"{RELEASES}/tag/v999.999.998")
        self.assertEqual(self.run_check(), (1, {"MISSING"}))

    def test_unavailable_metadata_is_not_missing(self):
        def unavailable(tag):
            raise MetadataError("UNAVAILABLE", "timed out")

        self.assertEqual(self.run_check(lookup=unavailable), (2, {"UNAVAILABLE"}))

    def test_live_lookup_classifies_http_and_transport_failures(self):
        for error, expected in (
            (HTTPError(API, 404, "Not Found", {}, None), "MISSING"),
            (HTTPError(API, 403, "Forbidden", {}, None), "UNAVAILABLE"),
            (HTTPError(API, 429, "Too Many Requests", {}, None), "UNAVAILABLE"),
            (HTTPError(API, 503, "Unavailable", {}, None), "UNAVAILABLE"),
            (URLError("timed out"), "UNAVAILABLE"),
        ):
            with (
                self.subTest(error=error),
                patch("release_links.urlopen", side_effect=error),
            ):
                with self.assertRaises(MetadataError) as raised:
                    live_lookup()(None)
                self.assertEqual(raised.exception.status, expected)

    def test_malformed_metadata_is_unavailable(self):
        for raw in (b"not JSON", b'{"tag_name":"v0.3.0"}'):
            with (
                self.subTest(raw=raw),
                patch("release_links.urlopen", return_value=io.BytesIO(raw)),
            ):
                with self.assertRaises(MetadataError) as raised:
                    live_lookup()(None)
                self.assertEqual(raised.exception.status, "UNAVAILABLE")

    def test_live_lookup_authenticates_only_with_a_token(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        latest = next(r for r in data["releases"] if r["tag_name"] == data["latest"])
        cases = (
            ({}, None),
            ({"GITHUB_TOKEN": "actions-value"}, "Bearer actions-value"),
            ({"GH_TOKEN": "gh-value\r\n"}, "Bearer gh-value"),
            (
                {"GITHUB_TOKEN": "actions-value", "GH_TOKEN": "gh-value"},
                "Bearer gh-value",
            ),
        )
        for env, expected in cases:
            with (
                self.subTest(env=sorted(env)),
                patch.dict("os.environ", env, clear=True),
                patch(
                    "release_links.urlopen",
                    return_value=io.BytesIO(json.dumps(latest).encode()),
                ) as opened,
            ):
                live_lookup()(None)
                request = opened.call_args.args[0]
                self.assertEqual(request.get_header("Authorization"), expected)

    def test_token_never_appears_in_failures(self):
        cases = (
            ("bad value", None, "invalid characters"),
            (
                "secret-value",
                HTTPError(API, 401, "Unauthorized", {}, None),
                "token rejected",
            ),
        )
        for token, error, expected in cases:
            with (
                self.subTest(expected=expected),
                patch.dict("os.environ", {"GH_TOKEN": token}, clear=True),
                patch("release_links.urlopen", side_effect=error) as opened,
            ):
                with self.assertRaises(MetadataError) as raised:
                    live_lookup()(None)
                self.assertIn(expected, str(raised.exception))
                self.assertNotIn(token, str(raised.exception))
                if error is None:
                    opened.assert_not_called()

    def test_html_without_href_is_not_silently_ignored(self):
        page = Page()
        page.feed('<a data-installer="mac">Missing href</a>')
        self.page.installers[0] = page.installers[0]
        self.assertEqual(self.run_check(), (1, {"INVALID_LINK"}))


if __name__ == "__main__":
    unittest.main()
