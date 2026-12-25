import unittest
from unittest.mock import patch, MagicMock

from scrapers import http_client
from scrapers.mas import MasScraper
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job


class TestMasScraper(unittest.TestCase):
    """Test suite for MasScraper (MAS Holdings Oracle Cloud HCM API)."""

    def setUp(self):
        self.scraper = MasScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_successful_filtering(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 2,
                    "requisitionList": [
                        {
                            "Id": 21399,
                            "Title": "Intern - Digitalization",
                            "LegalEmployer": "MAS Legato (Pvt) Ltd",
                            "Organization": "MAS Legato",
                            "BusinessUnit": "MAS Legato",
                        },
                        {
                            "Id": 21400,
                            "Title": "Senior Merchandiser",
                            "LegalEmployer": "MAS Linea Aqua",
                            "Organization": "Linea Aqua",
                            "BusinessUnit": "Apparel",
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Intern - Digitalization")
        self.assertEqual(jobs[0].company, "MAS Legato (Pvt) Ltd")
        self.assertEqual(
            jobs[0].url,
            "https://egmh.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/21399",
        )
        self.assertEqual(jobs[0].source, "MAS Holdings")
        self.assertTrue(len(jobs[0].job_id) == 32)

    @patch("scrapers.http_client.get")
    def test_scrape_pagination(self, mock_get):
        # Page 1: 1 relevant job, total count 2, limit 1
        page1 = {
            "items": [
                {
                    "TotalJobsCount": 2,
                    "requisitionList": [
                        {
                            "Id": 21399,
                            "Title": "Intern - Digitalization",
                            "LegalEmployer": "MAS Legato",
                        }
                    ],
                }
            ]
        }
        # Page 2: 1 relevant job
        page2 = {
            "items": [
                {
                    "TotalJobsCount": 2,
                    "requisitionList": [
                        {
                            "Id": 21405,
                            "Title": "Software Engineering Intern",
                            "LegalEmployer": "MAS Holdings",
                        }
                    ],
                }
            ]
        }

        mock_resp1 = MagicMock(status_code=200)
        mock_resp1.json.return_value = page1
        mock_resp2 = MagicMock(status_code=200)
        mock_resp2.json.return_value = page2

        mock_get.side_effect = [mock_resp1, mock_resp2]

        # Use small limit to test pagination logic
        self.scraper.page_limit = 1
        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Intern - Digitalization")
        self.assertEqual(jobs[1].title, "Software Engineering Intern")
        self.assertEqual(mock_get.call_count, 2)

    @patch("scrapers.http_client.get")
    def test_scrape_deduplication(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 2,
                    "requisitionList": [
                        {
                            "Id": 21399,
                            "Title": "Intern - Digitalization",
                            "LegalEmployer": "MAS Legato",
                        },
                        {
                            "Id": 21399,  # Duplicate ID
                            "Title": "Intern - Digitalization",
                            "LegalEmployer": "MAS Legato",
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)

    @patch("scrapers.http_client.get")
    def test_scrape_company_fallbacks(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 3,
                    "requisitionList": [
                        {
                            "Id": 3001,
                            "Title": "IT Intern",
                            "LegalEmployer": None,
                            "Organization": "MAS Bodyline",
                        },
                        {
                            "Id": 3002,
                            "Title": "Data Analyst Intern",
                            "LegalEmployer": None,
                            "Organization": None,
                            "BusinessUnit": "MAS Active",
                        },
                        {
                            "Id": 3003,
                            "Title": "QA Intern",
                            "LegalEmployer": None,
                            "Organization": None,
                            "BusinessUnit": None,
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 3)
        self.assertEqual(jobs[0].company, "MAS Bodyline")
        self.assertEqual(jobs[1].company, "MAS Active")
        self.assertEqual(jobs[2].company, "MAS Holdings")

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Connection timeout")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_handles_invalid_json(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.side_effect = ValueError("Invalid JSON")
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_early_career_eligibility_and_internship_precedence(self, mock_get):
        mock_response = MagicMock(status_code=200)
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 5,
                    "requisitionList": [
                        {
                            "Id": 4001,
                            "Title": "Intern - Digitalization",
                            "LegalEmployer": "MAS Legato",
                        },
                        {
                            "Id": 4002,
                            "Title": "Graduate Software Engineer",
                            "LegalEmployer": "MAS Legato",
                            "ShortDescriptionStr": "0-2 years of experience required.",
                        },
                        {
                            "Id": 4003,
                            "Title": "Entry-Level Data Analyst",
                            "LegalEmployer": "MAS Legato",
                            "ShortDescriptionStr": "Minimum 3 years experience required.",
                        },
                        {
                            "Id": 4004,
                            "Title": "Software Engineer",
                            "LegalEmployer": "MAS Legato",
                        },
                        {
                            "Id": 4005,
                            "Title": "Senior Software Engineer",
                            "LegalEmployer": "MAS Legato",
                            "ShortDescriptionStr": "0-1 years experience.",
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        by_title = {j.title: j for j in jobs}

        self.assertEqual(set(by_title.keys()), {"Intern - Digitalization", "Graduate Software Engineer"})
        self.assertEqual(by_title["Intern - Digitalization"].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(by_title["Graduate Software Engineer"].alert_type, ALERT_TYPE_ENTRY_LEVEL)


if __name__ == "__main__":
    unittest.main()
