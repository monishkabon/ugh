import json
import unittest
from unittest.mock import MagicMock, patch
import requests

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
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
    @patch("requests.post")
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
            requests.RequestException("Timeout on later query"),
            ok_resp,
            ok_resp,
            ok_resp,
            ok_resp,
        ]

        jobs = RoosterScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Junior Software Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("requests.get")
    @patch("requests.post")
    def test_workday_early_career_with_detail_lookup(self, mock_post, mock_get):
        search_resp = MagicMock(status_code=200)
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
        empty_resp = MagicMock(status_code=200)
        empty_resp.json.return_value = {"jobPostings": []}
        mock_post.side_effect = [search_resp] + [empty_resp] * 20

        detail_ok = MagicMock(status_code=200)
        detail_ok.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>Fresh graduate with 0-2 years experience.</p>"}
        }
        detail_reject = MagicMock(status_code=200)
        detail_reject.json.return_value = {
            "jobPostingInfo": {"jobDescription": "<p>Minimum 4 years experience required.</p>"}
        }
        mock_get.side_effect = [detail_ok, detail_reject]

        jobs = WorkdayScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate Software Engineer (Colombo)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("requests.get")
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

    @patch("requests.get")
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

    @patch("requests.get")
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

        mock_get.side_effect = [cat1_resp, detail_ok, detail_over, cat2_resp]

        jobs = TopJobsScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate QA Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("requests.get")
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

    @patch("requests.get")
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

    @patch("requests.get")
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

        jobs = PlaywrightScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Graduate Software Engineer")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)


if __name__ == "__main__":
    unittest.main()
