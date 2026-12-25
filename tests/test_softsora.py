import logging
from logging.handlers import RotatingFileHandler
import os
import unittest
from unittest.mock import MagicMock, patch

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from scrapers import http_client
from scrapers.softsora import SoftSoraScraper


class TestSoftSoraScraper(unittest.TestCase):
    """Test suite for SoftSoraScraper (Next.js hydration/JSON-LD, HTML fallback, retry, and log isolation)."""

    def setUp(self):
        self.scraper = SoftSoraScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_next_data_hydration_with_jobs_and_single_request(self, mock_get):
        next_data = {
            "props": {
                "pageProps": {
                    "jobs": [
                        {
                            "title": "Software Engineering Intern",
                            "slug": "software-engineering-intern",
                        },
                        {
                            "title": "Senior Operations Manager",
                            "slug": "senior-operations-manager",
                        },
                        {
                            "title": "QA Engineering Intern &#8211; Colombo",
                            "url": "https://softsora.com/careers/qa-intern/",
                        },
                        {
                            "title": "Associate Full-Stack Developer",
                            "slug": "associate-fullstack",
                            "description": "<p>Ideal for recent graduates with 0-2 years of experience.</p>",
                        },
                        {
                            "title": "Junior QA Engineer",
                            "slug": "junior-qa",
                            "description": "<p>Requires 3+ years of experience.</p>",
                        },
                    ]
                }
            }
        }
        import json

        html_resp = MagicMock(
            status_code=200,
            text=f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></body></html>',
        )
        mock_get.return_value = html_resp

        jobs = self.scraper.scrape()

        # Must only request canonical CAREERS_PAGE_URL (no trailing slash, no retired WordPress REST endpoint)
        mock_get.assert_called_once()
        self.assertEqual(SoftSoraScraper.CAREERS_PAGE_URL, "https://softsora.com/careers")
        self.assertEqual(mock_get.call_args[0][0], "https://softsora.com/careers")
        self.assertEqual(mock_get.call_args.kwargs["curl_options"], SoftSoraScraper.IPV4_CURL_OPTIONS)

        self.assertEqual(len(jobs), 3)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].company, "SoftSora")
        self.assertEqual(jobs[0].url, "https://softsora.com/careers/software-engineering-intern")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "QA Engineering Intern – Colombo")
        self.assertEqual(jobs[1].url, "https://softsora.com/careers/qa-intern/")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[2].title, "Associate Full-Stack Developer")
        self.assertEqual(jobs[2].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_next_app_router_rsc_and_json_ld_jobs(self, mock_get):
        import json

        ld_json = json.dumps({
            "@context": "https://schema.org",
            "@type": "JobPosting",
            "title": "Data Analytics Intern",
            "url": "https://softsora.com/careers/data-analytics-intern",
            "description": "Work with data pipelines.",
        })
        rsc_payload = json.dumps({
            "careers": [
                {
                    "jobTitle": "DevOps Engineering Intern",
                    "slug": "devops-intern",
                }
            ]
        })
        rsc_escaped = json.dumps(f"7:{rsc_payload}")
        html_doc = (
            f'<html><head><script type="application/ld+json">{ld_json}</script></head>'
            f'<body><script>self.__next_f.push([1,{rsc_escaped}])</script></body></html>'
        )
        mock_get.return_value = MagicMock(status_code=200, text=html_doc)

        jobs = self.scraper.scrape()
        by_title = {j.title: j for j in jobs}
        self.assertEqual(set(by_title.keys()), {"Data Analytics Intern", "DevOps Engineering Intern"})
        self.assertEqual(by_title["DevOps Engineering Intern"].url, "https://softsora.com/careers/devops-intern")

    @patch("scrapers.http_client.get")
    def test_scrape_html_fallback_with_jobs_and_detail_lookup(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html>
                <body>
                    <div class="elementor-widget-loop-grid">
                        <div class="elementor-loop-item">
                            <h3 class="elementor-heading-title">
                                <a href="https://softsora.com/career/web-dev-intern/">Web Development Intern</a>
                            </h3>
                        </div>
                        <div class="elementor-loop-item">
                            <h3><a href="https://softsora.com/career/junior-backend/">Junior Backend Developer</a></h3>
                        </div>
                        <div class="elementor-loop-item">
                            <h3><a href="https://softsora.com/career/entry-web/">Entry-Level Web Developer</a></h3>
                        </div>
                        <div class="elementor-loop-item">
                            <h3 class="elementor-heading-title">
                                <a href="https://softsora.com/career/driver/">Company Driver</a>
                            </h3>
                        </div>
                    </div>
                </body>
            </html>
            """,
        )
        detail_ok = MagicMock(status_code=200, text="<main><p>0-1 years experience required.</p></main>")
        detail_reject = MagicMock(status_code=200, text="<main><p>More than 2 years of experience.</p></main>")

        mock_get.side_effect = [html_resp, detail_ok, detail_reject]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Web Development Intern")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Junior Backend Developer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_nextjs_talent_pool_empty_confirmed_without_404_warning(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="<html><body><h1>CAREERS</h1><p>Build your career with SoftSora.</p><a>Join the talent pool</a></body></html>",
        )
        mock_get.return_value = html_resp

        with self.assertLogs(self.scraper.logger.name, level="INFO") as cm:
            jobs = self.scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(self.scraper.last_diagnostic.status, "empty_confirmed")
        self.assertFalse(any("404" in msg for msg in cm.output))
        mock_get.assert_called_once()

    @patch("scrapers.http_client.get")
    def test_scrape_html_empty_state_marker(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html>
                <body>
                    <div class="elementor-widget-loop-grid">
                        <div class="e-loop-nothing-found-message">
                            "No current openings, but we're always seeking talented individuals."
                        </div>
                    </div>
                </body>
            </html>
            """,
        )
        mock_get.return_value = html_resp
        self.assertEqual(self.scraper.scrape(), [])
        self.assertEqual(self.scraper.last_diagnostic.status, "empty_confirmed")

    @patch("scrapers.http_client.get")
    def test_scrape_nextjs_layout_mismatch_flagged(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="<html><body><h1>Home</h1><p>Unrecognized markup.</p></body></html>",
        )
        mock_get.return_value = html_resp
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(self.scraper.last_diagnostic.status, "layout_mismatch")

    @patch("scrapers.softsora.time.sleep")
    @patch("scrapers.http_client.get")
    def test_scrape_retries_transient_network_blip_and_recovers(self, mock_get, mock_sleep):
        ok_resp = MagicMock(
            status_code=200,
            text='<html><body><a href="/careers/se-intern">Software Engineering Intern</a></body></html>',
        )
        mock_get.side_effect = [http_client.RequestException("Temporary DNS blip"), ok_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(self.scraper.last_diagnostic.status, "ok")
        mock_sleep.assert_called_once()

    @patch("scrapers.softsora.time.sleep")
    @patch("scrapers.http_client.get")
    def test_scrape_retries_connect_timeout_with_tuple_timeout_and_backoff(self, mock_get, mock_sleep):
        ok_resp = MagicMock(
            status_code=200,
            text='<html><body><a href="/careers/se-intern">Software Engineering Intern</a></body></html>',
        )
        mock_get.side_effect = [
            http_client.ConnectTimeout("Connection timed out"),
            http_client.ConnectTimeout("Connection timed out"),
            ok_resp,
        ]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(self.scraper.last_diagnostic.status, "ok")
        from curl_cffi.const import CurlOpt

        self.assertEqual(mock_get.call_count, 3)
        for call in mock_get.call_args_list:
            self.assertEqual(call.args[0], "https://softsora.com/careers")
            self.assertEqual(call.kwargs["timeout"], (15, 30))
            self.assertEqual(call.kwargs["curl_options"], {CurlOpt.IPRESOLVE: 1})
        self.assertEqual(mock_sleep.call_count, 2)
        first_wait = mock_sleep.call_args_list[0].args[0]
        second_wait = mock_sleep.call_args_list[1].args[0]
        self.assertTrue(5.1 <= first_wait <= 5.5, f"Unexpected first backoff: {first_wait}")
        self.assertTrue(10.1 <= second_wait <= 10.5, f"Unexpected second backoff: {second_wait}")

    @patch("scrapers.softsora.time.sleep")
    @patch("scrapers.http_client.get")
    def test_scrape_handles_exhausted_network_error_without_polluting_prod_log(self, mock_get, mock_sleep):
        mock_get.side_effect = http_client.RequestException("Host unreachable")

        prod_log = os.path.abspath(
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "scraper.log")
        )
        for handler in logging.getLogger().handlers:
            if isinstance(handler, RotatingFileHandler):
                self.assertNotEqual(os.path.abspath(handler.baseFilename), prod_log)

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(self.scraper.last_diagnostic.status, "network_error")
        self.assertEqual(mock_get.call_count, 3)  # initial + 2 retries
        self.assertEqual(mock_sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
