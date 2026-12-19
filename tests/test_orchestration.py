from datetime import datetime, timezone
import os
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from models.job import ALERT_TYPE_ENTRY_LEVEL, Job
from main import run_scraper
import scrapers
from services.job_history import load_job_history


class TestOrchestration(unittest.TestCase):
    """Integration tests verifying orchestration, history recording, monthly gating, and recipient isolation."""

    def _start_scraper_patches(self, mas_jobs=None):
        scraper_classes = [
            scrapers.TopJobsScraper,
            scrapers.RoosterScraper,
            scrapers.WSO2Scraper,
            scrapers.CodeGenScraper,
            scrapers.NinetyNineXScraper,
            scrapers.SmartRecruitersScraper,
            scrapers.WorkdayScraper,
            scrapers.ITProScraper,
            scrapers.LinkedInScraper,
            scrapers.XpressJobsScraper,
            scrapers.HayleysScraper,
            scrapers.KeellsScraper,
            scrapers.SoftSoraScraper,
            scrapers.MitespScraper,
            scrapers.SingerScraper,
            scrapers.CargillsScraper,
            scrapers.OctaveScraper,
            scrapers.CodimiteScraper,
            scrapers.DialogScraper,
            scrapers.AscenticScraper,
            scrapers.HnbScraper,
        ]
        patches = [patch.object(cls, "scrape", return_value=[]) for cls in scraper_classes]
        patches.append(
            patch.object(scrapers.MasScraper, "scrape", return_value=mas_jobs or [])
        )
        for p in patches:
            p.start()
        return patches

    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs")
    @patch("main.PlaywrightScraper")
    def test_run_scraper_deduplicates_and_alerts(
        self, mock_playwright_cls, mock_load_seen, mock_save_seen, mock_send_email
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "Playwright"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        existing_job = Job(
            title="Existing Job",
            company="Some Company",
            url="https://example.com/job1",
            source="Test",
        )
        mock_load_seen.return_value = {existing_job.job_id}

        mas_job = Job(
            title="Intern - Digitalization",
            company="MAS Holdings",
            url="https://egmh.fa.us6.oraclecloud.com/job/21399",
            source="MAS Holdings",
        )

        patches = self._start_scraper_patches([mas_job])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                with patch("main.send_trend_report_email") as mock_send_trend:
                    ok = run_scraper(history_file=history_path)

                self.assertTrue(ok)
                mock_send_trend.assert_not_called()

                saved_history = load_job_history(history_path)
                self.assertEqual(len(saved_history), 1)
                self.assertEqual(saved_history[0].job_id, mas_job.job_id)

            mock_save_seen.assert_called_once()
            saved_seen = mock_save_seen.call_args[0][0]
            self.assertIn(existing_job.job_id, saved_seen)
            self.assertIn(mas_job.job_id, saved_seen)

            mock_send_email.assert_called_once()
            email_body, email_subject = mock_send_email.call_args[0]
            self.assertIn("Intern - Digitalization", email_body)
            self.assertIn("MAS Holdings", email_body)
            self.assertEqual(email_subject, "🔔 1 New Internship(s) Found!")
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_trend_report_email", return_value=True)
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_monthly_run_sends_digest_even_with_zero_new_jobs(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        _mock_save_seen,
        mock_send_alert,
        mock_send_trend,
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "Playwright"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        patches = self._start_scraper_patches([])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
                ok = run_scraper(send_trend_report=True, history_file=history_path, observed_at=now)

            self.assertTrue(ok)
            mock_send_alert.assert_not_called()
            mock_send_trend.assert_called_once()
            report = mock_send_trend.call_args[0][0]
            self.assertEqual(report.total_observations, 0)
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_trend_report_email")
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_corrupt_history_aborts_trend_digest_without_blocking_alerts(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        mock_save_seen,
        mock_send_alert,
        mock_send_trend,
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "Playwright"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        mas_job = Job(
            title="Software Engineering Intern",
            company="MAS Holdings",
            url="https://example.com/sw-intern",
            source="MAS Holdings",
        )
        patches = self._start_scraper_patches([mas_job])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                corrupt_history = os.path.join(tmpdir, "job_history.jsonl")
                with open(corrupt_history, "w", encoding="utf-8") as handle:
                    handle.write("{corrupt-line\n")

                ok = run_scraper(send_trend_report=True, history_file=corrupt_history)

            self.assertFalse(ok)
            mock_send_alert.assert_called_once()
            mock_save_seen.assert_called_once()
            mock_send_trend.assert_not_called()
        finally:
            for p in patches:
                p.stop()

    def test_workflow_schedule_and_state_persistence_configured(self):
        workflow_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            ".github",
            "workflows",
            "scrape.yml",
        )
        with open(workflow_path, "r", encoding="utf-8") as handle:
            content = handle.read()

        self.assertIn("cron: '17 * * * *'", content)
        self.assertIn("cron: '37 3 1 * *'", content)
        self.assertIn("monthly personal trend report digest", content.lower())
        self.assertIn("TREND_REPORT_EMAIL", content)
        self.assertIn("SEND_TREND_REPORT", content)
        self.assertIn("job_history.jsonl", content)
        self.assertIn("seenjobs.txt", content)

    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs")
    @patch("main.PlaywrightScraper")
    def test_run_scraper_deduplicates_and_alerts_entry_level_jobs(
        self, mock_playwright_cls, mock_load_seen, mock_save_seen, mock_send_email
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "Playwright"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        seen_entry_job = Job(
            title="Junior QA Engineer",
            company="SeenCorp",
            url="https://example.com/seen-entry",
            source="WSO2",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )
        new_entry_job = Job(
            title="Associate Software Engineer",
            company="MAS Legato",
            url="https://egmh.fa.us6.oraclecloud.com/job/99901",
            source="MAS Holdings",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )
        new_intern_job = Job(
            title="Intern - Digitalization",
            company="MAS Holdings",
            url="https://egmh.fa.us6.oraclecloud.com/job/21399",
            source="MAS Holdings",
        )
        mock_load_seen.return_value = {seen_entry_job.job_id}

        patches = self._start_scraper_patches([seen_entry_job, new_entry_job, new_intern_job])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                with patch("main.send_trend_report_email"):
                    ok = run_scraper(history_file=history_path)

                self.assertTrue(ok)
                saved_history = load_job_history(history_path)
                self.assertEqual(
                    {obs.job_id for obs in saved_history},
                    {seen_entry_job.job_id, new_entry_job.job_id, new_intern_job.job_id},
                )

            saved_seen = mock_save_seen.call_args[0][0]
            self.assertIn(new_entry_job.job_id, saved_seen)
            self.assertIn(new_intern_job.job_id, saved_seen)

            mock_send_email.assert_called_once()
            email_body, email_subject = mock_send_email.call_args[0]
            self.assertEqual(email_subject, "🔔 1 New Internship(s) & 1 Entry-Level Job(s) Found!")
            self.assertNotIn("Junior QA Engineer", email_body)
            self.assertIn("Intern - Digitalization", email_body)
            self.assertIn("Entry-Level Jobs", email_body)
            self.assertIn("Associate Software Engineer", email_body)
            self.assertLess(email_body.index("Intern - Digitalization"), email_body.index("Entry-Level Jobs"))
            self.assertLess(email_body.index("Entry-Level Jobs"), email_body.index("Associate Software Engineer"))
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_run_scraper_writes_persistent_diagnostic_log_without_secrets(
        self, mock_playwright_cls, _mock_load_seen, _mock_save_seen, _mock_send_email
    ):
        from scrapers.base import STATUS_BLOCKED, PortalDiagnostic
        import logging

        mock_playwright = MagicMock()
        mock_playwright.name = "PlaywrightBrowser"
        mock_playwright.scrape.return_value = []
        mock_playwright.last_diagnostic = PortalDiagnostic(
            portal_name="PlaywrightBrowser",
            status=STATUS_BLOCKED,
            http_status=403,
            message="Virtusa returned HTTP 403 (access blocked).",
        )
        mock_playwright_cls.return_value = mock_playwright

        patches = self._start_scraper_patches([])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                secret_env = {
                    "GMAIL_APP_PASSWORD": "secret-app-password-xyz",
                    "NOTIFY_EMAIL": "private-sub@example.com",
                }
                with patch.dict(os.environ, secret_env, clear=False), patch(
                    "main.send_trend_report_email"
                ):
                    ok = run_scraper(history_file=history_path, log_file=log_path)

                self.assertTrue(ok)
                for h in logging.getLogger().handlers:
                    h.flush()
                with open(log_path, "r", encoding="utf-8") as fh:
                    log_text = fh.read()

                self.assertIn("Per-portal diagnostic summary:", log_text)
                self.assertIn("[blocked] PlaywrightBrowser", log_text)
                self.assertIn("DEGRADED PORTALS", log_text)
                self.assertNotIn("secret-app-password-xyz", log_text)
                self.assertNotIn("private-sub@example.com", log_text)

                root = logging.getLogger()
                abs_log = os.path.abspath(log_path)
                for h in list(root.handlers):
                    if getattr(h, "baseFilename", None) == abs_log:
                        root.removeHandler(h)
                        h.close()
        finally:
            for p in patches:
                p.stop()


if __name__ == "__main__":
    unittest.main()
