import unittest
from unittest.mock import patch, MagicMock
import requests

from scrapers.linkedin import LinkedInScraper
from models.job import Job


SAMPLE_HTML_RESPONSE = """
<ul class="jobs-search__results-list">
    <li>
        <div class="base-card">
            <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/trainee-full-stack-developer-at-w3icon-4465465102?position=1&amp;refId=abc&amp;trackingId=xyz">
                <span class="sr-only">Trainee Full-Stack Developer</span>
            </a>
            <div class="base-search-card__info">
                <h3 class="base-search-card__title">
                    Trainee Full-Stack Developer
                </h3>
                <h4 class="base-search-card__subtitle">
                    <a class="hidden-nested-link" href="https://lk.linkedin.com/company/w3icon">
                        W3ICON
                    </a>
                </h4>
                <span class="job-search-card__location">Colombo, Sri Lanka</span>
            </div>
        </div>
    </li>
    <li>
        <div class="base-card">
            <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/logistics-intern-4465400738?position=2&amp;refId=abc">
                <span class="sr-only">Logistics Intern</span>
            </a>
            <div class="base-search-card__info">
                <h3 class="base-search-card__title">
                    Logistics Intern
                </h3>
                <h4 class="base-search-card__subtitle">
                    Sun Industrial Tyres
                </h4>
            </div>
        </div>
    </li>
    <li>
        <div class="base-card">
            <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/qa-intern-12345?position=3">
                <span class="sr-only">QA Intern</span>
            </a>
            <div class="base-search-card__info">
                <h3 class="base-search-card__title">
                    QA Intern
                </h3>
                <h4 class="base-search-card__subtitle">
                    TechCorp Sri Lanka
                </h4>
            </div>
        </div>
    </li>
</ul>
"""


class TestLinkedInScraper(unittest.TestCase):
    @patch("scrapers.linkedin.requests.Session")
    def test_scrape_parses_relevant_jobs_and_cleans_urls(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = SAMPLE_HTML_RESPONSE
        mock_session.get.return_value = mock_response

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"])
        jobs = scraper.scrape()

        # Should match Trainee Full-Stack Developer and QA Intern, but NOT Logistics Intern
        titles = [j.title for j in jobs]
        self.assertIn("Trainee Full-Stack Developer", titles)
        self.assertIn("QA Intern", titles)
        self.assertNotIn("Logistics Intern", titles)

        # Verify tracking query parameters are cleanly stripped
        for job in jobs:
            self.assertEqual(job.source, "LinkedIn")
            self.assertNotIn("?", job.url)
            self.assertNotIn("position=", job.url)
            self.assertNotIn("trackingId=", job.url)

        fullstack_job = next(j for j in jobs if j.title == "Trainee Full-Stack Developer")
        self.assertEqual(
            fullstack_job.url,
            "https://lk.linkedin.com/jobs/view/trainee-full-stack-developer-at-w3icon-4465465102",
        )
        self.assertEqual(fullstack_job.company, "W3ICON")

    @patch("scrapers.linkedin.requests.Session")
    def test_query_parameters_sent_to_linkedin(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "<ul></ul>"
        mock_session.get.return_value = mock_response

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"])
        scraper.scrape()

        mock_session.get.assert_called_once()
        args, kwargs = mock_session.get.call_args
        self.assertEqual(args[0], scraper.SEARCH_API_URL)
        params = kwargs.get("params", {})
        self.assertEqual(params.get("keywords"), "software intern")
        self.assertEqual(params.get("location"), "Sri Lanka")
        self.assertEqual(params.get("f_TPR"), "r86400")  # past 24 hours

    @patch("scrapers.linkedin.requests.Session")
    def test_handles_rate_limit_429_gracefully(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session

        mock_response_429 = MagicMock()
        mock_response_429.status_code = 429

        mock_response_200 = MagicMock()
        mock_response_200.status_code = 200
        mock_response_200.text = SAMPLE_HTML_RESPONSE

        mock_session.get.side_effect = [mock_response_429, mock_response_200]

        scraper = LinkedInScraper(
            location="Sri Lanka", queries=["software intern", "qa intern"]
        )
        jobs = scraper.scrape()

        # Scraper should not crash, and should successfully process the 2nd query
        self.assertGreater(len(jobs), 0)

    @patch("scrapers.linkedin.requests.Session")
    def test_handles_request_exception_gracefully(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = requests.RequestException("Connection timeout")

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"])
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()
