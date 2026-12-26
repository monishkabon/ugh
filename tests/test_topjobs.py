import os
import unittest
from unittest.mock import MagicMock, patch

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from scrapers import http_client
from scrapers.topjobs import TopJobsScraper


def _listing_table(rows):
    """Build an offline TopJobs vacancybyfunctionalarea.jsp HTML table from (ac, jc, ec, company, title) tuples."""
    trs = []
    for ac, jc, ec, company, title in rows:
        trs.append(
            f"""
            <tr onclick="createAlert('1','{ac}','{jc}','{ec}','x')">
                <td><h1>{company}</h1><h2>{title}</h2></td>
            </tr>
            """
        )
    return f"<html><body><table>{''.join(trs)}</table></body></html>"


def _build_image_only_advert_html(
    advert_src="/employer/advert/vac_9001.jpg",
    extra_body_html="",
    target_kb=46,
):
    """Build a realistic ~46 KB JobAdvertismentServlet HTML fixture with ~1 KB TopJobs boilerplate + advert img."""
    boilerplate_block = (
        "Apply for jobs from your topjobs account to track your applications. "
        "Please sign in to your topjobs account to apply. "
        "Don't have a topjobs account? Register now. "
        "Already have a topjobs account? Sign in here. "
        "× Seems you have change your Email address! Do you wish to update your email address in topjobs profile? Yes No "
        "Please refer the vacancy below for more details. "
        "Back to vacancies | Print this vacancy | Share this vacancy | Email this vacancy | Report this vacancy | Create job alert. "
        "Apply Online. Apply Now. "
        "Copyright © 2026 topjobs Sri Lanka. All rights reserved. Terms & Conditions. Privacy Policy. "
    )
    # Repeat boilerplate block to mimic ~1 KB of visible chrome text before cleaning
    chrome_text = (boilerplate_block + " ") * 2
    # Pad HTML size to ~46 KB using realistic hidden scripts/styles/markup comments (non-visible HTML weight)
    padding_needed = max(0, target_kb * 1024 - len(chrome_text) - 1200)
    script_pad = "/* topjobs-ui-bundle */\n" + ("var _tj = 1;\n" * (padding_needed // 13))
    return (
        "<html><head>"
        f"<style>body {{ font-family: Arial; }}</style>"
        f"<script>{script_pad}</script>"
        "</head><body>"
        "<header><nav><a href='/'>Home</a><a href='/jobs'>Job Seekers</a>"
        "<img src='/images/topjobs_logo.png' alt='topjobs logo' width='180' height='40' />"
        "</nav></header>"
        "<main>"
        f"<div class='chrome'>{chrome_text}</div>"
        "<img src='/images/icon_print.png' alt='print icon' width='16' height='16' />"
        "<img src='https://www.topjobs.lk/tracking/pixel.gif' width='1' height='1' />"
        f"<div class='vacancy-advert'><img src='{advert_src}' alt='Vacancy Advertisement' width='800' height='1100' /></div>"
        f"{extra_body_html}"
        "</main>"
        "<footer><p>Copyright © 2026 topjobs.lk All rights reserved.</p></footer>"
        "</body></html>"
    )


class TestTopJobsScraper(unittest.TestCase):
    """Offline unit tests for TopJobs FA scoping, dedup, budget protection, normalization, image_only fallback, and telemetry."""

    def test_feed_configuration_removes_ink_enables_sdq_hns_and_toggles_itt(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_TOPJOBS_ITT", None)
            default_scraper = TopJobsScraper()
            urls = default_scraper.category_urls
            self.assertFalse(any("FA=INK" in u for u in urls))
            self.assertTrue(any("FA=SDQ" in u for u in urls))
            self.assertTrue(any("FA=HNS" in u for u in urls))
            self.assertFalse(any("FA=ITT" in u for u in urls))

        # Configurable via constructor without code edits
        itt_scraper = TopJobsScraper(enable_itt=True)
        self.assertTrue(any("FA=ITT" in u for u in itt_scraper.category_urls))
        self.assertFalse(any("FA=INK" in u for u in itt_scraper.category_urls))

        # Configurable via environment variable without code edits
        with patch.dict(os.environ, {"ENABLE_TOPJOBS_ITT": "true"}, clear=False):
            env_scraper = TopJobsScraper()
            self.assertTrue(any("FA=ITT" in u for u in env_scraper.category_urls))

    @patch("scrapers.http_client.get")
    def test_cross_category_deduplication_merges_source_fa_and_fetches_detail_once(self, mock_get):
        sdq_html = _listing_table([
            ("AC01", "JC555", "EC01", "MBSL", "Associate - Network Support Engineer"),
            ("AC01", "JC556", "EC01", "Kode Tech", "UI | UX Designer - Intern"),
        ])
        hns_html = _listing_table([
            ("AC01", "JC555", "EC01", "MBSL", "Associate - Network Support Engineer  "),
        ])
        detail_calls = []

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=hns_html)
            detail_calls.append(url)
            return MagicMock(
                status_code=200,
                text="<html><body><p>0-2 years of experience required for network support role.</p></body></html>",
            )

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        by_title = {j.title: j for j in jobs}
        self.assertEqual(
            set(by_title.keys()),
            {"Associate - Network Support Engineer", "UI | UX Designer - Intern"},
        )
        self.assertEqual(by_title["Associate - Network Support Engineer"].source_fa, "SDQ,HNS")
        self.assertEqual(by_title["UI | UX Designer - Intern"].source_fa, "SDQ")
        # Duplicate vacancy fetched at most once
        self.assertEqual(len(detail_calls), 1)
        self.assertEqual(scraper.last_telemetry["raw_by_fa"], {"SDQ": 2, "HNS": 1})
        self.assertEqual(scraper.last_telemetry["deduplicated_count"], 2)
        self.assertEqual(scraper.last_telemetry["detail_fetches_executed"], 1)

    @patch("scrapers.http_client.get")
    def test_per_category_error_isolation_preserves_healthy_feed(self, mock_get):
        hns_html = _listing_table([
            ("AC01", "JC101", "EC01", "Ninewells Hospital (Pvt) Ltd", "IT Intern | Assistant"),
            ("AC01", "JC102", "EC01", "Sithara Limited", "Intern - Information Technology (Male)"),
            ("AC01", "JC103", "EC01", "Deloitte", "IT Help Desk - Intern (2)"),
        ])

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                raise http_client.RequestException("SDQ timeout")
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=hns_html)
            return MagicMock(status_code=200, text="<html><body></body></html>")

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 3)
        self.assertTrue(all(j.source_fa == "HNS" for j in jobs))
        self.assertEqual(scraper.last_diagnostic.status, "ok")

    @patch("scrapers.http_client.get")
    def test_must_match_regression_titles_across_sdq_and_hns(self, mock_get):
        sdq_html = _listing_table([
            ("AC01", "JC201", "EC01", "Kode Tech", "UI | UX Designer - Intern"),
            (
                "AC01",
                "JC202",
                "EC01",
                "HNB General Insurance",
                "Intern ? RPA Development [Robotic Process Automation (RPA)] (1)",
            ),
            ("AC01", "JC203", "EC01", "DotNetLabs", "C# / .NET Intern"),
            ("AC01", "JC204", "EC01", "CppSystems", "C++ Developer Intern"),
            ("AC01", "JC205", "EC01", "NodeWorks", "Node.js Developer Intern"),
        ])
        hns_html = _listing_table([
            ("AC02", "JC301", "EC02", "Ninewells Hospital (Pvt) Ltd", "IT Intern | Assistant"),
            ("AC02", "JC302", "EC02", "Sithara Limited", "Intern - Information Technology (Male)"),
            ("AC02", "JC303", "EC02", "Deloitte", "IT Help Desk - Intern (2)"),
            ("AC02", "JC304", "EC02", "MBSL", "Associate - Network Support Engineer"),
        ])

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=hns_html)
            return MagicMock(
                status_code=200,
                text="<html><body><p>Entry-level role with 0-2 years experience.</p></body></html>",
            )

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        titles = {j.title for j in jobs}
        expected = {
            "IT Intern | Assistant",
            "Intern - Information Technology (Male)",
            "IT Help Desk - Intern (2)",
            "Associate - Network Support Engineer",
            "UI | UX Designer - Intern",
            "Intern ? RPA Development [Robotic Process Automation (RPA)] (1)",
            "C# / .NET Intern",
            "C++ Developer Intern",
            "Node.js Developer Intern",
        }
        self.assertEqual(titles, expected)

    @patch("scrapers.http_client.get")
    def test_must_reject_titles_consume_zero_detail_fetch_slots(self, mock_get):
        sdq_html = _listing_table([
            ("AC01", "JC401", "EC01", "Hotel A", "Demi - Chef De Partie"),
            ("AC01", "JC402", "EC01", "Hotel B", "Senior Waiter"),
            ("AC01", "JC403", "EC01", "Bakery C", "Commi I - Baker"),
            ("AC01", "JC404", "EC01", "SalesCo", "Assistant Sales Manager"),
            ("AC01", "JC405", "EC01", "FinCo", "Accounts Assistant Trainee"),
            ("AC01", "JC406", "EC01", "AgencyCo", "Brand Intern"),
            ("AC01", "JC407", "EC01", "StudioCo", "Interior Draftsman | Trainee"),
        ])
        detail_calls = []

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text="<table></table>")
            detail_calls.append(url)
            return MagicMock(status_code=200, text="<html><body></body></html>")

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(len(detail_calls), 0)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_used, 0)
        self.assertEqual(scraper.last_telemetry["rejected_pre_fetch"], 7)
        self.assertEqual(scraper.last_telemetry["detail_fetches_executed"], 0)

    @patch("scrapers.http_client.get")
    def test_budget_protection_60_mixed_listings_allocates_all_40_slots_to_valid_tech(self, mock_get):
        non_tech_templates = [
            "Accounts Assistant Trainee",
            "Brand Intern",
            "Interior Draftsman | Trainee",
            "Demi - Chef De Partie",
            "Commi I - Baker",
        ]
        sdq_rows = []
        # 20 non-tech trainees listed FIRST (would starve queue without pre-fetch gating)
        for i in range(20):
            sdq_rows.append((
                "ACNT",
                f"NT{i:03d}",
                "EC01",
                f"NonTechCo {i}",
                f"{non_tech_templates[i % len(non_tech_templates)]} {i}",
            ))
        # 40 valid tech roles requiring detail verification (20 Associate + 20 Junior/Entry)
        for i in range(40):
            sdq_rows.append((
                "ACIT",
                f"IT{i:03d}",
                "EC01",
                f"TechCo {i}",
                f"Associate Network Support Engineer {i}" if i % 2 == 0 else f"Junior Software Engineer {i}",
            ))

        detail_urls = []

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=_listing_table(sdq_rows))
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text="<table></table>")
            detail_urls.append(url)
            return MagicMock(
                status_code=200,
                text="<html><body><p>0-2 years experience required.</p></body></html>",
            )

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False, max_detail_fetches=40)
        jobs = scraper.scrape()

        self.assertEqual(len(detail_urls), 40)
        self.assertTrue(all("jc=IT" in u for u in detail_urls))
        self.assertEqual(len(jobs), 40)
        self.assertEqual(scraper.last_telemetry["rejected_pre_fetch"], 20)
        self.assertEqual(scraper.last_telemetry["detail_fetches_executed"], 40)
        self.assertEqual(scraper.last_telemetry["detail_fetches_capped"], 0)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_skipped_cap, 0)

    @patch("scrapers.http_client.get")
    def test_priority_ordering_prefers_sdq_hns_confirmed_early_career_over_ambiguous_and_itt(self, mock_get):
        sdq_html = _listing_table([
            ("AC01", "PLAIN1", "EC01", "CorpA", "Software Engineer"),
            ("AC01", "VAGUE1", "EC01", "CorpB", "Intern - Digital Initiative"),
        ])
        hns_html = _listing_table([
            ("AC02", "ASSOC1", "EC02", "MBSL", "Associate - Network Support Engineer"),
        ])
        itt_html = _listing_table([
            ("AC03", "ITT1", "EC03", "Telco", "Associate Network Engineer"),
        ])
        fetched_order = []

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=hns_html)
            if "FA=ITT" in url:
                return MagicMock(status_code=200, text=itt_html)
            fetched_order.append(url)
            return MagicMock(
                status_code=200,
                text="<html><body><p>0-1 years experience in Software Engineering.</p></body></html>",
            )

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=True, max_detail_fetches=2)
        scraper.scrape()

        self.assertEqual(len(fetched_order), 2)
        # Slot 1: HNS confirmed early-career tech match; Slot 2: ITT confirmed early-career tech match
        self.assertIn("jc=ASSOC1", fetched_order[0])
        self.assertIn("jc=ITT1", fetched_order[1])
        self.assertEqual(scraper.last_telemetry["detail_fetches_capped"], 2)

    def test_classify_detail_page_image_only_mixed_text_rich_and_empty(self):
        img_only_html = _build_image_only_advert_html(
            advert_src="/employer/advert/vac_9001.jpg",
            target_kb=46,
        )
        self.assertGreaterEqual(len(img_only_html), 44_000)
        res_img = TopJobsScraper._classify_detail_page(
            img_only_html,
            page_url="https://www.topjobs.lk/employer/JobAdvertismentServlet?ac=1&jc=9001&ec=1",
        )
        self.assertEqual(res_img.mode, "image_only")
        self.assertEqual(
            res_img.advert_image_url,
            "https://www.topjobs.lk/employer/advert/vac_9001.jpg",
        )

        # Mixed image + explicit experience text -> text_rich (must not bypass experience check)
        mixed_html = _build_image_only_advert_html(
            advert_src="/employer/advert/vac_9002.jpg",
            extra_body_html="<p>Requirements: Minimum 5+ years experience in enterprise networking.</p>",
            target_kb=46,
        )
        res_mixed = TopJobsScraper._classify_detail_page(mixed_html)
        self.assertEqual(res_mixed.mode, "text_rich")
        self.assertIn("5+ years experience", res_mixed.text)

        # Text-rich non-image page
        text_only = "<html><body><p>Minimum 5+ years experience required in Java.</p></body></html>"
        res_text = TopJobsScraper._classify_detail_page(text_only)
        self.assertEqual(res_text.mode, "text_rich")
        self.assertIsNone(res_text.advert_image_url)

        # Boilerplate-only page with decorative logo/pixel ONLY (no advert image) -> empty_or_failed
        empty_chrome = (
            "<html><body>"
            "<img src='/images/topjobs_logo.png' alt='logo' width='150' height='40' />"
            "<img src='/images/pixel.gif' width='1' height='1' />"
            "<p>Apply for jobs from your topjobs account. Please refer the vacancy.</p>"
            "</body></html>"
        )
        res_empty = TopJobsScraper._classify_detail_page(empty_chrome)
        self.assertEqual(res_empty.mode, "empty_or_failed")
        self.assertIsNone(res_empty.advert_image_url)

        # Empty / failed string -> empty_or_failed
        self.assertEqual(TopJobsScraper._classify_detail_page("").mode, "empty_or_failed")

    @patch("scrapers.http_client.get")
    def test_image_only_fallback_passes_qualifying_roles_and_rejects_plain_and_5yr_text_rich(
        self, mock_get
    ):
        sdq_html = _listing_table([
            ("AC01", "IMG_INTERN", "EC01", "TechFirm", "Intern - Digital Projects"),
            ("AC01", "IMG_PLAIN", "EC01", "TechFirm", "Software Engineer"),
            ("AC01", "TXT_5YR", "EC01", "SeniorCorp", "Associate Software Engineer"),
            ("AC01", "MIXED_5YR", "EC01", "MixedCorp", "Junior Backend Developer"),
            ("AC01", "FAIL_404", "EC01", "BrokenCorp", "Junior QA Engineer"),
        ])
        hns_html = _listing_table([
            ("AC02", "IMG_ASSOC", "EC02", "MBSL", "Associate - Network Support Engineer"),
        ])
        img_only_html = _build_image_only_advert_html(advert_src="/employer/advert/flyer.jpg")
        mixed_5yr_html = _build_image_only_advert_html(
            advert_src="/employer/advert/mixed.jpg",
            extra_body_html="<p>Requirements: 5+ years experience required.</p>",
        )
        text_5yr_html = "<html><body><p>Candidates must have 5+ years experience in production systems.</p></body></html>"

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text=hns_html)
            if "jc=IMG_ASSOC" in url or "jc=IMG_INTERN" in url or "jc=IMG_PLAIN" in url:
                return MagicMock(status_code=200, text=img_only_html)
            if "jc=MIXED_5YR" in url:
                return MagicMock(status_code=200, text=mixed_5yr_html)
            if "jc=TXT_5YR" in url:
                return MagicMock(status_code=200, text=text_5yr_html)
            if "jc=FAIL_404" in url:
                return MagicMock(status_code=500, text="")
            return MagicMock(status_code=200, text="")

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        by_title = {j.title: j for j in jobs}
        self.assertEqual(
            set(by_title.keys()),
            {"Associate - Network Support Engineer", "Intern - Digital Projects"},
        )
        assoc = by_title["Associate - Network Support Engineer"]
        self.assertEqual(assoc.alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(assoc.source_fa, "HNS")
        self.assertEqual(assoc.detail_mode, "image_only")
        self.assertEqual(assoc.advert_image_url, "https://www.topjobs.lk/employer/advert/flyer.jpg")

        intern = by_title["Intern - Digital Projects"]
        self.assertEqual(intern.alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(intern.source_fa, "SDQ")
        self.assertEqual(intern.detail_mode, "image_only")

        self.assertEqual(
            scraper.last_telemetry["detail_modes"],
            {"text_rich": 2, "image_only": 3, "empty_or_failed": 1},
        )

    @patch("scrapers.http_client.get")
    def test_optional_ocr_hook_invoked_only_for_title_approved_image_only_listings(self, mock_get):
        sdq_html = _listing_table([
            ("AC01", "IMG_OK", "EC01", "MBSL", "Associate - Network Support Engineer"),
            ("AC01", "IMG_PLAIN", "EC01", "PlainCo", "Software Engineer"),
            ("AC01", "TXT_OK", "EC01", "TextCo", "Junior QA Engineer"),
        ])
        img_only_html = _build_image_only_advert_html(advert_src="/employer/advert/ocr_target.jpg")
        text_ok_html = "<html><body><p>0-1 years experience required.</p></body></html>"

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return MagicMock(status_code=200, text=sdq_html)
            if "FA=HNS" in url:
                return MagicMock(status_code=200, text="<table></table>")
            if "jc=TXT_OK" in url:
                return MagicMock(status_code=200, text=text_ok_html)
            return MagicMock(status_code=200, text=img_only_html)

        mock_get.side_effect = fake_get
        ocr_calls = []

        def fake_ocr(image_url):
            ocr_calls.append(image_url)
            # Simulate OCR discovering 5+ years requirement inside the advert image
            return "Minimum 5+ years experience in network architecture required."

        scraper = TopJobsScraper(enable_itt=False, image_text_extractor=fake_ocr)
        jobs = scraper.scrape()

        # Hook invoked ONLY for title-approved image_only candidate (not IMG_PLAIN, not TXT_OK)
        self.assertEqual(ocr_calls, ["https://www.topjobs.lk/employer/advert/ocr_target.jpg"])
        # Extracted OCR text with 5+ years caused rejection of IMG_OK while TXT_OK still passed
        self.assertEqual([j.title for j in jobs], ["Junior QA Engineer"])


if __name__ == "__main__":
    unittest.main()
