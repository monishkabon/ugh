from datetime import datetime, timezone
import logging
import os
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from main import _parse_args, run_scraper
import scrapers
from services.job_history import load_job_history


def _cleanup_log_handler(log_path: str) -> None:
    root = logging.getLogger()
    abs_log = os.path.abspath(log_path)
    for h in list(root.handlers):
        if getattr(h, "baseFilename", None) == abs_log:
            root.removeHandler(h)
            h.close()


class TestOrchestration(unittest.TestCase):
    """Integration tests verifying orchestration, history recording, weekly/monthly gating, and recipient/log isolation."""

    def _start_scraper_patches(self, mas_jobs=None, mock_reporters=True):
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
            scrapers.VirtusaScraper,
        ]
        patches = [patch.object(cls, "scrape", return_value=[]) for cls in scraper_classes]
        patches.append(
            patch.object(scrapers.MasScraper, "scrape", return_value=mas_jobs or [])
        )
        if mock_reporters:
            patches.append(patch("main.send_discord_run_report", return_value=False))
            patches.append(patch("main.send_run_report_email", return_value=False))
            patches.append(patch("main.write_github_step_summary", return_value=False))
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
            match_basis="title_role:digitalization",
        )

        patches = self._start_scraper_patches([mas_job])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                try:
                    with patch("main.send_trend_report_email") as mock_send_trend, patch(
                        "main.send_weekly_report_email"
                    ) as mock_send_weekly:
                        ok = run_scraper(history_file=history_path, log_file=log_path)

                    self.assertTrue(ok)
                    mock_send_trend.assert_not_called()
                    mock_send_weekly.assert_not_called()

                    saved_history = load_job_history(history_path)
                    self.assertEqual(len(saved_history), 1)
                    self.assertEqual(saved_history[0].job_id, mas_job.job_id)
                    self.assertEqual(saved_history[0].alert_type, ALERT_TYPE_INTERNSHIP)
                    self.assertEqual(saved_history[0].match_basis, "title_role:digitalization")
                finally:
                    _cleanup_log_handler(log_path)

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
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
                try:
                    ok = run_scraper(
                        send_trend_report=True,
                        history_file=history_path,
                        observed_at=now,
                        log_file=log_path,
                    )
                finally:
                    _cleanup_log_handler(log_path)

            self.assertTrue(ok)
            mock_send_alert.assert_not_called()
            mock_send_trend.assert_called_once()
            report = mock_send_trend.call_args[0][0]
            self.assertEqual(report.total_observations, 0)
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_weekly_report_email", return_value=True)
    @patch("main.send_trend_report_email")
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_weekly_run_cleans_history_and_sends_weekly_report(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        _mock_save_seen,
        mock_send_alert,
        mock_send_trend,
        mock_send_weekly,
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "Playwright"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        patches = self._start_scraper_patches([])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                with open(history_path, "w", encoding="utf-8") as handle:
                    handle.write(
                        '{"job_id":"valid-qe","title":"Intern - Quality Engineering","company":"Sysco LABS",'
                        '"url":"https://sysco/1","source":"Sysco LABS (Workday)",'
                        '"role_category":"Uncategorized","first_seen_at":"2026-12-16T08:00:00+00:00"}\n'
                        '{"job_id":"bad-hr","title":"Intern - Human Resources","company":"MAS",'
                        '"url":"https://mas/hr","source":"MAS Holdings",'
                        '"role_category":"Uncategorized","first_seen_at":"2026-12-16T09:00:00+00:00"}\n'
                    )
                now = datetime(2026, 12, 21, 3, 27, tzinfo=timezone.utc)
                try:
                    ok = run_scraper(
                        send_weekly_report=True,
                        clean_history=True,
                        history_file=history_path,
                        observed_at=now,
                        log_file=log_path,
                    )
                    loaded = load_job_history(history_path)
                finally:
                    _cleanup_log_handler(log_path)

                self.assertTrue(ok)
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].job_id, "valid-qe")
                self.assertEqual(loaded[0].role_category, "QA/Testing")

                mock_send_alert.assert_not_called()
                mock_send_trend.assert_not_called()
                mock_send_weekly.assert_called_once()
                weekly_report = mock_send_weekly.call_args[0][0]
                self.assertEqual(weekly_report.target_week_total, 1)
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_weekly_report_email")
    @patch("main.send_trend_report_email")
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_corrupt_history_aborts_reports_without_blocking_alerts(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        mock_save_seen,
        mock_send_alert,
        mock_send_trend,
        mock_send_weekly,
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
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                with open(corrupt_history, "w", encoding="utf-8") as handle:
                    handle.write("{corrupt-line\n")

                try:
                    ok = run_scraper(
                        send_trend_report=True,
                        send_weekly_report=True,
                        history_file=corrupt_history,
                        log_file=log_path,
                    )
                finally:
                    _cleanup_log_handler(log_path)

            self.assertFalse(ok)
            mock_send_alert.assert_called_once()
            mock_save_seen.assert_called_once()
            mock_send_trend.assert_not_called()
            mock_send_weekly.assert_not_called()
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
        self.assertIn("cron: '27 3 * * 1'", content)
        self.assertIn("cron: '37 3 1 * *'", content)
        self.assertIn("monthly personal trend report digest", content.lower())
        self.assertIn("send_weekly_report", content)
        self.assertIn("SEND_WEEKLY_REPORT", content)
        self.assertIn("CLEAN_JOB_HISTORY", content)
        self.assertIn("TREND_REPORT_EMAIL", content)
        self.assertIn("SEND_TREND_REPORT", content)
        self.assertIn("DISCORD_WEBHOOK_URL", content)
        self.assertIn("DISCORD_REPORT_MODE", content)
        self.assertIn("SEND_RUN_REPORT", content)
        self.assertIn("discord_report_mode", content)
        self.assertIn("run_report_mode", content)
        self.assertIn("GITHUB_STEP_SUMMARY", content)
        self.assertIn("if: ${{ always() }}", content)
        self.assertIn("logs/scraper.log", content)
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
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                try:
                    with patch("main.send_trend_report_email"), patch(
                        "main.send_weekly_report_email"
                    ):
                        ok = run_scraper(history_file=history_path, log_file=log_path)

                    self.assertTrue(ok)
                    saved_history = load_job_history(history_path)
                    self.assertEqual(
                        {obs.job_id for obs in saved_history},
                        {seen_entry_job.job_id, new_entry_job.job_id, new_intern_job.job_id},
                    )
                finally:
                    _cleanup_log_handler(log_path)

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
                try:
                    with patch.dict(os.environ, secret_env, clear=False), patch(
                        "main.send_trend_report_email"
                    ), patch("main.send_weekly_report_email"):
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
                finally:
                    _cleanup_log_handler(log_path)
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_weekly_report_email")
    @patch("main.send_trend_report_email")
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_dry_run_updates_log_without_sending_email_or_saving_state(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        mock_save_seen,
        mock_send_alert,
        mock_send_trend,
        mock_send_weekly,
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "PlaywrightBrowser"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        mas_job = Job(
            title="Software Engineering Intern",
            company="MAS Holdings",
            url="https://example.com/sw-intern-dry",
            source="MAS Holdings",
        )
        patches = self._start_scraper_patches([mas_job])
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                try:
                    ok = run_scraper(
                        history_file=history_path,
                        log_file=log_path,
                        dry_run=True,
                        send_weekly_report=True,
                        send_trend_report=True,
                    )
                    self.assertTrue(ok)
                    mock_send_alert.assert_not_called()
                    mock_send_trend.assert_not_called()
                    mock_send_weekly.assert_not_called()
                    mock_save_seen.assert_not_called()
                    self.assertFalse(os.path.exists(history_path))

                    with open(log_path, "r", encoding="utf-8") as fh:
                        log_text = fh.read()
                    self.assertIn("Dry-run mode enabled", log_text)
                    self.assertIn("Per-portal diagnostic summary:", log_text)
                    self.assertIn("Software Engineering Intern", log_text)
                    self.assertIn("Dry-run finished in", log_text)
                finally:
                    _cleanup_log_handler(log_path)
        finally:
            for p in patches:
                p.stop()

    @patch("main.send_run_report_email", return_value=True)
    @patch("main.send_discord_run_report", return_value=True)
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_dry_run_skips_outbound_reports_by_default_and_honors_explicit_override(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        _mock_save_seen,
        _mock_send_alert,
        mock_discord,
        mock_run_email,
    ):
        mock_playwright = MagicMock()
        mock_playwright.name = "PlaywrightBrowser"
        mock_playwright.scrape.return_value = []
        mock_playwright_cls.return_value = mock_playwright

        patches = self._start_scraper_patches([], mock_reporters=False)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                summary_path = os.path.join(tmpdir, "step_summary.md")
                env = {
                    "DISCORD_REPORT_MODE": "always",
                    "SEND_RUN_REPORT": "always",
                    "GITHUB_STEP_SUMMARY": summary_path,
                }
                try:
                    with patch.dict(os.environ, env, clear=False):
                        ok = run_scraper(
                            history_file=history_path,
                            log_file=log_path,
                            dry_run=True,
                        )
                        self.assertTrue(ok)
                        mock_discord.assert_not_called()
                        mock_run_email.assert_not_called()
                        self.assertTrue(os.path.exists(summary_path))

                        # Explicit argument overrides dry-run suppression and tags mode='dry-run'
                        ok_override = run_scraper(
                            history_file=history_path,
                            log_file=log_path,
                            dry_run=True,
                            discord_report_mode="always",
                            send_run_report="always",
                        )
                        self.assertTrue(ok_override)
                        mock_discord.assert_called_once()
                        mock_run_email.assert_called_once()
                        dispatched_report = mock_discord.call_args[0][0]
                        self.assertEqual(dispatched_report.mode, "dry-run")
                finally:
                    _cleanup_log_handler(log_path)
        finally:
            for p in patches:
                p.stop()

    @patch("main.write_github_step_summary", return_value=True)
    @patch("main.send_run_report_email")
    @patch("main.send_discord_run_report")
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_run_reporting_captures_single_run_redacted_logs_errors_and_isolates_failures(
        self,
        mock_playwright_cls,
        _mock_load_seen,
        mock_save_seen,
        mock_send_alert,
        mock_discord,
        mock_run_email,
        _mock_summary,
    ):
        webhook = "https://discord.com/api/webhooks/888/leak-test-secret"
        mock_playwright = MagicMock()
        mock_playwright.name = "PlaywrightBrowser"
        mock_playwright.scrape.side_effect = RuntimeError(
            f"Browser crashed with {webhook} and secret-pass-999"
        )
        mock_playwright_cls.return_value = mock_playwright

        # Simulate both reporters throwing unexpected exceptions — must NOT break alerts or return value!
        captured_reports = []

        def _failing_discord(rep):
            captured_reports.append(rep)
            raise RuntimeError("Discord endpoint down")

        mock_discord.side_effect = _failing_discord
        mock_run_email.side_effect = RuntimeError("SMTP timeout")

        mas_job = Job(
            title="Software Engineering Intern",
            company="MAS Holdings",
            url="https://example.com/sw-1",
            source="MAS Holdings",
        )
        patches = self._start_scraper_patches([mas_job], mock_reporters=False)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                history_path = os.path.join(tmpdir, "job_history.jsonl")
                log_path = os.path.join(tmpdir, "logs", "scraper.log")
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                with open(log_path, "w", encoding="utf-8") as fh:
                    fh.write("2026-12-20 00:00:00 [INFO] main: OLD_HISTORICAL_LOG_LINE\n")

                env = {
                    "DISCORD_WEBHOOK_URL": webhook,
                    "GMAIL_APP_PASSWORD": "secret-pass-999",
                    "NOTIFY_EMAIL": "subscriber-private@example.com",
                    "DISCORD_REPORT_MODE": "always",
                    "SEND_RUN_REPORT": "errors",
                    "GITHUB_EVENT_NAME": "schedule",
                }
                try:
                    with patch.dict(os.environ, env, clear=False):
                        ok = run_scraper(history_file=history_path, log_file=log_path)

                    # Core exit status remains True because history_ok/weekly_ok/trend_ok succeeded!
                    self.assertTrue(ok)
                    mock_send_alert.assert_called_once()
                    mock_save_seen.assert_called_once()
                    mock_discord.assert_called_once()
                    mock_run_email.assert_called_once()

                    self.assertEqual(len(captured_reports), 1)
                    rep = captured_reports[0]
                    self.assertEqual(rep.severity, "error")
                    self.assertEqual(rep.trigger, "schedule")
                    self.assertEqual(rep.mode, "normal")
                    self.assertEqual(rep.total_jobs, 1)
                    self.assertEqual(rep.new_jobs, 1)
                    self.assertTrue(any(e.stage == "PlaywrightBrowser" for e in rep.errors))
                    self.assertNotIn("OLD_HISTORICAL_LOG_LINE", rep.run_log)
                    self.assertNotIn(webhook, rep.run_log)
                    self.assertNotIn("secret-pass-999", rep.run_log)
                    self.assertNotIn("subscriber-private@example.com", rep.run_log)
                    for err in rep.errors:
                        self.assertNotIn(webhook, err.message)
                        self.assertNotIn("secret-pass-999", err.message)
                finally:
                    _cleanup_log_handler(log_path)
        finally:
            for p in patches:
                p.stop()

    def test_cli_parse_args_report_modes(self):
        defaults = _parse_args([])
        self.assertIsNone(defaults.discord_report_mode)
        self.assertIsNone(defaults.send_run_report)
        self.assertIsNone(defaults.dry_run)

        parsed = _parse_args(
            ["--dry-run", "--discord-report-mode", "errors", "--send-run-report", "never"]
        )
        self.assertTrue(parsed.dry_run)
        self.assertEqual(parsed.discord_report_mode, "errors")
        self.assertEqual(parsed.send_run_report, "never")


if __name__ == "__main__":
    unittest.main()
