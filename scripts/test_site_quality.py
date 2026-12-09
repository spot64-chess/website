"""Prove the browser checks reject representative regressions, without the product checkout."""

from pathlib import Path
import unittest

from playwright.sync_api import sync_playwright

from check_site_quality import Checks, budget_failures, measure, open_page, serve

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE = "/site_quality_regression.html"


class SiteQualityTests(unittest.TestCase):
    def test_browser_observes_accessible_and_regressed_elements(self) -> None:
        with serve(FIXTURES) as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                with open_page(browser, origin, (320, 740)) as page:
                    page.goto(origin + FIXTURE)
                    checks = Checks()
                    checks.named(page, "link", "Good link")
                    checks.contrast(page, "#good")
                    checks.still(page, "#good")
                    checks.table_words(page, ".good-table td")
                    page.keyboard.press("Tab")
                    checks.focus(page, 'a[href="#good"]')
                    self.assertEqual(checks.failures, [])

                    table_checks = Checks()
                    table_checks.table_words(page, ".bad-table td")
                    self.assertEqual(len(table_checks.failures), 1)
                    self.assertIn("mid-word", table_checks.failures[0])

                    motion_checks = Checks()
                    motion_checks.still(page, ".slow-transition")
                    self.assertEqual(len(motion_checks.failures), 1)
                    self.assertIn("1000", motion_checks.failures[0])

                    page.keyboard.press("Tab")
                    checks.focus(page, ".bad-focus")
                    checks.named(page, "button", "Save")
                    checks.contrast(page, ".bad-text")
                    checks.layout(page, ".bad-width")
                    checks.still(page, ".bad-motion")
                    self.assertEqual(len(checks.failures), 6, checks.failures)
                    for expected in (
                        "not visibly outlined",
                        "button 'Save'",
                        "contrast .bad-text",
                        "horizontal page overflow",
                        "outside viewport",
                        "reduced motion",
                    ):
                        self.assertTrue(
                            any(expected in failure for failure in checks.failures),
                            checks.failures,
                        )

                samples = [measure(browser, origin, FIXTURE) for _ in range(3)]
                raw_bytes = (FIXTURES / FIXTURE.lstrip("/")).stat().st_size
                self.assertTrue(
                    all(
                        sample["content_bytes"] == raw_bytes and sample["requests"] == 1
                        for sample in samples
                    )
                )
                self.assertEqual(
                    budget_failures(
                        FIXTURE, samples, {"content_bytes": raw_bytes, "requests": 1}
                    ),
                    [],
                )
                self.assertEqual(
                    len(
                        budget_failures(
                            FIXTURE, samples, {"content_bytes": raw_bytes - 1}
                        )
                    ),
                    1,
                )
                self.assertEqual(
                    len(budget_failures(FIXTURE, samples, {"requests": 0})), 1
                )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
