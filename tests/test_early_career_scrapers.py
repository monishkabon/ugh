import json
import unittest
from unittest.mock import MagicMock, patch

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from scrapers import http_client
from scrapers.codegen import CodeGenScraper
from scrapers.itpro import ITProScraper
from scrapers.ninety_nine_x import NinetyNineXScraper
from scrapers.playwright_scraper import PlaywrightScraper
from scrapers.rooster import RoosterScraper
from scrapers.smartrecruiters import SmartRecruitersScraper
from scrapers.topjobs import TopJobsScraper
from scrapers.workday import WorkdayScraper
from scrapers.wso2 import WSO2Scraper


class TestEarlyCareerScrapers(unittest.TestCase):
    @patch("scrapers.http_client.post")
    def test_rooster_early_career_and_error_isolation(self, mock_post):
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "body": {
                "data": [
                    {
                        "id": "r1",
                        "title": "Junior Software Engineer",
                        "company_name": "RoosterTech",
                        "description": "0-2 years experience.",
                    },
                    {
                        "id": "r2",
                        "title": "Entry-Level Data Analyst",
                        "company_name": "RoosterTech",
                        "description": "3+ years experience required.",
                    },
                    {
                        "id": "r3",
                        "title": "Software Engineer",
                        "company_name": "RoosterTech",
                    },
                ]
            }
        }
        mock_post.side_effect = [
            ok_resp,
            http_client.RequestException("Timeout on later query"),
            ok_resp,
            ok_resp,
            ok_resp,
            ok_resp,
        ]

        jobs = RoosterScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Software Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_early_career_with_detail_lookup(
        self, mock_session_cls, _mock_sleep
    ):
        warm_resp = MagicMock(status_code=200, headers={})
        search_resp = MagicMock(status_code=200, headers={})
        search_resp.json.return_value = {
            "jobPostings": [
                {
                    "title": "Associate Software Engineer",
                    "externalPath": "/job/Colombo/Associate-SE_1",
                    "bulletFields": ["Colombo"],
                },
                {
                    "title": "Entry-Level Data Analyst",
                    "externalPath": "/job/Colombo/Entry-DA_2",
                    "bulletFields": ["Colombo"],
                },
            ]
        }
        empty_resp = MagicMock(status_code=200, headers={})
        empty_resp.json.return_value = {"jobPostings": []}

        detail_ok = MagicMock(status_code=200, headers={})
        detail_ok.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>Fresh graduate with 0-2 years experience.</p>"}
        }
        detail_reject = MagicMock(status_code=200, headers={})
        detail_reject.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>Minimum 4 years experience required.</p>"}
        }

        lseg_session = MagicMock()
        lseg_session.get.side_effect = [warm_resp, detail_ok, detail_reject]
        lseg_session.post.side_effect = [search_resp, empty_resp, empty_resp]

        sysco_session = MagicMock()
        sysco_session.get.return_value = warm_resp
        sysco_session.post.return_value = empty_resp

        mock_session_cls.side_effect = [lseg_session, sysco_session]

        scraper = WorkdayScraper()
        # LSEG drops redundant "" query and keeps CONSOLIDATED_QUERIES
        self.assertEqual(scraper.TENANTS[0]["queries"], ["intern", "trainee", "graduate"])

        jobs = scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate Software Engineer (Colombo)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(lseg_session.get.call_count, 3)  # 1 warm-up + 2 detail fetches
        self.assertEqual(sysco_session.get.call_count, 1)  # 1 warm-up

    @patch("scrapers.http_client.get")
    def test_codegen_early_career_filtering(self, mock_get):
        list_html = """
        <html><body>
            <a href="/careers/roles/graduate-software-engineer/">Graduate Software Engineer</a>
            <a href="/careers/roles/software-engineer/">Software Engineer</a>
            <a href="/careers/roles/junior-qa/">Junior QA Engineer</a>
        </body></html>
        """
        list_resp = MagicMock(status_code=200, text=list_html)
        detail_grad = MagicMock(status_code=200, text="<main><p>0-1 years of experience.</p></main>")
        detail_unknown = MagicMock(status_code=200, text="<main><p>Join our team.</p></main>")
        detail_over = MagicMock(status_code=200, text="<main><p>3+ years experience required.</p></main>")

        mock_get.side_effect = [list_resp, detail_grad, detail_unknown, detail_over]

        jobs = CodeGenScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Graduate Software Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_wso2_early_career_filtering(self, mock_get):
        list_html = """
        <html><body>
            <a href="/careers/101"><h5>Junior Software Engineer</h5><span class="cCountry">Sri Lanka</span></a>
            <a href="/careers/102"><h5>Entry-Level DevOps Engineer</h5><span class="cCountry">Sri Lanka</span></a>
            <a href="/careers/103"><h5>Senior Software Engineer</h5><span class="cCountry">Sri Lanka</span></a>
        </body></html>
        """
        list_resp = MagicMock(status_code=200, text=list_html)
        detail_ok = MagicMock(status_code=200, text="<main><p>Fresh graduates welcome.</p></main>")
        detail_over = MagicMock(status_code=200, text="<main><p>Requires 3+ years experience.</p></main>")

        mock_get.side_effect = [list_resp, detail_ok, detail_over]

        jobs = WSO2Scraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Software Engineer (Sri Lanka)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_topjobs_early_career_with_detail_lookup(self, mock_get):
        cat1_html = """
        <table>
            <tr onclick="createAlert('1','01','1001','01','x')">
                <td><h1>TechCorp</h1><h2>Associate QA Engineer</h2></td>
            </tr>
            <tr onclick="createAlert('1','01','1002','01','x')">
                <td><h1>TechCorp</h1><h2>Software Engineer</h2></td>
            </tr>
        </table>
        """
        cat1_resp = MagicMock(status_code=200, text=cat1_html)
        detail_ok = MagicMock(status_code=200, text="<html><body><p>1-2 years experience required.</p></body></html>")
        detail_over = MagicMock(status_code=200, text="<html><body><p>3 years experience required.</p></body></html>")
        cat2_resp = MagicMock(status_code=200, text="<table></table>")

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return cat1_resp
            if "FA=HNS" in url:
                return cat2_resp
            if "jc=1001" in url:
                return detail_ok
            return detail_over

        mock_get.side_effect = fake_get

        jobs = TopJobsScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate QA Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_ninety_nine_x_early_career_and_internship_precedence(self, mock_get):
        payload = {
            "props": {
                "items": [
                    {
                        "name": "Associate Software Engineer",
                        "href": "https://99x.io/careers/ase",
                        "intro": "0-2 years experience required.",
                    },
                    {
                        "name": "Software Engineer",
                        "href": "https://99x.io/careers/se",
                        "intro": "4+ years of experience required.",
                    },
                    {
                        "name": "Trainee Software Engineer",
                        "href": "https://99x.io/careers/trainee",
                        "intro": "0-1 years experience.",
                    },
                ]
            }
        }
        html = f'<html><body><script type="application/json">{json.dumps(payload)}</script></body></html>'
        mock_get.return_value = MagicMock(status_code=200, text=html)

        jobs = NinetyNineXScraper().scrape()
        by_title = {j.title: j for j in jobs}
        self.assertEqual(set(by_title.keys()), {"Associate Software Engineer", "Trainee Software Engineer"})
        self.assertEqual(by_title["Associate Software Engineer"].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(by_title["Trainee Software Engineer"].alert_type, ALERT_TYPE_INTERNSHIP)

    @patch("scrapers.http_client.get")
    def test_itpro_early_career_with_detail_lookup(self, mock_get):
        list_html = """
        <html><body>
            <article class="job-card">
                <h2 class="jc-title">Junior Web Developer</h2>
                <span class="jc-company">WebLK</span>
                <a href="https://itpro.lk/jobs/junior-web">Apply</a>
            </article>
            <article class="job-card">
                <h2 class="jc-title">Software Engineer</h2>
                <span class="jc-company">WebLK</span>
                <a href="https://itpro.lk/jobs/se">Apply</a>
            </article>
        </body></html>
        """
        list_resp = MagicMock(status_code=200, text=list_html)
        detail_ok = MagicMock(status_code=200, text="<main><p>0-1 years experience.</p></main>")
        detail_over = MagicMock(status_code=200, text="<main><p>5 years of experience.</p></main>")
        mock_get.side_effect = [list_resp, detail_ok, detail_over]

        jobs = ITProScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Web Developer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_smartrecruiters_early_career_and_level_filtering(self, mock_get):
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = {
            "totalFound": 3,
            "content": [
                {
                    "id": "sr1",
                    "name": "Junior Data Engineer",
                    "company": {"name": "IFS"},
                    "location": {"city": "Colombo"},
                    "experienceLevel": {"label": "Entry Level"},
                },
                {
                    "id": "sr2",
                    "name": "Software Engineer",
                    "company": {"name": "IFS"},
                    "location": {"city": "Colombo"},
                    "experienceLevel": {"label": "Mid-Senior level"},
                },
                {
                    "id": "sr3",
                    "name": "Associate QA Engineer",
                    "company": {"name": "IFS"},
                    "location": {"city": "Colombo"},
                },
            ],
        }
        detail_sr1 = MagicMock(status_code=200)
        detail_sr1.json.return_value = {
            "jobAd": {"sections": {"qualifications": {"text": "<p>0-2 years experience</p>"}}}
        }
        detail_sr3 = MagicMock(status_code=200)
        detail_sr3.json.return_value = {
            "jobAd": {"sections": {"qualifications": {"text": "<p>Requires 3+ years experience</p>"}}}
        }
        mock_get.side_effect = [list_resp, detail_sr1, detail_sr3]

        jobs = SmartRecruitersScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Data Engineer (Colombo)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("playwright.sync_api.sync_playwright")
    def test_playwright_scraper_early_career_filtering(self, mock_sync_pw):
        pw_cm = MagicMock()
        mock_sync_pw.return_value = pw_cm
        pw = pw_cm.__enter__.return_value
        browser = pw.chromium.launch.return_value
        context = browser.new_context.return_value
        page = context.new_page.return_value

        link_ok = MagicMock()
        link_ok.inner_text.return_value = "Graduate Software Engineer"
        link_ok.get_attribute.return_value = "/careers/grad-se"

        link_over = MagicMock()
        link_over.inner_text.return_value = "Junior QA Engineer"
        link_over.get_attribute.return_value = "/careers/jr-qa"

        link_unknown = MagicMock()
        link_unknown.inner_text.return_value = "Software Engineer"
        link_unknown.get_attribute.return_value = "/careers/se"

        page.query_selector_all.return_value = [link_ok, link_over, link_unknown]
        page.inner_text.side_effect = [
            "Virtusa Careers",
            "0-1 years experience required for graduates.",
            "3+ years experience required.",
            "Build software platforms.",
        ]

        scraper = PlaywrightScraper(
            target_sites=[{"name": "ExamplePortal", "url": "https://example.com/careers"}]
        )
        jobs = scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Graduate Software Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_topjobs_prioritizes_explicit_early_career_past_twenty_candidates(self, mock_get):
        rows = []
        for idx in range(1, 22):
            rows.append(
                f"""
                <tr onclick="createAlert('1','01','10{idx:02d}','01','x')">
                    <td><h1>Corp{idx}</h1><h2>Software Engineer {idx}</h2></td>
                </tr>
                """
            )
        # 22nd candidate has explicit early-career title signal
        rows.append(
            """
            <tr onclick="createAlert('1','01','9999','01','x')">
                <td><h1>TargetCorp</h1><h2>Associate Software Engineer</h2></td>
            </tr>
            """
        )
        cat1_html = f"<table>{''.join(rows)}</table>"
        empty_html = "<table></table>"

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=cat1_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=empty_html)
            if "jc=9999" in url:
                return MagicMock(
                    status_code=200,
                    text=(
                        "<html><body>"
                        "<p>Seems you have change your Email address! Do you wish to update your email address in topjobs profile? Yes No</p>"
                        "<p>0-1 years experience required.</p>"
                        "</body></html>"
                    ),
                )
            return MagicMock(
                status_code=200,
                text="<html><body><p>5+ years experience required.</p></body></html>",
            )

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper()
        scraper.max_detail_fetches = 5
        jobs = scraper.scrape()
        self.assertEqual([j.title for j in jobs], ["Associate Software Engineer"])
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertGreaterEqual(scraper.last_diagnostic.detail_fetches_skipped_cap, 1)

    @patch("scrapers.http_client.get")
    def test_topjobs_strips_profile_modal_boilerplate(self, mock_get):
        raw_html = (
            "<html><body>"
            "<div>× Seems you have change your Email address! Do you wish to update your email address in topjobs profile? Yes No</div>"
            "<p>Actual job description: 0-2 years of Python experience.</p>"
            "</body></html>"
        )
        cleaned = TopJobsScraper._clean_detail_text(raw_html)
        self.assertNotIn("Seems you have change your Email address", cleaned)
        self.assertIn("0-2 years of Python experience", cleaned)

    @patch("scrapers.workday.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_429_retry_and_rate_limited_status(self, mock_session_cls, mock_sleep):
        warm_resp = MagicMock(status_code=200, headers={})
        resp_429 = MagicMock(status_code=429, headers={"Retry-After": "12"})
        resp_429.raise_for_status.side_effect = http_client.HTTPError("429 Too Many Requests", response=resp_429)

        mock_session = MagicMock()
        mock_session.get.return_value = warm_resp
        mock_session.post.return_value = resp_429
        mock_session_cls.return_value = mock_session

        scraper = WorkdayScraper(max_retries=2)
        jobs = scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, "rate_limited")
        self.assertEqual(scraper.last_diagnostic.http_status, 429)
        # Retry-After=12 (+ small jitter) honored on 429 backoff
        sleep_calls = [call.args[0] for call in mock_sleep.call_args_list]
        self.assertTrue(any(12.0 <= wait <= 14.0 for wait in sleep_calls))

    @patch("time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_warmup_headers_and_warmup_429_fallback_to_post_200(
        self, mock_session_cls, _mock_sleep
    ):
        cf_warm_resp = MagicMock(status_code=429, headers={"Cf-Mitigated": "challenge"})
        sysco_warm_resp = MagicMock(status_code=200, headers={})

        lseg_search_resp = MagicMock(status_code=200, headers={})
        lseg_search_resp.json.return_value = {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Software Engineering Intern",
                    "externalPath": "/job/Colombo/SE-Intern_1",
                    "bulletFields": ["Colombo"],
                }
            ],
        }
        empty_resp = MagicMock(status_code=200, headers={})
        empty_resp.json.return_value = {"total": 0, "jobPostings": []}

        lseg_session = MagicMock()
        lseg_session.get.return_value = cf_warm_resp
        lseg_session.post.side_effect = [lseg_search_resp, empty_resp, empty_resp]

        sysco_session = MagicMock()
        sysco_session.get.return_value = sysco_warm_resp
        sysco_session.post.return_value = empty_resp

        mock_session_cls.side_effect = [lseg_session, sysco_session]

        scraper = WorkdayScraper()
        jobs = scraper.scrape()

        # Sessions created with empty headers so curl_cffi emits native Chrome HTML navigation headers
        self.assertEqual(mock_session_cls.call_count, 2)
        for call in mock_session_cls.call_args_list:
            init_headers = call.kwargs.get("headers", {})
            self.assertEqual(init_headers, {})
            self.assertNotIn("Accept", init_headers)
            self.assertNotIn("Content-Type", init_headers)
            self.assertNotIn("Referer", init_headers)

        # Warm-up GET omits API headers
        lseg_warm_kwargs = lseg_session.get.call_args.kwargs
        self.assertNotIn("headers", lseg_warm_kwargs)

        # POST API call still runs despite warm-up 429 and sends JSON + Referer headers
        self.assertEqual(lseg_session.post.call_count, 3)
        post_headers = lseg_session.post.call_args_list[0].kwargs["headers"]
        self.assertEqual(post_headers["Accept"], "application/json")
        self.assertEqual(post_headers["Content-Type"], "application/json")
        self.assertEqual(post_headers["Referer"], "https://lseg.wd3.myworkdayjobs.com/Careers")

        # LSEG job collected and portal stays healthy (not marked rate_limited)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Software Engineering Intern (Colombo)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(scraper.last_diagnostic.status, "ok")
        self.assertEqual(scraper.last_diagnostic.http_status, 200)

    @patch("time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_cloudflare_challenge_posts_and_marks_rate_limited_when_post_429(
        self, mock_session_cls, mock_sleep
    ):
        cf_warm_resp = MagicMock(status_code=429, headers={"Cf-Mitigated": "challenge"})
        cf_post_resp = MagicMock(status_code=429, headers={"Cf-Mitigated": "challenge"})
        cf_post_resp.raise_for_status.side_effect = http_client.HTTPError(
            "429 Too Many Requests", response=cf_post_resp
        )
        sysco_warm_resp = MagicMock(status_code=200, headers={})

        sysco_search_resp = MagicMock(status_code=200, headers={})
        sysco_search_resp.json.return_value = {
            "total": 2,
            "jobPostings": [
                {
                    "title": "Associate Software Engineer",
                    "externalPath": "/job/Colombo/Assoc-SE_1",
                    "bulletFields": ["Colombo"],
                },
                {
                    "title": "Junior QA Engineer",
                    "externalPath": "/job/Colombo/Jr-QA_2",
                    "bulletFields": ["Colombo"],
                },
            ],
        }
        detail_429 = MagicMock(status_code=429, headers={"Retry-After": "6"})
        detail_ok = MagicMock(status_code=200, headers={})
        detail_ok.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>0-2 years experience required.</p>"}
        }
        detail_reject = MagicMock(status_code=200, headers={})
        detail_reject.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>Requires 4+ years experience.</p>"}
        }

        lseg_session = MagicMock()
        lseg_session.get.return_value = cf_warm_resp
        lseg_session.post.return_value = cf_post_resp

        sysco_session = MagicMock()
        sysco_session.get.side_effect = [sysco_warm_resp, detail_429, detail_ok, detail_reject]
        sysco_session.post.return_value = sysco_search_resp

        mock_session_cls.side_effect = [lseg_session, sysco_session]

        scraper = WorkdayScraper()
        jobs = scraper.scrape()

        # LSEG still attempted POST after warm-up 429, stopped after POST 429 challenge; Sysco succeeded
        lseg_session.post.assert_called_once()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate Software Engineer (Colombo)")
        self.assertEqual(scraper.last_diagnostic.status, "rate_limited")
        self.assertEqual(scraper.last_diagnostic.http_status, 429)
        self.assertEqual(scraper.last_diagnostic.detail_429_count, 1)
        # BaseScraper retried detail 429 honoring Retry-After=6 and Workday slept between detail calls
        sleep_calls = [c.args[0] for c in mock_sleep.call_args_list]
        self.assertTrue(any(6.0 <= s <= 7.5 for s in sleep_calls))
        self.assertTrue(any(1.5 <= s <= 2.5 for s in sleep_calls))

    @patch("time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_post_403_marks_blocked_and_preserves_sibling_tenant(
        self, mock_session_cls, _mock_sleep
    ):
        lseg_warm_resp = MagicMock(status_code=403, headers={})
        lseg_post_403 = MagicMock(status_code=403, headers={})
        lseg_post_403.raise_for_status.side_effect = http_client.HTTPError(
            "403 Forbidden", response=lseg_post_403
        )

        sysco_warm_resp = MagicMock(status_code=200, headers={})
        sysco_search_resp = MagicMock(status_code=200, headers={})
        sysco_search_resp.json.return_value = {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Software Engineering Intern",
                    "externalPath": "/job/Colombo/SE-Intern_9",
                    "bulletFields": ["Colombo"],
                }
            ],
        }

        lseg_session = MagicMock()
        lseg_session.get.return_value = lseg_warm_resp
        lseg_session.post.return_value = lseg_post_403

        sysco_session = MagicMock()
        sysco_session.get.return_value = sysco_warm_resp
        sysco_session.post.return_value = sysco_search_resp

        mock_session_cls.side_effect = [lseg_session, sysco_session]

        scraper = WorkdayScraper()
        jobs = scraper.scrape()

        lseg_session.post.assert_called_once()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "Sysco LABS")
        self.assertEqual(scraper.last_diagnostic.status, "blocked")
        self.assertEqual(scraper.last_diagnostic.http_status, 403)
        self.assertIn("LSEG", scraper.last_diagnostic.message)
        self.assertIn("403", scraper.last_diagnostic.message)

    @patch("scrapers.http_client.get")
    def test_codegen_empty_confirmed_and_layout_mismatch(self, mock_get):
        empty_html = "<html><body><h3>Featured Roles</h3><p>No roles match your search.</p></body></html>"
        mock_get.return_value = MagicMock(status_code=200, text=empty_html)
        scraper = CodeGenScraper()
        self.assertEqual(scraper.scrape(), [])
        self.assertEqual(scraper.last_diagnostic.status, "empty_confirmed")

        drift_html = "<html><body><h1>Welcome</h1><p>Something changed.</p></body></html>"
        mock_get.return_value = MagicMock(status_code=200, text=drift_html)
        self.assertEqual(scraper.scrape(), [])
        self.assertEqual(scraper.last_diagnostic.status, "layout_mismatch")

    @patch("playwright.sync_api.sync_playwright")
    def test_playwright_detects_403_blocked_status(self, mock_sync_pw):
        pw_cm = MagicMock()
        mock_sync_pw.return_value = pw_cm
        pw = pw_cm.__enter__.return_value
        browser = pw.chromium.launch.return_value
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.goto.return_value = MagicMock(status=403)
        page.query_selector_all.return_value = []
        page.inner_text.return_value = "Access Denied"

        scraper = PlaywrightScraper(
            target_sites=[{"name": "ExamplePortal", "url": "https://example.com/careers"}]
        )
        jobs = scraper.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, "blocked")
        self.assertEqual(scraper.last_diagnostic.http_status, 403)

    @patch("playwright.sync_api.sync_playwright")
    def test_playwright_default_empty_target_sites_skips_launch(self, mock_sync_pw):
        scraper = PlaywrightScraper()
        self.assertEqual(scraper.target_sites, [])
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        mock_sync_pw.assert_not_called()
        self.assertEqual(scraper.last_diagnostic.status, "empty_confirmed")
        self.assertFalse(scraper.last_diagnostic.is_degraded)

    @patch("playwright.sync_api.sync_playwright")
    def test_playwright_native_ua_and_preserves_css_fonts_images(self, mock_sync_pw):
        from config.settings import DEFAULT_HEADERS

        self.assertNotIn("User-Agent", DEFAULT_HEADERS)
        self.assertFalse(any(k.lower().startswith("sec-ch-ua") for k in DEFAULT_HEADERS))

        pw_cm = MagicMock()
        mock_sync_pw.return_value = pw_cm
        pw = pw_cm.__enter__.return_value
        browser = pw.chromium.launch.return_value
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.goto.return_value = MagicMock(status=200, headers={})
        page.query_selector_all.return_value = []
        page.inner_text.return_value = ""

        scraper = PlaywrightScraper(
            target_sites=[{"name": "TestPortal", "url": "https://example.com/careers"}]
        )
        scraper.scrape()

        # Must not spoof a hardcoded User-Agent in new_context
        ctx_kwargs = browser.new_context.call_args.kwargs
        self.assertNotIn("user_agent", ctx_kwargs)

        # CSS, font, and image assets are preserved; media/trackers are blocked
        self.assertFalse(PlaywrightScraper._should_block_resource("https://example.com/app.css"))
        self.assertFalse(PlaywrightScraper._should_block_resource("https://example.com/font.woff2"))
        self.assertFalse(PlaywrightScraper._should_block_resource("https://example.com/font.ttf"))
        self.assertFalse(PlaywrightScraper._should_block_resource("https://example.com/logo.png"))
        self.assertTrue(PlaywrightScraper._should_block_resource("https://example.com/intro.mp4"))
        self.assertTrue(PlaywrightScraper._should_block_resource("https://www.google-analytics.com/g/collect"))


if __name__ == "__main__":
    unittest.main()
