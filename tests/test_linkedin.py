import unittest
from unittest.mock import patch, MagicMock

from scrapers import http_client
from scrapers.linkedin import LinkedInScraper
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job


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
    @patch("scrapers.http_client.create_session")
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

    @patch("scrapers.http_client.create_session")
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

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_handles_rate_limit_429_gracefully(self, mock_session_cls, _mock_sleep):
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

    @patch("scrapers.http_client.create_session")
    def test_handles_request_exception_gracefully(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = http_client.RequestException("Connection timeout")

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"])
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_scrape_early_career_filtering_and_detail_inspection(self, mock_session_cls, _mock_sleep):
        search_html = """
        <ul class="jobs-search__results-list">
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/junior-software-engineer-101?trk=a">
                        <span class="sr-only">Junior Software Engineer</span>
                    </a>
                    <div class="base-search-card__info">
                        <h3 class="base-search-card__title">Junior Software Engineer</h3>
                        <h4 class="base-search-card__subtitle">Alpha Tech</h4>
                    </div>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/entry-level-data-analyst-102?trk=b">
                        <span class="sr-only">Entry-Level Data Analyst</span>
                    </a>
                    <div class="base-search-card__info">
                        <h3 class="base-search-card__title">Entry-Level Data Analyst</h3>
                        <h4 class="base-search-card__subtitle">Beta Corp</h4>
                    </div>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/software-engineer-103?trk=c">
                        <span class="sr-only">Software Engineer</span>
                    </a>
                    <div class="base-search-card__info">
                        <h3 class="base-search-card__title">Software Engineer</h3>
                        <h4 class="base-search-card__subtitle">Gamma Systems</h4>
                    </div>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/junior-hr-coordinator-104?trk=d">
                        <span class="sr-only">Junior HR Coordinator</span>
                    </a>
                    <div class="base-search-card__info">
                        <h3 class="base-search-card__title">Junior HR Coordinator</h3>
                        <h4 class="base-search-card__subtitle">Delta HR</h4>
                    </div>
                </div>
            </li>
        </ul>
        """
        search_resp = MagicMock(status_code=200, text=search_html)
        detail_101 = MagicMock(
            status_code=200,
            text='<div class="description__text">Seniority level: Entry level. 0-2 years of experience required.</div>',
        )
        detail_102 = MagicMock(
            status_code=200,
            text='<div class="description__text">Minimum 3 years of experience required.</div>',
        )
        detail_103 = MagicMock(
            status_code=200,
            text='<div class="description__text">Build enterprise applications in Colombo.</div>',
        )

        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = [search_resp, detail_101, detail_102, detail_103]

        scraper = LinkedInScraper(location="Sri Lanka", queries=["junior software engineer"])
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Software Engineer")
        self.assertEqual(jobs[0].company, "Alpha Tech")
        self.assertEqual(jobs[0].url, "https://lk.linkedin.com/jobs/view/junior-software-engineer-101")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_default_queries_include_early_career_and_detail_error_isolated(
        self, mock_session_cls, _mock_sleep
    ):
        default_scraper = LinkedInScraper()
        self.assertTrue(any("intern" in q for q in default_scraper.queries))
        self.assertTrue(
            any(term in q for q in default_scraper.queries for term in ("junior", "associate", "graduate", "entry"))
        )

        search_html = """
        <ul class="jobs-search__results-list">
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/graduate-qa-engineer-201">Graduate QA Engineer</a>
                    <h3>Graduate QA Engineer</h3>
                    <h4>Verify Ltd</h4>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/qa-engineer-202">QA Engineer</a>
                    <h3>QA Engineer</h3>
                    <h4>Verify Ltd</h4>
                </div>
            </li>
        </ul>
        """
        search_resp = MagicMock(status_code=200, text=search_html)
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = [
            search_resp,
            http_client.RequestException("Detail timeout"),
            http_client.RequestException("Detail timeout"),
        ]

        scraper = LinkedInScraper(location="Sri Lanka", queries=["graduate qa"])
        jobs = scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Graduate QA Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_consolidated_queries_and_429_backoff_retry(self, mock_session_cls, mock_sleep):
        default_scraper = LinkedInScraper()
        # Consolidated boolean queries cut volume to <= 3 searches
        self.assertLessEqual(len(default_scraper.queries), 3)
        self.assertTrue(any(" OR " in q for q in default_scraper.queries))

        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        resp_429 = MagicMock(status_code=429, headers={"Retry-After": "15"})
        resp_ok = MagicMock(status_code=200, text=SAMPLE_HTML_RESPONSE)
        # First attempt returns 429, retry succeeds with 200
        mock_session.get.side_effect = [resp_429, resp_ok]

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"], max_retries=1)
        jobs = scraper.scrape()
        self.assertGreater(len(jobs), 0)
        self.assertEqual(scraper.last_diagnostic.status, "ok")
        mock_sleep.assert_called()
        wait_s = mock_sleep.call_args[0][0]
        self.assertGreaterEqual(wait_s, 15.0)
        self.assertLessEqual(wait_s, 17.5)

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_persistent_429_marks_rate_limited_diagnostic(self, mock_session_cls, mock_sleep):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.return_value = MagicMock(status_code=429, headers={})

        scraper = LinkedInScraper(location="Sri Lanka", queries=["software intern"], max_retries=1)
        jobs = scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, "rate_limited")
        self.assertEqual(scraper.last_diagnostic.http_status, 429)
        wait_s = mock_sleep.call_args[0][0]
        self.assertGreaterEqual(wait_s, 10.0)

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_detail_429_falls_back_immediately_to_snippets_and_tracks_diagnostics(
        self, mock_session_cls, mock_sleep
    ):
        search_html = """
        <ul class="jobs-search__results-list">
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/junior-software-engineer-301">
                        Junior Software Engineer
                    </a>
                    <h3>Junior Software Engineer</h3>
                    <h4>Alpha Tech</h4>
                    <div class="job-search-card__snippet">Entry-level role with 0-1 years of experience.</div>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/associate-qa-engineer-302">
                        Associate QA Engineer
                    </a>
                    <h3>Associate QA Engineer</h3>
                    <h4>Beta QA</h4>
                    <div class="job-search-card__snippet">Fresh graduates with 0-2 years experience welcome.</div>
                </div>
            </li>
        </ul>
        """
        search_resp = MagicMock(status_code=200, text=search_html, headers={})
        detail_429 = MagicMock(status_code=429, headers={})

        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = [search_resp, detail_429]

        scraper = LinkedInScraper(location="Sri Lanka", queries=["junior software"])
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            jobs = scraper.scrape()

        # 1 search + ONLY 1 detail request; 2nd candidate immediately uses snippet without calling detail API
        self.assertEqual(mock_session.get.call_count, 2)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Junior Software Engineer")
        self.assertEqual(jobs[1].title, "Associate QA Engineer")
        self.assertEqual(scraper.last_diagnostic.detail_429_count, 1)
        # Single isolated detail 429 with 0 search 429s logs warning without marking portal degraded
        self.assertEqual(scraper.last_diagnostic.status, "ok")
        self.assertFalse(scraper.last_diagnostic.is_degraded)
        self.assertEqual(scraper.last_diagnostic.http_status, 200)
        self.assertIn("detail_429=1", scraper.last_diagnostic.format_line())
        self.assertTrue(any("1 detail request(s)" in line for line in cm.output))
        # Updated pacing: detail_delay (4.5) + uniform(0.5, 3.0) => [5.0, 7.5]
        self.assertTrue(any(5.0 <= c.args[0] <= 7.5 for c in mock_sleep.call_args_list))

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_seen_jobs_and_seen_urls_skip_detail_fetches_while_title_matches_skip_details(
        self, mock_session_cls, mock_sleep
    ):
        import os
        import tempfile

        search_html = """
        <ul class="jobs-search__results-list">
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/software-engineering-intern-400?trk=a">
                        Software Engineering Intern
                    </a>
                    <h3>Software Engineering Intern</h3>
                    <h4>DirectMatch Co</h4>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/junior-software-engineer-401?trk=b">
                        Junior Software Engineer
                    </a>
                    <h3>Junior Software Engineer</h3>
                    <h4>SeenById Co</h4>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/associate-qa-engineer-402?trk=c">
                        Associate QA Engineer
                    </a>
                    <h3>Associate QA Engineer</h3>
                    <h4>SeenByUrl Co</h4>
                </div>
            </li>
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/graduate-backend-engineer-403?trk=d">
                        Graduate Backend Engineer
                    </a>
                    <h3>Graduate Backend Engineer</h3>
                    <h4>Fresh Co</h4>
                </div>
            </li>
        </ul>
        """
        search_resp = MagicMock(status_code=200, text=search_html, headers={})
        detail_403 = MagicMock(
            status_code=200,
            text="<main><p>Entry level role for fresh graduates (0-1 years experience).</p></main>",
            headers={},
        )
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.side_effect = [search_resp, detail_403]

        seen_id = Job.compute_job_id(
            "Junior Software Engineer",
            "SeenById Co",
            "https://lk.linkedin.com/jobs/view/junior-software-engineer-401",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            seen_file = os.path.join(tmpdir, "seenjobs.txt")
            with open(seen_file, "w", encoding="utf-8") as fh:
                fh.write(f"{seen_id}\n")

            with patch("config.settings.SEEN_JOBS_FILE", seen_file):
                scraper = LinkedInScraper(
                    location="Sri Lanka",
                    queries=["junior software"],
                    seen_urls={"https://lk.linkedin.com/jobs/view/associate-qa-engineer-402"},
                )
                jobs = scraper.scrape()

        # 1 search call + ONLY 1 detail call (403); 400 matched by title, 401 skipped via seenjobs.txt MD5, 402 skipped via seen_urls
        self.assertEqual(mock_session.get.call_count, 2)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_used, 1)
        self.assertEqual(scraper.last_diagnostic.skip_reasons.get("already_seen"), 2)
        self.assertEqual([j.title for j in jobs], ["Software Engineering Intern", "Graduate Backend Engineer"])
        self.assertTrue(any(5.0 <= c.args[0] <= 7.5 for c in mock_sleep.call_args_list))

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_zero_arg_scraper_handles_missing_seen_jobs_file(self, mock_session_cls, _mock_sleep):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.return_value = MagicMock(status_code=200, text=SAMPLE_HTML_RESPONSE, headers={})

        with patch("config.settings.SEEN_JOBS_FILE", "/nonexistent/path/seenjobs.txt"):
            scraper = LinkedInScraper()
            self.assertEqual(scraper.detail_delay, 4.5)
            jobs = scraper.scrape()

        self.assertGreater(len(jobs), 0)
        self.assertEqual(scraper.last_diagnostic.status, "ok")

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_repeated_detail_429_and_search_429_mark_rate_limited(self, mock_session_cls, _mock_sleep):
        search_html = """
        <ul class="jobs-search__results-list">
            <li>
                <div class="base-card">
                    <a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/junior-software-engineer-501">
                        Junior Software Engineer
                    </a>
                    <h3>Junior Software Engineer</h3>
                    <h4>Alpha Tech</h4>
                    <div class="job-search-card__snippet">0-1 years experience.</div>
                </div>
            </li>
        </ul>
        """
        search_ok = MagicMock(status_code=200, text=search_html, headers={})
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_session.get.return_value = search_ok

        # Defensive guard: > 1 detail 429 marks rate_limited even when 0 search queries hit 429
        scraper = LinkedInScraper(location="Sri Lanka", queries=["junior software"], seen_job_ids=set())

        def fake_detail_fetch(*args, **kwargs):
            scraper._last_detail_http_status = 429
            scraper.last_diagnostic.record_detail_429(2)
            return ""

        with patch.object(scraper, "fetch_detail_text", side_effect=fake_detail_fetch):
            scraper.scrape()

        self.assertEqual(scraper.last_diagnostic.status, "rate_limited")
        self.assertEqual(scraper.last_diagnostic.http_status, 429)
        self.assertEqual(scraper.last_diagnostic.detail_429_count, 2)

        # Search query 429 still marks rate_limited even when another query returns 200
        resp_429 = MagicMock(status_code=429, headers={})
        mock_session.get.side_effect = [resp_429, MagicMock(status_code=200, text=SAMPLE_HTML_RESPONSE, headers={})]
        search_scraper = LinkedInScraper(
            location="Sri Lanka",
            queries=["software intern", "qa intern"],
            max_retries=0,
            seen_job_ids=set(),
        )
        search_scraper.scrape()
        self.assertEqual(search_scraper.last_diagnostic.status, "rate_limited")
        self.assertEqual(search_scraper.last_diagnostic.http_status, 429)
        self.assertIn("1/2 search query(ies)", search_scraper.last_diagnostic.message)


if __name__ == "__main__":
    unittest.main()
