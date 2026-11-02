import unittest
from unittest.mock import patch, MagicMock
from models.job import Job
from main import run_scraper
import scrapers


class TestOrchestration(unittest.TestCase):
    """Integration test verifying orchestration and deduplication with new scrapers."""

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

        # Prepopulate seen jobs with an existing job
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

        # Mock all scraper scrape() methods to prevent outbound network calls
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
        ]

        patches = [patch.object(cls, "scrape", return_value=[]) for cls in scraper_classes]
        patches.append(patch.object(scrapers.MasScraper, "scrape", return_value=[mas_job]))

        for p in patches:
            p.start()

        try:
            run_scraper()

            # Verify seen jobs saved with the new job ID added
            mock_save_seen.assert_called_once()
            saved_seen = mock_save_seen.call_args[0][0]
            self.assertIn(existing_job.job_id, saved_seen)
            self.assertIn(mas_job.job_id, saved_seen)

            # Verify email was triggered for the new job
            mock_send_email.assert_called_once()
            email_body, email_subject = mock_send_email.call_args[0]
            self.assertIn("Intern - Digitalization", email_body)
            self.assertIn("MAS Holdings", email_body)
            self.assertEqual(email_subject, "🔔 1 New Internship(s) Found!")
        finally:
            for p in patches:
                p.stop()


if __name__ == "__main__":
    unittest.main()
