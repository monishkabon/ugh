import unittest
from unittest.mock import patch, MagicMock
import requests

from scrapers.softsora import SoftSoraScraper
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job


class TestSoftSoraScraper(unittest.TestCase):
    """Test suite for SoftSoraScraper (WordPress REST API and Elementor HTML fallback)."""

    def setUp(self):
        self.scraper = SoftSoraScraper()

    @patch("requests.get")
    def test_scrape_rest_api_with_jobs(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = [
            {
                "id": 101,
                "title": {"rendered": "Software Engineering Intern"},
                "link": "https://softsora.com/career/software-engineering-intern/",
            },
            {
                "id": 102,
                "title": {"rendered": "Senior Operations Manager"},  # Not relevant
                "link": "https://softsora.com/career/senior-operations-manager/",
            },
            {
                "id": 103,
                "title": {"rendered": "QA Engineering Intern &#8211; Colombo"},
                "link": "https://softsora.com/career/qa-intern/",
            },
        ]
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].company, "SoftSora")
        self.assertEqual(
            jobs[0].url, "https://softsora.com/career/software-engineering-intern/"
        )
        self.assertEqual(jobs[0].source, "SoftSora")

        self.assertEqual(jobs[1].title, "QA Engineering Intern – Colombo")
        self.assertEqual(jobs[1].company, "SoftSora")
        self.assertEqual(jobs[1].url, "https://softsora.com/career/qa-intern/")

    @patch("requests.get")
    def test_scrape_rest_api_empty_list(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = []
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("requests.get")
    def test_scrape_html_fallback_with_jobs(self, mock_get):
        # REST API fails with 404
        rest_resp = MagicMock(status_code=404)
        rest_resp.raise_for_status.side_effect = requests.HTTPError("404 Not Found")

        # HTML response has loop item
        html_resp = MagicMock(status_code=200)
        html_resp.text = """
        <html>
            <body>
                <div class="elementor-widget-loop-grid">
                    <div class="elementor-loop-item">
                        <h3 class="elementor-heading-title">
                            <a href="https://softsora.com/career/web-dev-intern/">Web Development Intern</a>
                        </h3>
                    </div>
                    <div class="elementor-loop-item">
                        <h3 class="elementor-heading-title">
                            <a href="https://softsora.com/career/driver/">Company Driver</a>
                        </h3>
                    </div>
                </div>
            </body>
        </html>
        """

        mock_get.side_effect = [rest_resp, html_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Web Development Intern")
        self.assertEqual(jobs[0].url, "https://softsora.com/career/web-dev-intern/")
        self.assertEqual(jobs[0].source, "SoftSora")

    @patch("requests.get")
    def test_scrape_html_fallback_empty_state(self, mock_get):
        rest_resp = MagicMock(status_code=404)
        rest_resp.raise_for_status.side_effect = requests.HTTPError("404 Not Found")

        html_resp = MagicMock(status_code=200)
        html_resp.text = """
        <html>
            <body>
                <div class="elementor-widget-loop-grid">
                    <div class="e-loop-nothing-found-message">
                        <div class="e-loop-nothing-found-message__text">
                            "No current openings, but we're always seeking talented individuals. Submit your CV in the section below, and we'll reach out when an opportunity fits!"
                        </div>
                    </div>
                </div>
            </body>
        </html>
        """

        mock_get.side_effect = [rest_resp, html_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("requests.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = requests.RequestException("Host unreachable")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("requests.get")
    def test_scrape_rest_api_early_career_filtering(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = [
            {
                "id": 201,
                "title": {"rendered": "Associate Full-Stack Developer"},
                "link": "https://softsora.com/career/associate-fullstack/",
                "content": {"rendered": "<p>Ideal for recent graduates with 0-2 years of experience.</p>"},
            },
            {
                "id": 202,
                "title": {"rendered": "Junior QA Engineer"},
                "link": "https://softsora.com/career/junior-qa/",
                "content": {"rendered": "<p>Requires 3+ years of experience.</p>"},
            },
            {
                "id": 203,
                "title": {"rendered": "Software Engineer"},
                "link": "https://softsora.com/career/software-engineer/",
                "content": {"rendered": "<p>Build scalable web applications.</p>"},
            },
        ]
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate Full-Stack Developer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("requests.get")
    def test_scrape_html_fallback_early_career_with_detail_page(self, mock_get):
        rest_resp = MagicMock(status_code=404)
        rest_resp.raise_for_status.side_effect = requests.HTTPError("404 Not Found")

        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <div class="elementor-widget-loop-grid">
                    <div class="elementor-loop-item">
                        <h3><a href="https://softsora.com/career/junior-backend/">Junior Backend Developer</a></h3>
                    </div>
                    <div class="elementor-loop-item">
                        <h3><a href="https://softsora.com/career/entry-web/">Entry-Level Web Developer</a></h3>
                    </div>
                </div>
            </body></html>
            """,
        )
        detail_ok = MagicMock(status_code=200, text="<main><p>0-1 years experience required.</p></main>")
        detail_reject = MagicMock(status_code=200, text="<main><p>More than 2 years of experience.</p></main>")

        mock_get.side_effect = [rest_resp, html_resp, detail_ok, detail_reject]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Backend Developer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("requests.get")
    def test_scrape_rest_404_logged_and_nextjs_talent_pool_empty_confirmed(self, mock_get):
        rest_resp = MagicMock(status_code=404)
        html_resp = MagicMock(
            status_code=200,
            text="<html><body><h1>CAREERS</h1><p>Build your career with SoftSora.</p><a>Join the talent pool</a></body></html>",
        )
        mock_get.side_effect = [rest_resp, html_resp]

        with self.assertLogs(self.scraper.logger.name, level="WARNING") as cm:
            jobs = self.scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertTrue(any("404" in msg for msg in cm.output))
        self.assertEqual(self.scraper.last_diagnostic.status, "empty_confirmed")

    @patch("requests.get")
    def test_scrape_nextjs_layout_mismatch_flagged(self, mock_get):
        rest_resp = MagicMock(status_code=404)
        html_resp = MagicMock(
            status_code=200,
            text="<html><body><h1>Home</h1><p>Unrecognized markup.</p></body></html>",
        )
        mock_get.side_effect = [rest_resp, html_resp]
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(self.scraper.last_diagnostic.status, "layout_mismatch")


if __name__ == "__main__":
    unittest.main()
