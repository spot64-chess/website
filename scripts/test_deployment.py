"""Deterministic deployment observations, independent of network and publication."""

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError

from deployment import ORG, SITE, WORKFLOW, blob_sha, check, exit_code, revision, write_receipt

WEBSITE = "a" * 40
PRODUCT = "b" * 40
NEW_PRODUCT = "c" * 40
PAGE = "docs/about.md"
MEDIA = "docs/image.png"
LINK = "LICENSE"
NOW = datetime(2026, 12, 9, 9, tzinfo=timezone.utc)


def history(event, created="2026-12-09T04:20:00Z", status="completed", conclusion="success"):
    return {"workflow_runs": [{"event": event, "head_branch": "main", "created_at": created,
                               "status": status, "conclusion": conclusion}]}


def tree(page="d" * 40, media="e" * 40, link="f" * 40, **extra):
    items = [(PAGE, page), (MEDIA, media), (LINK, link), *extra.items()]
    return {"truncated": False, "tree": [
        {"path": path, "sha": digest, "type": "blob", "mode": "100644"}
        for path, digest in items if digest is not None]}

class DeploymentTest(unittest.TestCase):
    def setUp(self):
        self.receipt = {"website": {"commit": WEBSITE, "clean": True},
                        "product": {"commit": PRODUCT, "clean": True, "inputs": {
                            "pages": {PAGE: "d" * 40}, "media": {MEDIA: "e" * 40},
                            "links": {LINK: "exists"}}}}
        self.data = {
            SITE: self.receipt,
            f"{ORG}/website/commits/main": {"sha": WEBSITE},
            f"{ORG}/spot64/commits/main": {"sha": PRODUCT},
            f"{ORG}/spot64/git/trees/{PRODUCT}?recursive=1": tree(),
            f"{ORG}/spot64/git/trees/{NEW_PRODUCT}?recursive=1": tree(),
            f"https://raw.githubusercontent.com/spot64-chess/website/{WEBSITE}/scripts/docs.toml":
                f'[[section]]\npages = [{{ source = "{PAGE}" }}]\n',
            f"https://raw.githubusercontent.com/spot64-chess/website/{WEBSITE}/.github/workflows/pages.yml":
                "on:\n  schedule:\n    - cron: '17 4 * * *'\n",
            f"{WORKFLOW}?branch=main&event=schedule&per_page=1": history("schedule"),
            f"{WORKFLOW}?branch=main&event=push&per_page=1": history("push", "2026-12-08T11:00:00Z"),
            f"{WORKFLOW}?branch=main&event=workflow_dispatch&per_page=1": {"workflow_runs": []},
        }

    def lookup(self, url, **kwargs):
        if url not in self.data:
            raise HTTPError(url, 404, "Not found", {}, None)
        return self.data[url]

    def findings(self, now=NOW):
        return check(self.lookup, now)

    def test_fresh(self):
        findings = self.findings()
        self.assertEqual(exit_code(findings), 0)
        self.assertIn(("MATCH", f"product: deployed {PRODUCT}; expected {PRODUCT}; documentation inputs unchanged"), findings)

    def test_unrelated_product_commit_is_current(self):
        self.data[f"{ORG}/spot64/commits/main"] = {"sha": NEW_PRODUCT}
        self.data[f"{ORG}/spot64/git/trees/{NEW_PRODUCT}?recursive=1"] = tree(
            link="1" * 40, **{"docs/unpublished.md": "2" * 40})
        findings = self.findings()
        self.assertEqual(exit_code(findings), 0)
        self.assertIn(("MATCH", f"product: deployed {PRODUCT}; expected {NEW_PRODUCT}; documentation inputs unchanged"), findings)

    def test_stale_product_inputs(self):
        self.data[f"{ORG}/spot64/commits/main"] = {"sha": NEW_PRODUCT}
        for changed, path in ((tree(page="1" * 40), PAGE), (tree(media="2" * 40), MEDIA),
                              (tree(link=None), LINK), (tree(page=None), PAGE)):
            with self.subTest(path=path):
                self.data[f"{ORG}/spot64/git/trees/{NEW_PRODUCT}?recursive=1"] = changed
                findings = self.findings()
                self.assertEqual(exit_code(findings), 1)
                self.assertTrue(any(state == "STALE" and message.endswith(path) for state, message in findings))

    def test_truncated_or_missing_tree_cannot_prove_freshness(self):
        self.data[f"{ORG}/spot64/commits/main"] = {"sha": NEW_PRODUCT}
        self.data[f"{ORG}/spot64/git/trees/{NEW_PRODUCT}?recursive=1"]["truncated"] = True
        self.assertEqual(exit_code(self.findings()), 2)
        del self.data[f"{ORG}/spot64/git/trees/{NEW_PRODUCT}?recursive=1"]
        self.assertEqual(exit_code(self.findings()), 2)

    def test_receipt_without_complete_manifest_or_matching_blob_is_unavailable(self):
        self.receipt["product"]["inputs"]["pages"][PAGE] = "1" * 40
        self.assertEqual(exit_code(self.findings()), 2)
        self.receipt["product"]["inputs"]["pages"].clear()
        self.assertEqual(exit_code(self.findings()), 2)
        del self.receipt["product"]["inputs"]
        self.assertEqual(exit_code(self.findings()), 2)

    def test_failed_scheduled_run_despite_later_manual_success(self):
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = history("schedule", conclusion="failure")
        self.data[f"{WORKFLOW}?branch=main&event=workflow_dispatch&per_page=1"] = history(
            "workflow_dispatch", "2026-12-09T06:00:00Z")
        self.assertIn("FAILED", {state for state, _ in self.findings()})
        self.assertEqual(exit_code(self.findings()), 1)

    def test_failed_latest_push(self):
        self.data[f"{WORKFLOW}?branch=main&event=push&per_page=1"] = history(
            "push", "2026-12-09T06:00:00Z", conclusion="cancelled")
        self.assertEqual(exit_code(self.findings()), 1)

    def test_missed_schedule_only_after_full_period(self):
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = history(
            "schedule", "2026-12-08T15:29:26Z")
        before = self.findings(datetime(2026, 12, 9, 4, 16, tzinfo=timezone.utc))
        self.assertEqual(exit_code(before), 0)
        pending = self.findings(datetime(2026, 12, 9, 4, 17, tzinfo=timezone.utc))
        self.assertEqual(exit_code(pending), 2)
        self.assertIn("PENDING", {state for state, _ in pending})
        almost = self.findings(datetime(2026, 12, 10, 4, 16, tzinfo=timezone.utc))
        self.assertEqual(exit_code(almost), 2)
        missed = self.findings(datetime(2026, 12, 10, 4, 17, tzinfo=timezone.utc))
        self.assertIn("MISSED", {state for state, _ in missed})
        self.assertEqual(exit_code(missed), 1)

    def test_real_delayed_run_history_replay(self):
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = history(
            "schedule", "2026-12-07T15:19:00Z")
        noon = self.findings(datetime(2026, 12, 8, 12, tzinfo=timezone.utc))
        self.assertEqual(exit_code(noon), 2)
        self.assertNotIn("MISSED", {state for state, _ in noon})
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = history(
            "schedule", "2026-12-08T15:29:26Z")
        self.assertEqual(exit_code(self.findings(datetime(2026, 12, 8, 16, tzinfo=timezone.utc))), 0)

    def test_missing_pre_feature_receipt(self):
        del self.data[SITE]
        findings = self.findings()
        self.assertIn(("UNAVAILABLE", "receipt: HTTP 404 (receipt not yet published or missing)"), findings)
        self.assertEqual(exit_code(findings), 2)

    def test_dirty_or_partial_receipt(self):
        self.receipt["website"]["clean"] = False
        del self.receipt["product"]
        self.assertEqual(exit_code(self.findings()), 2)

    def test_unavailable_history_not_missed(self):
        del self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"]
        findings = self.findings()
        self.assertNotIn("MISSED", {state for state, _ in findings})
        self.assertEqual(exit_code(findings), 2)

    def test_pending_is_not_current(self):
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = history(
            "schedule", status="in_progress", conclusion=None)
        self.assertEqual(exit_code(self.findings()), 2)

    def test_known_failure_takes_precedence(self):
        del self.data[SITE]
        self.data[f"{WORKFLOW}?branch=main&event=schedule&per_page=1"] = {"workflow_runs": []}
        self.assertEqual(exit_code(self.findings()), 1)

    def test_unsupported_schedule_is_not_current(self):
        self.data[f"https://raw.githubusercontent.com/spot64-chess/website/{WEBSITE}/.github/workflows/pages.yml"] = (
            "on:\n  schedule:\n    - cron: '*/15 * * * *'\n")
        self.assertEqual(exit_code(self.findings()), 2)


class ReceiptTest(unittest.TestCase):
    def test_git_checkout_receipt_and_dirty_detection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()
            git("init", "-q")
            (root / "doc.md").write_text("committed\n")
            git("add", "doc.md")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                "commit", "-qm", "fixture")
            sha = git("rev-parse", "HEAD")
            self.assertEqual(blob_sha((root / "doc.md").read_bytes()), git("rev-parse", "HEAD:doc.md"))
            clean = revision(root)
            self.assertEqual(clean, {"commit": sha, "clean": True})
            (root / "doc.md").write_text("modified\n")
            dirty = revision(root)
            self.assertEqual(dirty, {"commit": sha, "clean": False})
            path = write_receipt(root, clean, dirty)
            self.assertEqual(json.loads(path.read_text()), {"website": clean, "product": dirty})
            nested = root / "nested"
            nested.mkdir()
            self.assertEqual(revision(nested), {"commit": None, "clean": False})
