import json
import unittest
from unittest.mock import MagicMock, patch

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from scrapers import http_client
from scrapers.ascentic import AscenticScraper
from scrapers.cargills import CargillsScraper
from scrapers.codimite import CodimiteScraper
from scrapers.dialog import DialogScraper
from scrapers.hnb import HnbScraper
from scrapers.mitesp import MitespScraper
from scrapers.ninety_nine_x import NinetyNineXScraper
from scrapers.octave import OctaveScraper
from scrapers.singer import SingerScraper
from scrapers.smartrecruiters import SmartRecruitersScraper


class TestMitespScraper(unittest.TestCase):
    """Test suite for MitespScraper (Manatal REST API and HTML fallback)."""

    def setUp(self):
        self.scraper = MitespScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_rest_api_pagination_and_classification(self, mock_get):
        page1 = MagicMock(status_code=200)
        page1.json.return_value = {
            "count": 3,
            "next": "https://www.careers-page.com/api/v1.0/c/mitesp/jobs/?page=2&page_size=50",
            "results": [
                {
                    "hash": "8XR6W55R",
                    "position_name": "Intern - Cyber Security",
                    "description": "<p>Assist security engineers.</p>",
                },
                {
                    "hash": "5W73583R",
                    "position_name": "Associate Software Engineer",
                    "description": "<p>Up to 1 year of experience in software development.</p>",
                },
            ],
        }
        page2 = MagicMock(status_code=200)
        page2.json.return_value = {
            "count": 3,
            "next": None,
            "results": [
                {
                    "hash": "99999999",
                    "position_name": "Junior Network Engineer",
                    "description": "<p>Minimum 3 years experience required.</p>",
                },
                {
                    "hash": "88888888",
                    "position_name": "Head of Supply Chain",
                    "description": "<p>10 years experience.</p>",
                },
            ],
        }
        mock_get.side_effect = [page1, page2]

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Intern - Cyber Security")
        self.assertEqual(jobs[0].company, "Millennium IT ESP")
        self.assertEqual(jobs[0].url, "https://www.careers-page.com/mitesp/job/8XR6W55R")
        self.assertEqual(jobs[0].source, "Millennium IT ESP")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Associate Software Engineer")
        self.assertEqual(jobs[1].url, "https://www.careers-page.com/mitesp/job/5W73583R")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_rest_api_empty(self, mock_get):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"count": 0, "next": None, "results": []}
        mock_get.return_value = resp

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.get")
    def test_scrape_html_fallback_with_detail_page(self, mock_get):
        api_resp = MagicMock(status_code=404)
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <ul class="list-unstyled">
                    <li class="media">
                        <div class="media-body">
                            <a href="/mitesp/job/SOC123"><h5>Intern - Cyber Security (SOC)</h5></a>
                        </div>
                    </li>
                    <li class="media">
                        <div class="media-body">
                            <a href="/mitesp/job/JQA456"><h5>Junior QA Engineer</h5></a>
                        </div>
                    </li>
                    <li class="media">
                        <div class="media-body">
                            <a href="/mitesp/job/DIR789"><h5>Director - Managed Services</h5></a>
                        </div>
                    </li>
                </ul>
            </body></html>
            """,
        )
        detail_resp = MagicMock(
            status_code=200,
            text="<main><p>0-1 years of experience in QA testing.</p></main>",
        )
        mock_get.side_effect = [api_resp, html_resp, detail_resp]

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Intern - Cyber Security (SOC)")
        self.assertEqual(jobs[0].url, "https://www.careers-page.com/mitesp/job/SOC123")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Junior QA Engineer")
        self.assertEqual(jobs[1].url, "https://www.careers-page.com/mitesp/job/JQA456")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Connection timed out")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestSingerScraper(unittest.TestCase):
    """Test suite for SingerScraper."""

    def setUp(self):
        self.scraper = SingerScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_vacancies_and_classification(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <section id="vacancies">
                    <ul class="vacancies__list">
                        <li class="vacancy" data-department="IT" data-type="Permanent">
                            <h3 class="vacancy__title">IT Intern</h3>
                            <a href="https://star.ai.singersl.lk/apply/IT-INTERN-1">Apply</a>
                        </li>
                        <li class="vacancy" data-department="Sales" data-type="Internship">
                            <h3 class="vacancy__title">Retail Quest Internship</h3>
                            <a href="https://star.ai.singersl.lk/apply/RETAIL-INTERN-2">Apply</a>
                        </li>
                        <li class="vacancy" data-department="IT" data-type="Internship">
                            <h3 class="vacancy__title">Data Analyst</h3>
                            <a href="https://star.ai.singersl.lk/apply/DATA-ANALYST-3">Apply</a>
                        </li>
                        <li class="vacancy" data-department="IT" data-type="Permanent">
                            <h3 class="vacancy__title">Junior Software Engineer</h3>
                            <p class="vacancy__summary">Build internal enterprise tools.</p>
                            <div class="vacancy__detail">0-1 years experience required.</div>
                            <a href="https://star.ai.singersl.lk/apply/JR-SE-4">Apply</a>
                        </li>
                        <li class="vacancy" data-department="IT" data-type="Permanent">
                            <h3 class="vacancy__title">Associate DevOps Engineer</h3>
                            <div class="vacancy__detail">Minimum 4 years experience required.</div>
                            <a href="https://star.ai.singersl.lk/apply/ASSOC-DEVOPS-5">Apply</a>
                        </li>
                    </ul>
                </section>
            </body></html>
            """,
        )
        mock_get.return_value = html_resp

        jobs = self.scraper.scrape()
        by_title = {j.title: j for j in jobs}

        self.assertEqual(set(by_title.keys()), {"IT Intern", "Data Analyst", "Junior Software Engineer"})
        self.assertEqual(by_title["IT Intern"].company, "Singer Sri Lanka")
        self.assertEqual(by_title["IT Intern"].source, "Singer Sri Lanka")
        self.assertEqual(by_title["IT Intern"].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(by_title["Data Analyst"].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(by_title["Junior Software Engineer"].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_detail_fallback_when_inline_missing(self, mock_get):
        list_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <li class="vacancy" data-department="IT" data-type="Permanent">
                    <h3 class="vacancy__title">Associate QA Engineer</h3>
                    <a href="/apply/ASSOC-QA-1">Apply</a>
                </li>
            </body></html>
            """,
        )
        detail_resp = MagicMock(
            status_code=200,
            text="<main><p>Fresh graduates with 0-2 years experience welcome.</p></main>",
        )
        mock_get.side_effect = [list_resp, detail_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Associate QA Engineer")
        self.assertEqual(jobs[0].url, "https://star.ai.singersl.lk/apply/ASSOC-QA-1")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("DNS error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestCargillsScraper(unittest.TestCase):
    """Test suite for CargillsScraper (PeoplesHR API)."""

    def setUp(self):
        self.scraper = CargillsScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_api_with_vacancies(self, mock_get):
        api_resp = MagicMock(status_code=200)
        api_resp.json.return_value = {
            "Status": {"IsSuccessfull": True, "Message": None},
            "Vacancys": [
                {
                    "AdvId": 101,
                    "Vacancy": "IT Intern",
                    "BizUnit": "Cargills (Ceylon) PLC",
                    "AdvertismentDesc": "Assist the IT support team.",
                },
                {
                    "AdvId": 102,
                    "Vacancy": "Junior Software Engineer",
                    "BizUnit": "",
                    "AdvertismentDesc": "<p>0-1 years experience in Python.</p>",
                },
                {
                    "AdvId": 103,
                    "Vacancy": "Associate Data Analyst",
                    "BizUnit": "Cargills Retail",
                    "AdvertismentDesc": "<p>Minimum 3 years experience required.</p>",
                },
                {
                    "AdvId": 104,
                    "Vacancy": "Store Manager",
                    "BizUnit": "Cargills Food City",
                    "AdvertismentDesc": "5 years retail management.",
                },
            ],
        }
        mock_session = MagicMock()
        mock_session.get.side_effect = [MagicMock(status_code=200), api_resp]
        with patch("scrapers.http_client.create_session", return_value=mock_session):
            jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "IT Intern")
        self.assertEqual(jobs[0].company, "Cargills (Ceylon) PLC")
        self.assertEqual(
            jobs[0].url,
            "https://careerscargills.peopleshr.com/Advertisements/ViewAdvertisementDetails/101",
        )
        self.assertEqual(jobs[0].source, "Cargills")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Junior Software Engineer")
        self.assertEqual(jobs[1].company, "Cargills Ceylon")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.create_session")
    def test_scrape_api_empty_vacancies(self, mock_session_cls):
        api_resp = MagicMock(status_code=200)
        api_resp.json.return_value = {
            "Status": {"IsSuccessfull": False, "Message": None},
            "Vacancys": [],
            "JobTypes": [{"JobTypeName": "PERMANENT"}],
        }
        mock_session = MagicMock()
        mock_session.get.side_effect = [MagicMock(status_code=200), api_resp]
        mock_session_cls.return_value = mock_session

        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])

    @patch("scrapers.http_client.create_session")
    def test_scrape_handles_network_error(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session.get.side_effect = http_client.RequestException("Timeout")
        mock_session_cls.return_value = mock_session
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestOctaveScraper(unittest.TestCase):
    """Test suite for OctaveScraper."""

    def setUp(self):
        self.scraper = OctaveScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_career_cards_and_detail_lookup(self, mock_get):
        list_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <div class="career">
                    <div class="top">
                        <div class="desig">Data Scientist Intern</div>
                    </div>
                    <div class="btn-wrap">
                        <a class="site-btn" href="https://careers.keells.com/job-invite/13301/">Explore More</a>
                    </div>
                </div>
                <div class="career">
                    <div class="top">
                        <div class="desig">Junior Data Engineer</div>
                    </div>
                    <div class="btn-wrap">
                        <a class="site-btn" href="https://careers.keells.com/job-invite/13302/">Explore More</a>
                    </div>
                </div>
                <div class="career">
                    <div class="top">
                        <div class="desig">Associate AI Engineer</div>
                    </div>
                    <div class="btn-wrap">
                        <a class="site-btn" href="https://careers.keells.com/job-invite/13303/">Explore More</a>
                    </div>
                </div>
                <div class="career">
                    <div class="top">
                        <div class="desig">Data Scientist</div>
                    </div>
                    <div class="btn-wrap">
                        <a class="site-btn" href="https://careers.keells.com/job-invite/13308/">Explore More</a>
                    </div>
                </div>
            </body></html>
            """,
        )
        detail_ok = MagicMock(
            status_code=200,
            text="<main><p>Suitable for recent graduates with 0-2 years of experience.</p></main>",
        )
        detail_over = MagicMock(
            status_code=200,
            text="<main><p>Requires at least 3 years of experience.</p></main>",
        )
        mock_get.side_effect = [list_resp, detail_ok, detail_over]

        jobs = self.scraper.scrape()

        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Data Scientist Intern")
        self.assertEqual(jobs[0].company, "OCTAVE")
        self.assertEqual(jobs[0].source, "OCTAVE")
        self.assertEqual(jobs[0].url, "https://careers.keells.com/job-invite/13301/")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Junior Data Engineer")
        self.assertEqual(jobs[1].url, "https://careers.keells.com/job-invite/13302/")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Connection reset")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestCodimiteScraper(unittest.TestCase):
    """Test suite for CodimiteScraper (BambooHR API and HTML fallback)."""

    def setUp(self):
        self.scraper = CodimiteScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_bamboohr_api_and_detail_lookup(self, mock_get):
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = {
            "meta": {"totalCount": 4},
            "result": [
                {
                    "id": "26",
                    "jobOpeningName": "Intern - Business Analyst ",
                    "departmentLabel": "Product & Delivery",
                },
                {
                    "id": "43",
                    "jobOpeningName": "Intern/ Trainee SE ",
                    "departmentLabel": "Engineering",
                },
                {
                    "id": "98",
                    "jobOpeningName": "Associate Software Engineer",
                    "departmentLabel": "Engineering",
                },
                {
                    "id": "129",
                    "jobOpeningName": "Associate Data Analyst (6 Month Contract) ",
                    "departmentLabel": "Data Science & AI",
                },
                {
                    "id": "120",
                    "jobOpeningName": "Business Development Executive",
                    "departmentLabel": "Marketing",
                },
            ],
        }
        detail_se = MagicMock(status_code=200)
        detail_se.json.return_value = {
            "result": {
                "jobOpening": {
                    "description": "<p>Software Engineering internship working with Python and React.</p>"
                }
            }
        }
        detail_ok = MagicMock(status_code=200)
        detail_ok.json.return_value = {
            "result": {
                "jobOpening": {
                    "description": "<p>Minimum 2 years of coding experience.</p>"
                }
            }
        }
        detail_over = MagicMock(status_code=200)
        detail_over.json.return_value = {
            "result": {
                "jobOpening": {
                    "description": "<p>Requires 3-5 years of analytics experience.</p>"
                }
            }
        }
        mock_get.side_effect = [list_resp, detail_se, detail_ok, detail_over]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 3)
        self.assertEqual(jobs[0].title, "Intern - Business Analyst")
        self.assertEqual(jobs[0].company, "Codimite")
        self.assertEqual(jobs[0].url, "https://codimitepvt.bamboohr.com/careers/26")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Intern/ Trainee SE")
        self.assertEqual(jobs[1].url, "https://codimitepvt.bamboohr.com/careers/43")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[2].title, "Associate Software Engineer")
        self.assertEqual(jobs[2].url, "https://codimitepvt.bamboohr.com/careers/98")
        self.assertEqual(jobs[2].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_html_fallback_openings_section(self, mock_get):
        api_resp = MagicMock(status_code=503)
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <section id="openings-section">
                    <div class="job-cards">
                        <h3 class="job-title">Intern - Business Analyst</h3>
                        <a href="https://codimitepvt.bamboohr.com/careers/26">Apply Now</a>
                    </div>
                    <div class="job-cards">
                        <h3 class="job-title">Junior QA Engineer</h3>
                        <a href="https://codimitepvt.bamboohr.com/careers/150">Apply Now</a>
                    </div>
                </section>
            </body></html>
            """,
        )
        detail_resp = MagicMock(
            status_code=200,
            text="<main><p>0-1 years of QA experience required.</p></main>",
        )
        mock_get.side_effect = [api_resp, html_resp, detail_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Intern - Business Analyst")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Junior QA Engineer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Timeout")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestDialogScraper(unittest.TestCase):
    """Test suite for DialogScraper (MiHCM Career Portal)."""

    def setUp(self):
        self.scraper = DialogScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_jobs_and_inline_details(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <div class="hcm-jpp-job" data-rrf-code="5231">
                    <div class="hcm-jpp-name"><span>Software Engineering Intern</span></div>
                    <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                    <input id="hcm-jpp-description" type="hidden" value="&lt;p&gt;Assist engineering team.&lt;/p&gt;" />
                </div>
                <div class="hcm-jpp-job" data-rrf-code="5286">
                    <div class="hcm-jpp-name"><span>Intern - Brand Management</span></div>
                    <div class="hcm-jpp-company">Interns</div>
                    <input id="hcm-jpp-description" type="hidden" value="&lt;p&gt;Marketing internship.&lt;/p&gt;" />
                </div>
                <div class="hcm-jpp-job" data-rrf-code="6001">
                    <div class="hcm-jpp-name"><span>Associate Data Analyst</span></div>
                    <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                    <input id="hcm-jpp-description" type="hidden" value="&lt;p&gt;0-2 years of experience required.&lt;/p&gt;" />
                </div>
                <div class="hcm-jpp-job" data-rrf-code="6002">
                    <div class="hcm-jpp-name"><span>Junior DevOps Engineer</span></div>
                    <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                    <input id="hcm-jpp-description" type="hidden" value="&lt;p&gt;Minimum 4 years experience required.&lt;/p&gt;" />
                </div>
                <div class="hcm-jpp-job" data-rrf-code="6003">
                    <div class="hcm-jpp-name"><span>Senior Lead ML Engineer</span></div>
                    <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                    <input id="hcm-jpp-description" type="hidden" value="&lt;p&gt;8 years experience.&lt;/p&gt;" />
                </div>
            </body></html>
            """,
        )
        mock_get.return_value = html_resp

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].company, "Dialog Axiata PLC")
        self.assertEqual(
            jobs[0].url,
            "https://hcmcloud.dialog.lk/CareerPortal/Advert?id=5231&schema=bEopnWmcv9llMiBG3zygOw%3D%3D",
        )
        self.assertEqual(jobs[0].source, "Dialog Axiata")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Associate Data Analyst")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_normalizes_interns_company_label(self, mock_get):
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <div class="hcm-jpp-job" data-rrf-code="5277">
                    <div class="hcm-jpp-name"><span>Software Engineering Intern</span></div>
                    <div class="hcm-jpp-company">Interns</div>
                </div>
            </body></html>
            """,
        )
        mock_get.return_value = html_resp

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "Dialog Axiata PLC")

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("SSL error")
        jobs = self.scraper.scrape()
        self.assertEqual(jobs, [])


class TestSmartRecruitersLocationFilter(unittest.TestCase):
    """Test suite verifying IFS SmartRecruiters filters to Sri Lanka or remote."""

    @patch("scrapers.http_client.get")
    def test_filters_non_lanka_non_remote_and_includes_igt1_and_remote(self, mock_get):
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "totalFound": 4,
            "content": [
                {
                    "id": "uk1",
                    "name": "Software Engineering Intern",
                    "company": {"name": "IFS"},
                    "location": {
                        "city": "Staines-upon-Thames",
                        "country": "gb",
                        "remote": False,
                        "fullLocation": "Staines-upon-Thames, England, United Kingdom",
                    },
                },
                {
                    "id": "lk1",
                    "name": "Software Engineering Intern (IGT1)",
                    "company": {"name": "IFS"},
                    "location": {
                        "city": "Port City",
                        "region": "Western Province",
                        "country": "lk",
                        "remote": False,
                        "fullLocation": "Port City, Western Province, Sri Lanka",
                    },
                },
                {
                    "id": "rem1",
                    "name": "Junior Data Analyst",
                    "company": {"name": "IFS"},
                    "location": {
                        "city": "",
                        "country": "us",
                        "remote": True,
                        "fullLocation": "United States",
                    },
                    "experienceLevel": {"label": "Entry Level"},
                },
                {
                    "id": "de1",
                    "name": "Junior Software Engineer",
                    "company": {"name": "IFS"},
                    "location": {
                        "city": "Munich",
                        "country": "de",
                        "remote": False,
                        "fullLocation": "Munich, Germany",
                    },
                    "experienceLevel": {"label": "Entry Level"},
                },
            ],
        }
        detail_rem1 = MagicMock(status_code=200)
        detail_rem1.json.return_value = {
            "jobAd": {"sections": {"qualifications": {"text": "<p>0-1 years experience.</p>"}}}
        }
        mock_get.side_effect = [resp, detail_rem1]

        jobs = SmartRecruitersScraper().scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern (IGT1) (Port City)")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Junior Data Analyst (Remote)")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)


class TestAscenticScraper(unittest.TestCase):
    """Test suite for AscenticScraper (Teamtailor JSON feed and HTML fallback)."""

    def setUp(self):
        self.scraper = AscenticScraper()

    @patch("scrapers.http_client.get")
    def test_scrape_json_feed_and_classification(self, mock_get):
        feed_resp = MagicMock(status_code=200)
        feed_resp.json.return_value = {
            "version": "https://jsonfeed.org/version/1.1",
            "items": [
                {
                    "title": "Software Engineering Intern",
                    "url": "https://career.ascentic.se/jobs/101-sw-intern",
                    "content_html": "<p>Join our Colombo engineering team.</p>",
                },
                {
                    "title": "Junior QA Engineer",
                    "url": "https://career.ascentic.se/jobs/102-jr-qa",
                    "content_html": "<p>0-1 years of experience in testing.</p>",
                },
                {
                    "title": "Associate Software Engineer",
                    "url": "https://career.ascentic.se/jobs/103-assoc-se",
                    "content_html": "<p>Requires 4+ years experience.</p>",
                },
                {
                    "title": "Talent Pool - Data Science (AI/ML)",
                    "url": "https://career.ascentic.se/jobs/104-talent-pool",
                    "content_html": "<p>Share your CV to join our talent pool.</p>",
                },
            ],
        }
        mock_get.return_value = feed_resp

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].company, "Ascentic")
        self.assertEqual(jobs[0].source, "Ascentic")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Junior QA Engineer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_html_fallback(self, mock_get):
        feed_resp = MagicMock(status_code=503)
        html_resp = MagicMock(
            status_code=200,
            text="""
            <html><body>
                <ul>
                    <li>
                        <a href="https://career.ascentic.se/jobs/201-data-intern">
                            <span class="absolute inset-0"></span>
                            Data Analyst Intern
                        </a>
                    </li>
                    <li>
                        <a href="https://career.ascentic.se/jobs/202-jr-dev">
                            Junior Software Engineer
                        </a>
                    </li>
                </ul>
            </body></html>
            """,
        )
        detail_resp = MagicMock(
            status_code=200,
            text="<main><p>Fresh graduates welcome, up to 1 year experience.</p></main>",
        )
        mock_get.side_effect = [feed_resp, html_resp, detail_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Data Analyst Intern")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Junior Software Engineer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Timeout")
        self.assertEqual(self.scraper.scrape(), [])


class TestHnbScraper(unittest.TestCase):
    """Test suite for HnbScraper (XpressJobs organization API)."""

    def setUp(self):
        self.scraper = HnbScraper(max_pages=2, page_size=50)

    @patch("scrapers.http_client.get")
    def test_scrape_hnb_organization_jobs(self, mock_get):
        api_resp = MagicMock(status_code=200)
        api_resp.json.return_value = {
            "jobs": [
                {
                    "jobId": 363238,
                    "jobTitle": "Graduate / Undergraduate Trainee - Data Privacy (Outsourced)",
                    "organizationName": "Hatton National Bank PLC",
                    "overview": "Degree in Data Privacy, IT, or Cyber Security.",
                },
                {
                    "jobId": 363239,
                    "jobTitle": "Junior Software Engineer",
                    "organizationName": "Hatton National Bank PLC",
                    "overview": "Please refer to the job advert for further information.",
                },
                {
                    "jobId": 363234,
                    "jobTitle": "Walk-In Interview | Call Centre Agent (Fixed Term Contract)",
                    "organizationName": "Hatton National Bank PLC",
                    "overview": "Freshers are welcome.",
                },
            ]
        }
        detail_resp = MagicMock(
            status_code=200,
            text="<main><p>0-2 years of software development experience.</p></main>",
        )
        mock_get.side_effect = [api_resp, detail_resp]

        jobs = self.scraper.scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(
            jobs[0].title,
            "Graduate / Undergraduate Trainee - Data Privacy (Outsourced)",
        )
        self.assertEqual(jobs[0].company, "Hatton National Bank PLC")
        self.assertEqual(jobs[0].url, "https://xpress.jobs/jobs/view/363238")
        self.assertEqual(jobs[0].source, "HNB")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)

        self.assertEqual(jobs[1].title, "Junior Software Engineer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.get")
    def test_scrape_handles_network_error(self, mock_get):
        mock_get.side_effect = http_client.RequestException("Network down")
        self.assertEqual(self.scraper.scrape(), [])


class TestNinetyNineXNestedHydration(unittest.TestCase):
    """Test suite verifying 99x nested React4XP hydration JSON parsing."""

    @patch("scrapers.http_client.get")
    def test_scrape_nested_react4xp_components_with_title_field(self, mock_get):
        payload = {
            "command": "hydrate",
            "props": {
                "component": {
                    "descriptor": "no.seeds.99x:default",
                    "regions": {
                        "main": {
                            "components": [
                                {
                                    "component": {"descriptor": "no.seeds.99x:job-offerings"},
                                    "data": {
                                        "items": [
                                            {
                                                "title": "Software Engineering Intern",
                                                "href": "https://99x.io/careers/open-positions/se-intern",
                                                "intro": "Internship for undergrads.",
                                            },
                                            {
                                                "title": "Associate QA Engineer",
                                                "href": "https://99x.io/careers/open-positions/assoc-qa",
                                                "intro": "0-2 years experience required.",
                                            },
                                            {
                                                "title": "Technical Lead - Ruby on Rails",
                                                "href": "https://99x.io/careers/open-positions/tl-ror",
                                                "intro": "7+ years experience.",
                                            },
                                        ]
                                    },
                                }
                            ]
                        }
                    },
                }
            },
        }
        html_doc = (
            f'<html><body><script type="application/json">{json.dumps(payload)}</script></body></html>'
        )
        mock_get.return_value = MagicMock(status_code=200, text=html_doc)

        jobs = NinetyNineXScraper().scrape()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Software Engineering Intern")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(jobs[1].title, "Associate QA Engineer")
        self.assertEqual(jobs[1].alert_type, ALERT_TYPE_ENTRY_LEVEL)


class TestCoverageRegressions(unittest.TestCase):
    """Regression tests for generic-title internships and missing role aliases."""

    @patch("scrapers.http_client.get")
    def test_dialog_matches_generic_internship_via_inline_details_and_ml_engineer(self, mock_get):
        html_doc = """
        <html><body>
            <div class="hcm-jpp-job" data-rrf-code="R1">
                <div class="hcm-jpp-name">Intern - Dialog Enterprise</div>
                <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                <input id="hcm-jpp-description" value="Dashboard Development and Business Intelligence reporting using SQL and Power BI." />
            </div>
            <div class="hcm-jpp-job" data-rrf-code="R2">
                <div class="hcm-jpp-name">Intern - Brand Management</div>
                <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                <input id="hcm-jpp-description" value="Support marketing campaigns and help keep it on schedule." />
            </div>
            <div class="hcm-jpp-job" data-rrf-code="R3">
                <div class="hcm-jpp-name">ML Engineer</div>
                <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                <input id="hcm-jpp-description" value="Entry level role with 0-2 years of experience." />
            </div>
            <div class="hcm-jpp-job" data-rrf-code="R4">
                <div class="hcm-jpp-name">Intern - Group Business Operations</div>
                <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                <input id="hcm-jpp-description" value="Support digital transformation, project management, analytics, and office software." />
            </div>
            <div class="hcm-jpp-job" data-rrf-code="R5">
                <div class="hcm-jpp-name">Intern - Converged Connectivity</div>
                <div class="hcm-jpp-company">Dialog Axiata PLC</div>
                <input id="hcm-jpp-description" value="Coordinate broadband rollouts using enterprise software and analytics." />
            </div>
        </body></html>
        """
        mock_get.return_value = MagicMock(status_code=200, text=html_doc)
        jobs = DialogScraper().scrape()
        by_title = {j.title: j.alert_type for j in jobs}
        self.assertEqual(
            by_title,
            {
                "Intern - Dialog Enterprise": ALERT_TYPE_INTERNSHIP,
                "ML Engineer": ALERT_TYPE_ENTRY_LEVEL,
            },
        )
        by_job = {j.title: j for j in jobs}
        self.assertTrue(by_job["Intern - Dialog Enterprise"].match_basis.startswith("detail_role:"))
        self.assertTrue(by_job["ML Engineer"].match_basis.startswith("entry_level:"))

    @patch("scrapers.http_client.get")
    def test_octave_matches_analytics_delivery_associate(self, mock_get):
        list_html = """
        <html><body>
            <div class="career">
                <div class="desig">Analytics Delivery Associate</div>
                <a href="https://careers.keells.com/job/analytics-1">Apply</a>
            </div>
        </body></html>
        """
        detail_html = "<main><p>0-2 years experience in analytics delivery.</p></main>"
        mock_get.side_effect = [
            MagicMock(status_code=200, text=list_html),
            MagicMock(status_code=200, text=detail_html),
        ]
        jobs = OctaveScraper().scrape()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Analytics Delivery Associate")
        self.assertEqual(jobs[0].alert_type, ALERT_TYPE_ENTRY_LEVEL)

    @patch("scrapers.http_client.create_session")
    @patch("scrapers.http_client.get")
    def test_cargills_distinguishes_api_error_from_empty_confirmed(self, mock_get, mock_session_cls):
        # First call: IsSuccessfull=false with no JobTypes metadata -> api_error
        err_resp = MagicMock(status_code=200)
        err_resp.json.return_value = {"Status": {"IsSuccessfull": False, "Message": "Session expired"}, "Vacancys": []}
        mock_session = MagicMock()
        mock_session.get.side_effect = [MagicMock(status_code=200), err_resp]
        mock_session_cls.return_value = mock_session

        scraper = CargillsScraper()
        self.assertEqual(scraper.scrape(), [])
        self.assertEqual(scraper.last_diagnostic.status, "api_error")

        # Second call: Vacancys=[] with JobTypes populated -> empty_confirmed
        empty_resp = MagicMock(status_code=200)
        empty_resp.json.return_value = {
            "Status": {"IsSuccessfull": False, "Message": None},
            "Vacancys": [],
            "JobTypes": [{"JobTypeName": "PERMANENT"}],
        }
        mock_session2 = MagicMock()
        mock_session2.get.side_effect = [MagicMock(status_code=200), empty_resp]
        mock_session_cls.return_value = mock_session2

        self.assertEqual(scraper.scrape(), [])
        self.assertEqual(scraper.last_diagnostic.status, "empty_confirmed")


if __name__ == "__main__":
    unittest.main()
