import json
import os
import unittest
from unittest.mock import MagicMock, patch

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from scrapers import http_client
from scrapers.base import (
    STATUS_BLOCKED,
    STATUS_EMPTY_CONFIRMED,
    STATUS_NETWORK_ERROR,
    STATUS_OK,
    STATUS_SKIPPED,
)
from scrapers.virtusa import VirtusaScraper


class TestVirtusaScraper(unittest.TestCase):
    """Offline unit tests for VirtusaScraper (Phenom widgets API, phApp.ddo/JSON-LD fallback, Sri Lanka filter, block handling, toggle)."""

    @patch("scrapers.http_client.create_session")
    def test_default_disabled_skips_http_and_marks_skipped(self, mock_session_cls):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_VIRTUSA_SCRAPER", None)
            scraper = VirtusaScraper()
            jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_session_cls.assert_not_called()
        self.assertEqual(scraper.last_diagnostic.status, STATUS_SKIPPED)
        self.assertFalse(scraper.last_diagnostic.is_degraded)
        self.assertIn("LinkedIn, Rooster, TopJobs, XpressJobs", scraper.last_diagnostic.message)

    @patch("scrapers.http_client.create_session")
    def test_disabled_via_constructor_skips_http_and_marks_skipped(self, mock_session_cls):
        scraper = VirtusaScraper(enabled=False)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_session_cls.assert_not_called()
        self.assertEqual(scraper.last_diagnostic.status, STATUS_SKIPPED)
        self.assertFalse(scraper.last_diagnostic.is_degraded)
        self.assertIn("LinkedIn, Rooster, TopJobs, XpressJobs", scraper.last_diagnostic.message)

    @patch("scrapers.http_client.create_session")
    def test_disabled_via_env_var_skips_http_and_marks_skipped(self, mock_session_cls):
        with patch.dict(os.environ, {"ENABLE_VIRTUSA_SCRAPER": "false"}, clear=False):
            scraper = VirtusaScraper()
            jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_session_cls.assert_not_called()
        self.assertEqual(scraper.last_diagnostic.status, STATUS_SKIPPED)
        self.assertFalse(scraper.last_diagnostic.is_degraded)

    @patch("scrapers.http_client.create_session")
    def test_widgets_api_sri_lanka_filtering_pagination_and_detail_evaluation(self, mock_session_cls):
        warm_resp = MagicMock(status_code=200, headers={}, text="<html><body>Virtusa Careers</body></html>")

        page1_resp = MagicMock(status_code=200, headers={})
        page1_resp.json.return_value = {
            "refineSearch": {
                "totalHits": 5,
                "data": {
                    "jobs": [
                        {
                            "title": "Software Engineering Intern",
                            "jobSeqNo": "VIRT101",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "Join Virtusa engineering in Colombo.",
                        },
                        {
                            "title": "Software Engineering Intern",
                            "jobSeqNo": "VIRT_IN_999",
                            "country": "India",
                            "city": "Chennai",
                            "descriptionTeaser": "India role must be excluded.",
                        },
                        {
                            "title": "Associate Software Engineer",
                            "jobSeqNo": "VIRT102",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "Work on modern cloud systems.",
                        },
                    ]
                },
            }
        }
        page2_resp = MagicMock(status_code=200, headers={})
        page2_resp.json.return_value = {
            "refineSearch": {
                "totalHits": 5,
                "data": {
                    "jobs": [
                        {
                            "title": "Junior QA Engineer",
                            "jobSeqNo": "VIRT103",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "Requires 4+ years experience in test automation.",
                        },
                        {
                            "title": "Senior Java Architect",
                            "jobSeqNo": "VIRT104",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "10+ years experience.",
                        },
                    ]
                },
            }
        }

        detail_ddo = {
            "jobDetail": {
                "data": {
                    "job": {
                        "description": "<p>Ideal for recent graduates with 0-2 years of experience.</p>"
                    }
                }
            }
        }
        detail_resp = MagicMock(
            status_code=200,
            headers={},
            text=f"<html><body><script>window.phApp = {{}}; phApp.ddo = {json.dumps(detail_ddo)};</script></body></html>",
        )

        mock_session = MagicMock()
        mock_session.get.side_effect = [warm_resp, detail_resp]
        mock_session.post.side_effect = [page1_resp, page2_resp]
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True, max_pages=3, page_size=3)
        jobs = scraper.scrape()

        self.assertEqual(mock_session.post.call_count, 2)
        # Verify Sri Lanka facet payload, widgets URL, and Origin header (no path component)
        first_post_args = mock_session.post.call_args_list[0].args
        first_post_kwargs = mock_session.post.call_args_list[0].kwargs
        self.assertEqual(first_post_args[0], "https://www.virtusa.com/careers/job-search/widgets")
        self.assertEqual(first_post_kwargs["headers"]["Origin"], "https://www.virtusa.com")
        sent_payload = first_post_kwargs["json"]
        self.assertEqual(sent_payload["ddoKey"], "refineSearch")
        self.assertEqual(sent_payload["selected_fields"], {"country": ["Sri Lanka"]})

        # India intern excluded, Junior QA (4+ yrs inline) rejected without detail fetch, Senior Architect excluded
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern (Colombo)")
        self.assertEqual(jobs[0].company, "Virtusa")
        self.assertEqual(jobs[0].source, "Virtusa")
        self.assertEqual(jobs[0].url, "https://www.virtusa.com/careers/job-search/global/en/job/VIRT101")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Associate Software Engineer (Colombo)")
        self.assertEqual(jobs[1].url, "https://www.virtusa.com/careers/job-search/global/en/job/VIRT102")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

        # Only VIRT102 required a detail fetch (VIRT103 was already rejected via inline 4+ yrs teaser)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_used, 1)
        self.assertEqual(scraper.last_diagnostic.status, STATUS_OK)

    @patch("scrapers.http_client.create_session")
    def test_widgets_api_zero_sri_lanka_jobs_marks_empty_confirmed(self, mock_session_cls):
        warm_resp = MagicMock(status_code=200, headers={}, text="<html><body>Virtusa Careers</body></html>")
        empty_resp = MagicMock(status_code=200, headers={})
        empty_resp.json.return_value = {
            "refineSearch": {"totalHits": 0, "data": {"jobs": []}}
        }

        mock_session = MagicMock()
        mock_session.get.return_value = warm_resp
        mock_session.post.return_value = empty_resp
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, STATUS_EMPTY_CONFIRMED)
        self.assertFalse(scraper.last_diagnostic.is_degraded)

    @patch("scrapers.http_client.create_session")
    def test_html_phapp_ddo_fallback_when_widgets_endpoint_fails(self, mock_session_cls):
        ddo_payload = {
            "eagerLoadRefineSearch": {
                "data": {
                    "jobs": [
                        {
                            "title": "Trainee Data Engineer",
                            "jobSeqNo": "VIRT201",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                        },
                        {
                            "title": "Data Science Intern",
                            "jobSeqNo": "VIRT_US_1",
                            "country": "United States",
                            "city": "New York",
                        },
                    ]
                }
            }
        }
        warm_html = (
            "<html><body><script>"
            f"phApp.ddo = {json.dumps(ddo_payload)}; phApp.page = {{}};"
            "</script></body></html>"
        )
        warm_resp = MagicMock(status_code=200, headers={}, text=warm_html)
        widgets_500 = MagicMock(status_code=500, headers={}, text="Internal Server Error")
        widgets_500.raise_for_status.side_effect = http_client.HTTPError("500", response=widgets_500)

        mock_session = MagicMock()
        mock_session.get.return_value = warm_resp
        mock_session.post.return_value = widgets_500
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Trainee Data Engineer (Colombo)")
        self.assertEqual(jobs[0].url, "https://www.virtusa.com/careers/job-search/global/en/job/VIRT201")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(scraper.last_diagnostic.status, STATUS_OK)

    @patch("scrapers.http_client.create_session")
    def test_html_json_ld_fallback_extracts_sri_lanka_jobs(self, mock_session_cls):
        ld_data = [
            {
                "@context": "https://schema.org",
                "@type": "JobPosting",
                "title": "QA Automation Intern",
                "url": "/global/en/job/VIRT301",
                "jobLocation": {
                    "address": {
                        "addressCountry": "Sri Lanka",
                        "addressLocality": "Colombo",
                    }
                },
            }
        ]
        warm_html = f'<html><head><script type="application/ld+json">{json.dumps(ld_data)}</script></head><body></body></html>'
        warm_resp = MagicMock(status_code=200, headers={}, text=warm_html)
        bad_widgets = MagicMock(status_code=200, headers={})
        bad_widgets.json.return_value = {"unexpected": True}

        mock_session = MagicMock()
        mock_session.get.return_value = warm_resp
        mock_session.post.return_value = bad_widgets
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "QA Automation Intern (Colombo)")
        self.assertEqual(jobs[0].url, "https://www.virtusa.com/careers/job-search/global/en/job/VIRT301")

    @patch("scrapers.http_client.create_session")
    def test_warmup_403_fast_fails_blocked_without_calling_widgets(self, mock_session_cls):
        resp_403 = MagicMock(status_code=403, headers={}, text="<html><title>Access Denied</title></html>")
        mock_session = MagicMock()
        mock_session.get.return_value = resp_403
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_session.get.assert_called_once()
        mock_session.post.assert_not_called()
        self.assertEqual(scraper.last_diagnostic.status, STATUS_BLOCKED)
        self.assertEqual(scraper.last_diagnostic.http_status, 403)
        self.assertIn("ENABLE_VIRTUSA_SCRAPER=false", scraper.last_diagnostic.message)
        self.assertIn("LinkedIn, Rooster, TopJobs, XpressJobs", scraper.last_diagnostic.message)

    @patch("scrapers.http_client.create_session")
    def test_widgets_cloudflare_challenge_fast_fails_blocked(self, mock_session_cls):
        warm_resp = MagicMock(status_code=200, headers={}, text="<html><body>OK</body></html>")
        cf_resp = MagicMock(status_code=429, headers={"Cf-Mitigated": "challenge"}, text="Just a moment...")

        mock_session = MagicMock()
        mock_session.get.return_value = warm_resp
        mock_session.post.return_value = cf_resp
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_session.post.assert_called_once()
        self.assertEqual(scraper.last_diagnostic.status, STATUS_BLOCKED)

    @patch("scrapers.http_client.create_session")
    def test_detail_403_stops_further_detail_fetches_and_uses_inline_fallback(self, mock_session_cls):
        warm_resp = MagicMock(status_code=200, headers={}, text="<html><body>OK</body></html>")
        widgets_resp = MagicMock(status_code=200, headers={})
        widgets_resp.json.return_value = {
            "refineSearch": {
                "totalHits": 2,
                "data": {
                    "jobs": [
                        {
                            "title": "Graduate Software Engineer",
                            "jobSeqNo": "VIRT401",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "Fresh graduates welcome to apply.",
                        },
                        {
                            "title": "Associate Data Analyst",
                            "jobSeqNo": "VIRT402",
                            "country": "Sri Lanka",
                            "city": "Colombo",
                            "descriptionTeaser": "Entry-level analytics position.",
                        },
                    ]
                },
            }
        }
        detail_403 = MagicMock(status_code=403, headers={}, text="Access Denied")

        mock_session = MagicMock()
        mock_session.get.side_effect = [warm_resp, detail_403]
        mock_session.post.return_value = widgets_resp
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        # 1 warm-up GET + ONLY 1 detail GET; 2nd candidate falls back immediately to inline teaser
        self.assertEqual(mock_session.get.call_count, 2)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.create_session")
    def test_network_error_isolated_and_returns_empty(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session.get.side_effect = http_client.RequestException("DNS timeout")
        mock_session.post.side_effect = http_client.RequestException("DNS timeout")
        mock_session_cls.return_value = mock_session

        scraper = VirtusaScraper(enabled=True)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, STATUS_NETWORK_ERROR)


if __name__ == "__main__":
    unittest.main()
