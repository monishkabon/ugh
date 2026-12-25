import html
import urllib.parse
from typing import List, Set
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_html_detail_text
from models.job import Job
from utils.text import clean_text
from utils.matcher import classify_job_with_basis, is_relevant_job
from config.settings import DEFAULT_HEADERS


class DialogScraper(BaseScraper):
    """Static HTML scraper for Dialog Axiata PLC Careers (MiHCM Career Portal)."""

    URL = "https://hcmcloud.dialog.lk/CareerPortal/Careers?q=bEopnWmcv9llMiBG3zygOw%3D%3D"
    ADVERT_BASE_URL = "https://hcmcloud.dialog.lk/CareerPortal/Advert"
    SCHEMA_PARAM = "bEopnWmcv9llMiBG3zygOw%3D%3D"
    DEFAULT_COMPANY = "Dialog Axiata PLC"

    def __init__(self):
        super().__init__("Dialog Axiata")

    @staticmethod
    def _extract_inline_details(card) -> str:
        parts: List[str] = []
        for input_id in ("hcm-jpp-description", "hcm-jpp-skills"):
            el = card.find("input", id=input_id)
            if not el:
                continue
            raw_val = el.get("value") or ""
            if not isinstance(raw_val, str) or not raw_val.strip():
                continue
            unescaped = html.unescape(raw_val)
            text = (
                extract_html_detail_text(unescaped)
                if "<" in unescaped and ">" in unescaped
                else clean_text(unescaped)
            )
            if text:
                parts.append(text)
        return " ".join(parts)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=25)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for card in soup.select("div.hcm-jpp-job"):
                name_el = card.select_one(".hcm-jpp-name")
                if not name_el:
                    diag.record_skip("incomplete")
                    continue
                title = clean_text(html.unescape(name_el.get_text(" ", strip=True)))
                if not title:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                rrf_code = clean_text(str(card.get("data-rrf-code") or ""))
                job_url = (
                    f"{self.ADVERT_BASE_URL}?id={urllib.parse.quote(rrf_code)}&schema={self.SCHEMA_PARAM}"
                    if rrf_code
                    else self.URL
                )
                if job_url in seen_urls:
                    diag.record_skip("duplicate")
                    continue

                company_el = card.select_one(".hcm-jpp-company")
                raw_company = (
                    clean_text(html.unescape(company_el.get_text(" ", strip=True)))
                    if company_el
                    else ""
                )
                company = (
                    self.DEFAULT_COMPANY
                    if not raw_company or raw_company.lower() == "interns"
                    else raw_company
                )

                if is_relevant_job(title):
                    seen_urls.add(job_url)
                    _, basis = classify_job_with_basis(title)
                    job = Job(
                        title=title,
                        company=company,
                        url=job_url,
                        source=self.name,
                        match_basis=basis,
                    )
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                    continue

                if not self.needs_detail_evaluation(title):
                    diag.record_skip(self.classify_skip_reason(title))
                    continue

                details = self._extract_inline_details(card)
                if not details and job_url != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(job_url, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

                job = self.build_classified_job(
                    title=title,
                    company=company,
                    url=job_url,
                    source=self.name,
                    details=details,
                )
                if job:
                    seen_urls.add(job_url)
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(title, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"Dialog scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"Dialog parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
