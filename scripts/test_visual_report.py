"""Small image and receipt fixtures for the advisory visual report."""

import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from visual_report import PROFILES, capture_side, compare, inventory, pixels, provenance, render_report

SHA = "a" * 40
PRODUCT = "b" * 40


class VisualReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs/deployment.json").write_text(json.dumps({
            "website": {"commit": SHA, "clean": True},
            "product": {"commit": PRODUCT, "clean": True},
        }))
        self.identity = provenance(self.root, SHA, PRODUCT, False)

    def side(self, name, routes):
        records = {}
        for route, kind in routes.items():
            for profile in PROFILES:
                filename = f"{name}-{route}-{profile}.png"
                image = Image.new("RGB", (8, 6) if kind != "resized" else (7, 6), "white")
                if kind == "marked":
                    image.paste((20, 40, 60), (2, 3, 5, 4))
                elif kind == "subtle":
                    image.putpixel((2, 3), (247, 255, 255))
                image.save(self.root / filename)
                records[(route, profile)] = {"image": filename, "issues": ["HTTP 404"] if kind == "broken" else []}
        return {"pages": list(routes), "provenance": self.identity, "records": records}

    def test_changed_unchanged_added_missing_and_incomparable(self):
        base = self.side("base", {"changed": "blank", "same": "blank", "removed": "blank", "subtle": "blank",
                                  "wrong-dimensions": "blank", "failed": "blank"})
        head = self.side("head", {"changed": "marked", "same": "blank", "new": "blank", "subtle": "subtle",
                                  "wrong-dimensions": "resized", "failed": "broken"})
        rows = compare(base, head, self.root)
        expected = {"changed": "changed", "same": "unchanged", "removed": "missing-page", "subtle": "unchanged",
                    "new": "added", "wrong-dimensions": "incomparable", "failed": "incomparable"}
        for profile in PROFILES:
            self.assertEqual({row["page"]: row["status"] for row in rows if row["profile"] == profile}, expected)
        changed = next(row for row in rows if row["page"] == "changed")
        self.assertEqual(changed["pixels"], {"changed_pixels": 3, "raw_changed_pixels": 3,
                                             "total_pixels": 48, "region": (2, 3, 5, 4)})
        with Image.open(self.root / changed["difference"]) as overlay:
            self.assertEqual(overlay.getpixel((2, 3)), (255, 0, 125))
            self.assertEqual(overlay.getpixel((0, 0)), (255, 255, 255))
        subtle = next(row for row in rows if row["page"] == "subtle")
        self.assertEqual(subtle["pixels"]["raw_changed_pixels"], 1)
        self.assertIsNone(subtle["pixels"]["region"])
        with Image.open(self.root / subtle["difference"]) as overlay:
            self.assertEqual(overlay.getpixel((2, 3)), (255, 180, 0))
        report = render_report({"base": self.identity, "head": self.identity, "rows": rows,
                                "counts": {"changed": 2}, "settings": {}})
        self.assertIn(SHA, report)
        self.assertIn(PRODUCT, report)
        self.assertIn(f'href="{changed["difference"]}"', report)
        self.assertIn("advisory only", report)
        self.assertIn("HTTP 404", report)

    def test_noise_margin_retains_raw_deltas_without_hiding_larger_changes(self):
        before, after, difference = (self.root / name for name in ("before.png", "after.png", "delta.png"))
        image = Image.new("RGB", (5, 1), "white")
        image.save(before)
        # Observed desktop peak (8), doubled margin (16), and just above it (17).
        for x, red in enumerate((247, 239, 238)):
            image.putpixel((x, 0), (red, 255, 255))
        image.save(after)
        self.assertEqual(pixels(before, after, difference), {
            "changed_pixels": 1, "raw_changed_pixels": 3, "total_pixels": 5, "region": (2, 0, 3, 1),
        })
        with Image.open(difference) as overlay:
            self.assertEqual(overlay.getpixel((0, 0)), (255, 180, 0))
            self.assertEqual(overlay.getpixel((1, 0)), (255, 180, 0))
            self.assertEqual(overlay.getpixel((2, 0)), (255, 0, 125))

    def test_different_product_receipts_are_incomparable_without_expected_product(self):
        base, head = self.side("base", {"page": "blank"}), self.side("head", {"page": "marked"})
        receipt = self.root / "docs/deployment.json"
        base["provenance"] = provenance(self.root, SHA, None, False)
        data = json.loads(receipt.read_text())
        data["product"]["commit"] = "c" * 40
        receipt.write_text(json.dumps(data))
        head["provenance"] = provenance(self.root, SHA, None, False)
        self.assertFalse(base["provenance"]["issues"])
        self.assertFalse(head["provenance"]["issues"])
        rows = compare(base, head, self.root)
        self.assertTrue(all(row["status"] == "incomparable" for row in rows))
        self.assertTrue(all("Product documentation commits differ" in row["issues"][0] for row in rows))
        self.assertTrue(all(row["before"] and row["after"] for row in rows))

    def test_incomplete_provenance_does_not_claim_page_added(self):
        base, head = self.side("base", {}), self.side("head", {"page": "blank"})
        base["provenance"] = provenance(self.root, PRODUCT, PRODUCT, False)
        rows = compare(base, head, self.root)
        self.assertTrue(all(row["status"] == "incomparable" for row in rows))
        self.assertIn("does not match", rows[0]["issues"][0])
        (self.root / "docs/deployment.json").unlink()
        base["provenance"] = provenance(self.root, SHA, PRODUCT, False)
        self.assertTrue(all(row["status"] == "incomparable" for row in compare(base, head, self.root)))

    def test_dirty_receipt_requires_explicit_local_opt_in(self):
        receipt = self.root / "docs/deployment.json"
        data = json.loads(receipt.read_text())
        data["website"]["clean"] = False
        receipt.write_text(json.dumps(data))
        self.assertIn("website was dirty", provenance(self.root, SHA, PRODUCT, False)["issues"][0])
        local = provenance(self.root, SHA, PRODUCT, True)
        self.assertFalse(local["issues"])
        self.assertFalse(local["website"]["clean"])

    def test_inventory_tracks_built_pages_only(self):
        for name in ("index.html", "docs/index.html", "docs/new.html", "docs/style.css", "elsewhere.html"):
            (self.root / name).touch()
        self.assertEqual(inventory(self.root), ["docs/index.html", "docs/new.html", "index.html"])

    def test_failed_capture_not_mistaken_for_removed_page(self):
        base, head = self.side("base", {"page": "blank"}), self.side("head", {"page": "blank"})
        head["records"].clear()
        rows = compare(base, head, self.root)
        self.assertTrue(all(row["status"] == "incomparable" for row in rows))
        self.assertIn("Capture record missing", rows[0]["issues"][0])

    def test_no_pages_is_explicitly_unavailable(self):
        side = capture_side(None, None, self.root, self.root, "head", self.identity)
        self.assertIn("No built landing or documentation pages found", side["provenance"]["issues"])
        report = render_report({"base": self.identity, "head": self.identity, "rows": [], "counts": {}, "settings": {}})
        self.assertIn("Incomparable: no pages available for capture", report)


if __name__ == "__main__":
    unittest.main()
