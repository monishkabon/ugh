import unittest
from unittest.mock import patch, MagicMock
import requests

from scrapers.xpressjobs import XpressJobsScraper
from scrapers.hayleys import HayleysScraper
from scrapers.keells import KeellsScraper
from models.job import Job


class TestXpressJobsScraper(unittest.TestCase):
    """Test suite for XpressJobsScraper."""

    def setUp(self):
        self.scraper = XpressJobsScraper(max_recent_pages=1)

    @patch("requests.get")
    def test_scrape_successful(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {
                "jobId": 1001,
                "jobTitle": "Software Engineering Intern",
                "organizationName": "Tech Lanka Ltd",
                "locations": "Colombo",
            },
            {
                "jobId": 1002,
                "jobTitle": "Senior Head Chef",  # Not relevant
                "organizationName": "Culinary House",
                "locations": "Kandy",
            },
            {
                "jobId": 1003,
                "jobTitle": "Data Analyst Trainee",
                "organizationName": "Analytics Corp",
                "locations": "Remote",
            },
        ]
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].company, "Tech Lanka Ltd")
        self.assertEqual(jobs[0].url, "https://xpress.jobs/jobs/view/1001")
        self.assertEqual(jobs[0].source, "XpressJobs")

        self.assertEqual(jobs[1].title, "Data Analyst Trainee")
        self.assertEqual(jobs[1].company, "Analytics Corp")
        self.assertEqual(jobs[1].url, "https://xpress.jobs/jobs/view/1003")

    @patch("requests.get")
    def test_scrape_deduplication(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        # Same job returned on both general and keyword query
        mock_response.json.return_value = [
            {
                "jobId": 2001,
                "jobTitle": "QA Engineering Intern",
                "organizationName": "QA Soft",
            }
        ]
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)

    @patch("requests.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = requests.RequestException("Connection timed out")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestHayleysScraper(unittest.TestCase):
    """Test suite for HayleysScraper."""

    def setUp(self):
        self.scraper = HayleysScraper()

    @patch("requests.get")
    def test_scrape_successful(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 2,
                    "requisitionList": [
                        {
                            "Id": "501",
                            "Title": "Intern - Business Analyst",
                            "LegalEmployer": "Hayleys Advantis Limited",
                            "PrimaryLocation": "Colombo",
                        },
                        {
                            "Id": "502",
                            "Title": "Senior Tea Taster",  # Not relevant
                            "LegalEmployer": "Hayleys Plantations",
                            "PrimaryLocation": "Nuwara Eliya",
                        },
                        {
                            "Id": "503",
                            "Title": "Technical Intern - Cloud Services",
                            "Organization": "Hayleys Business Solutions",
                            "PrimaryLocation": "Colombo",
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Intern - Business Analyst")
        self.assertEqual(jobs[0].company, "Hayleys Advantis Limited")
        self.assertEqual(
            jobs[0].url,
            "https://emdm.fa.ap1.oraclecloud.com/hcmUI/CandidateExperience/en/sites/hayleys-careers/job/501",
        )
        self.assertEqual(jobs[0].source, "Hayleys")

        self.assertEqual(jobs[1].title, "Technical Intern - Cloud Services")
        self.assertEqual(jobs[1].company, "Hayleys Business Solutions")

    @patch("requests.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = requests.RequestException("Gateway error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestKeellsScraper(unittest.TestCase):
    """Test suite for KeellsScraper."""

    def setUp(self):
        self.scraper = KeellsScraper(max_pages=1)

    @patch("requests.get")
    def test_scrape_successful(self, mock_get):
        sample_html = """
        <html>
            <body>
                <table class="searchResults">
                    <tr><th>Title</th><th>Location</th><th>Department</th></tr>
                    <tr><th>Filter</th><th>Filter</th><th>Filter</th></tr>
                    <tr>
                        <td>
                            <a href="/JohnKeellsIT/job/Colombo-Technical-Intern/12345/">
                                Technical Intern
                            </a>
                        </td>
                        <td>Colombo, LK</td>
                        <td>John Keells IT</td>
                    </tr>
                    <tr>
                        <td>
                            <a href="/Cinnamon/job/Colombo-Executive-Chef/67890/">
                                Executive Chef
                            </a>
                        </td>
                        <td>Colombo, LK</td>
                        <td>Cinnamon Hotels</td>
                    </tr>
                </table>
            </body>
        </html>
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = sample_html
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Technical Intern")
        self.assertEqual(jobs[0].company, "John Keells IT")
        self.assertEqual(
            jobs[0].url,
            "https://careers.keells.com/JohnKeellsIT/job/Colombo-Technical-Intern/12345/",
        )
        self.assertEqual(jobs[0].source, "John Keells")

    @patch("requests.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = requests.RequestException("Connection error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()
