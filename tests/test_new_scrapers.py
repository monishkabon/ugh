import unittest
from unittest.mock import patch, MagicMock

from scrapers import http_client
from scrapers.xpressjobs import XpressJobsScraper
from scrapers.hayleys import HayleysScraper
from scrapers.keells import KeellsScraper
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job


class TestXpressJobsScraper(unittest.TestCase):
    """Test suite for XpressJobsScraper."""

    def setUp(self):
        self.scraper = XpressJobsScraper(max_recent_pages=1)

    @patch("scrapers.http_client.get")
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

    @patch("scrapers.http_client.get")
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

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Connection timed out")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_entry_level_qualification_and_exclusions(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {
                "jobId": 3001,
                "jobTitle": "Associate Software Engineer",
                "organizationName": "CloudWorks",
                "description": "0-2 years of experience required.",
            },
            {
                "jobId": 3002,
                "jobTitle": "Data Analyst",
                "organizationName": "InsightLab",
                "description": "Fresh graduates with 1 year experience welcome.",
            },
            {
                "jobId": 3003,
                "jobTitle": "Entry-Level QA Engineer",
                "organizationName": "QualityCo",
                "description": "Minimum 3 years experience required.",
            },
            {
                "jobId": 3004,
                "jobTitle": "Software Engineer",
                "organizationName": "OpaqueCo",
                "description": "Build web platforms.",
            },
            {
                "jobId": 3005,
                "jobTitle": "Junior Accountant",
                "organizationName": "LedgerCo",
                "description": "0-1 years experience.",
            },
            {
                "jobId": 3006,
                "jobTitle": "Trainee Software Engineer",
                "organizationName": "TrainCo",
                "description": "Entry-level training.",
            },
        ]
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        by_title = {j.title: j for j in jobs}

        self.assertEqual(set(by_title.keys()), {
            "Associate Software Engineer",
            "Data Analyst",
            "Trainee Software Engineer",
        })
        self.assertEqual(by_title["Associate Software Engineer"].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(by_title["Data Analyst"].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(by_title["Trainee Software Engineer"].alert_type, ALERT_TYPE_INTERNSHIP)


class TestHayleysScraper(unittest.TestCase):
    """Test suite for HayleysScraper."""

    def setUp(self):
        self.scraper = HayleysScraper()

    @patch("scrapers.http_client.get")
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

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Gateway error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_entry_level_and_experience_filtering(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "items": [
                {
                    "TotalJobsCount": 5,
                    "requisitionList": [
                        {
                            "Id": "601",
                            "Title": "Junior Software Engineer",
                            "LegalEmployer": "Hayleys IT",
                            "ShortDescriptionStr": "0-1 years of experience.",
                        },
                        {
                            "Id": "602",
                            "Title": "IT Support Specialist",
                            "LegalEmployer": "Hayleys Business Solutions",
                            "ExternalDescriptionStr": "Ideal for recent graduates with up to 2 years experience.",
                        },
                        {
                            "Id": "603",
                            "Title": "Associate Data Analyst",
                            "LegalEmployer": "Hayleys Advantis",
                            "ShortDescriptionStr": "Requires at least 4 years of experience.",
                        },
                        {
                            "Id": "604",
                            "Title": "Senior Software Engineer",
                            "LegalEmployer": "Hayleys IT",
                            "ShortDescriptionStr": "1 year experience.",
                        },
                        {
                            "Id": "605",
                            "Title": "Software Engineer",
                            "LegalEmployer": "Hayleys IT",
                        },
                    ],
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = self.scraper.scrape()
        self.assertEqual([j.title for j in jobs], ["Junior Software Engineer", "IT Support Specialist"])
        self.assertTrue(all(j.alert_type == ALERT_TYPE_ENTRY_LEVEL for j in jobs))


class TestKeellsScraper(unittest.TestCase):
    """Test suite for KeellsScraper."""

    def setUp(self):
        self.scraper = KeellsScraper(max_pages=1)

    @patch("scrapers.http_client.get")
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

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Connection error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_entry_level_with_detail_page_and_error_isolation(self, mock_get):
        list_html = """
        <html>
            <body>
                <table class="searchResults">
                    <tr><th>Title</th><th>Location</th><th>Department</th></tr>
                    <tr>
                        <td><a href="/JohnKeellsIT/job/Colombo-Associate-Business-Analyst/111/">Associate Business Analyst</a></td>
                        <td>Colombo, LK</td>
                        <td>John Keells IT</td>
                    </tr>
                    <tr>
                        <td><a href="/JohnKeellsIT/job/Colombo-Junior-Software-Engineer/222/">Junior Software Engineer</a></td>
                        <td>Colombo, LK</td>
                        <td>John Keells IT</td>
                    </tr>
                    <tr>
                        <td><a href="/JohnKeellsIT/job/Colombo-Software-Engineer/333/">Software Engineer</a></td>
                        <td>Colombo, LK</td>
                        <td>John Keells IT</td>
                    </tr>
                </table>
            </body>
        </html>
        """
        list_resp = MagicMock(status_code=200, text=list_html)
        detail_eligible = MagicMock(
            status_code=200,
            text="<main><p>Suitable for recent graduates, 0-2 years of experience.</p></main>",
        )
        detail_over_exp = MagicMock(
            status_code=200,
            text="<main><p>Requires 3-5 years of experience.</p></main>",
        )
        empty_resp = MagicMock(status_code=200, text="<html><body></body></html>")

        mock_get.side_effect = [
            list_resp,
            detail_eligible,
            detail_over_exp,
            http_client.RequestException("Detail timeout"),
            empty_resp,
        ]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate Business Analyst")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)


if __name__ == "__main__":
    unittest.main()
