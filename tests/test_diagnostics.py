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
    STATUS_SKIPPED,
    BaseScraper,
    PortalDiagnostic,
)
from utils.logging_config import (
    RedactingFilter,
    attach_run_log_handler,
    cleanup_log_handlers,
    detach_run_log_handler,
    format_portal_diagnostics,
    redact_text,
    setup_logging,
)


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
        self.assertNotIn("detail_429=", line)
        self.assertFalse(diag.is_degraded)

        diag.record_detail_429(2)
        self.assertIn("detail_429=2", diag.format_line())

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
            PortalDiagnostic(portal_name="VirtusaSkipped", status=STATUS_SKIPPED, message="aggregator fallback"),
            PortalDiagnostic(portal_name="Virtusa", status=STATUS_BLOCKED, http_status=403),
            PortalDiagnostic(portal_name="LSEG", status=STATUS_RATE_LIMITED, http_status=429),
        ]
        self.assertFalse(diags[1].is_degraded)
        lines = format_portal_diagnostics(diags)
        self.assertTrue(any("[skipped] VirtusaSkipped" in l for l in lines))
        self.assertTrue(any("DEGRADED PORTALS (2): Virtusa (blocked), LSEG (rate_limited)" in l for l in lines))
        self.assertFalse(any("VirtusaSkipped (skipped)" in l for l in lines))

    def test_setup_logging_creates_rotating_file_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "logs", "scraper.log")
            env_patch = {
                "GMAIL_APP_PASSWORD": "super-secret-app-pass",
                "GMAIL_ADDRESS": "sender@example.com",
                "NOTIFY_EMAIL": "sub1@example.com,sub2@example.com",
                "TREND_REPORT_EMAIL": "owner@example.com",
            }
            resolved = None
            try:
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
            finally:
                cleanup_log_handlers(resolved)

    def test_setup_logging_replaces_stale_file_handler_and_honors_env_override(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_a = os.path.join(tmpdir, "a.log")
            log_b = os.path.join(tmpdir, "b.log")
            try:
                with patch.dict(os.environ, {"SCRAPER_LOG_FILE": log_a}, clear=False):
                    resolved_a = setup_logging()
                    self.assertEqual(resolved_a, os.path.abspath(log_a))

                with patch.dict(os.environ, {"SCRAPER_LOG_FILE": log_b}, clear=False):
                    resolved_b = setup_logging()
                    self.assertEqual(resolved_b, os.path.abspath(log_b))

                logging.getLogger("tests.isolation").warning("Isolated diagnostic line")
                for h in logging.getLogger().handlers:
                    h.flush()

                with open(log_b, "r", encoding="utf-8") as fh:
                    self.assertIn("Isolated diagnostic line", fh.read())
                with open(log_a, "r", encoding="utf-8") as fh:
                    self.assertNotIn("Isolated diagnostic line", fh.read())
            finally:
                cleanup_log_handlers()

    def test_redacting_filter_standalone(self):
        rf = RedactingFilter(extra_secrets=["tok-12345"])
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "token=%s", ("tok-12345",), None)
        self.assertTrue(rf.filter(record))
        self.assertEqual(record.getMessage(), "token=[REDACTED]")

    def test_discord_webhook_redaction_and_single_run_buffer_isolation(self):
        webhook = "https://discord.com/api/webhooks/777/ultra-secret-webhook"
        env_patch = {
            "DISCORD_WEBHOOK_URL": webhook,
            "GMAIL_APP_PASSWORD": "my-app-password",
            "TREND_REPORT_EMAIL": "personal-alert@example.com",
            "NOTIFY_EMAIL": "sub-a@example.com, sub-b@example.com",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "logs", "scraper.log")
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write("2026-12-22 00:00:00 [INFO] main: PRIOR_RUN_HISTORICAL_ENTRY\n")

            resolved = None
            try:
                with patch.dict(os.environ, env_patch, clear=False):
                    self.assertEqual(
                        redact_text(f"Webhook error at {webhook} for sub-b@example.com"),
                        "Webhook error at [REDACTED] for [REDACTED]",
                    )

                    resolved = setup_logging(log_file=log_path, level="INFO")
                    handler_run1 = attach_run_log_handler(level=logging.INFO)
                    logging.getLogger("tests.run1").info(
                        f"Run1 started with {webhook} and my-app-password for personal-alert@example.com"
                    )
                    run1_log = detach_run_log_handler(handler_run1)

                    self.assertIn("Run1 started with [REDACTED]", run1_log)
                    self.assertNotIn("PRIOR_RUN_HISTORICAL_ENTRY", run1_log)
                    self.assertNotIn(webhook, run1_log)
                    self.assertNotIn("my-app-password", run1_log)
                    self.assertNotIn("personal-alert@example.com", run1_log)

                    # Second run must not contain Run1 lines or accumulate handlers
                    handler_run2 = attach_run_log_handler(level=logging.INFO)
                    logging.getLogger("tests.run2").warning("Run2 isolated warning for sub-a@example.com")
                    run2_log = detach_run_log_handler(handler_run2)

                    self.assertIn("Run2 isolated warning for [REDACTED]", run2_log)
                    self.assertNotIn("Run1 started", run2_log)
                    self.assertNotIn("PRIOR_RUN_HISTORICAL_ENTRY", run2_log)
                    self.assertNotIn("sub-a@example.com", run2_log)
            finally:
                cleanup_log_handlers(resolved)


if __name__ == "__main__":
    unittest.main()
