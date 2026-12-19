import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from scrapers.base import (
    STATUS_BLOCKED,
    STATUS_EMPTY_CONFIRMED,
    STATUS_LAYOUT_MISMATCH,
    STATUS_OK,
    STATUS_RATE_LIMITED,
    BaseScraper,
    PortalDiagnostic,
)
from utils.logging_config import RedactingFilter, format_portal_diagnostics, setup_logging


class _DummyScraper(BaseScraper):
    def scrape(self):
        return []


class TestDiagnosticsAndLogging(unittest.TestCase):
    def test_portal_diagnostic_counters_and_formatting(self):
        diag = PortalDiagnostic(portal_name="TestPortal", status=STATUS_OK, http_status=200, raw_count=12)
        diag.record_match("internship")
        diag.record_match("entry_level")
        diag.record_skip("senior", 3)
        diag.record_skip("non_role", 2)
        diag.detail_fetches_used = 4
        diag.detail_fetches_skipped_cap = 1

        line = diag.format_line()
        self.assertIn("[ok] TestPortal", line)
        self.assertIn("http=200", line)
        self.assertIn("raw=12", line)
        self.assertIn("matched=2 (intern=1, entry=1)", line)
        self.assertIn("details=4 capped=1", line)
        self.assertIn("non_role=2, senior=3", line)
        self.assertFalse(diag.is_degraded)

    def test_finalize_diagnostic_distinguishes_empty_and_layout_mismatch(self):
        s_empty = _DummyScraper("EmptyPortal")
        s_empty.reset_diagnostic()
        s_empty.finalize_diagnostic(empty_confirmed=True, note="no openings banner")
        self.assertEqual(s_empty.last_diagnostic.status, STATUS_EMPTY_CONFIRMED)

        s_drift = _DummyScraper("DriftedPortal")
        s_drift.reset_diagnostic()
        s_drift.finalize_diagnostic(empty_confirmed=False)
        self.assertEqual(s_drift.last_diagnostic.status, STATUS_LAYOUT_MISMATCH)
        self.assertTrue(s_drift.last_diagnostic.is_degraded)

    def test_format_portal_diagnostics_flags_degraded_portals(self):
        diags = [
            PortalDiagnostic(portal_name="Healthy", status=STATUS_OK, raw_count=5),
            PortalDiagnostic(portal_name="Virtusa", status=STATUS_BLOCKED, http_status=403),
            PortalDiagnostic(portal_name="LSEG", status=STATUS_RATE_LIMITED, http_status=429),
        ]
        lines = format_portal_diagnostics(diags)
        self.assertTrue(any("DEGRADED PORTALS (2): Virtusa (blocked), LSEG (rate_limited)" in l for l in lines))

    def test_setup_logging_creates_rotating_file_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "logs", "scraper.log")
            env_patch = {
                "GMAIL_APP_PASSWORD": "super-secret-app-pass",
                "GMAIL_ADDRESS": "sender@example.com",
                "NOTIFY_EMAIL": "sub1@example.com,sub2@example.com",
                "TREND_REPORT_EMAIL": "owner@example.com",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                resolved = setup_logging(log_file=log_path, level="INFO")
                self.assertEqual(resolved, os.path.abspath(log_path))

                test_logger = logging.getLogger("tests.diagnostics")
                test_logger.info(
                    "Attempt with super-secret-app-pass from sender@example.com to sub1@example.com and owner@example.com"
                )
                for h in logging.getLogger().handlers:
                    h.flush()

                with open(log_path, "r", encoding="utf-8") as fh:
                    contents = fh.read()

                self.assertIn("[REDACTED]", contents)
                self.assertNotIn("super-secret-app-pass", contents)
                self.assertNotIn("sender@example.com", contents)
                self.assertNotIn("sub1@example.com", contents)
                self.assertNotIn("owner@example.com", contents)

                # Clean up added test handler
                root = logging.getLogger()
                for h in list(root.handlers):
                    if getattr(h, "baseFilename", None) == resolved:
                        root.removeHandler(h)
                        h.close()

    def test_redacting_filter_standalone(self):
        rf = RedactingFilter(extra_secrets=["tok-12345"])
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "token=%s", ("tok-12345",), None)
        self.assertTrue(rf.filter(record))
        self.assertEqual(record.getMessage(), "token=[REDACTED]")


if __name__ == "__main__":
    unittest.main()
