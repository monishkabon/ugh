import unittest
from unittest.mock import patch, MagicMock
import requests

from scrapers.softsora import SoftSoraScraper
from models.job import Job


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


if __name__ == "__main__":
    unittest.main()
