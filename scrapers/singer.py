import html
import urllib.parse
from typing import List, Set
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import classify_job_with_basis, is_relevant_job, matches_non_target_domain
from config.settings import DEFAULT_HEADERS


class SingerScraper(BaseScraper):
    """Static HTML scraper for Singer Sri Lanka Careers."""

    URL = "https://star.ai.singersl.lk/"
    COMPANY = "Singer Sri Lanka"

    def __init__(self):
        super().__init__(self.COMPANY)

    @staticmethod
    def _extract_inline_details(item) -> tuple[str, str]:
        meta_parts: List[str] = []
        work_type = clean_text(item.get("data-type") or "")
        if work_type:
            meta_parts.append(f"Employment type: {work_type}")
        department = clean_text(item.get("data-department") or "")
        if department:
            meta_parts.append(f"Department: {department}")

        body_parts: List[str] = []
        for selector in (".vacancy__summary", ".vacancy__detail"):
            el = item.select_one(selector)
            if el:
                text = clean_text(el.get_text(" ", strip=True))
                if text:
                    body_parts.append(text)
        return " ".join(meta_parts), " ".join(body_parts)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for item in soup.select("li.vacancy"):
                title_el = item.select_one(".vacancy__title") or item.find(["h3", "h2", "h4"])
                if not title_el:
                    diag.record_skip("incomplete")
                    continue
                title = clean_text(html.unescape(title_el.get_text(" ", strip=True)))
                if not title:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                link_el = item.select_one('a[href*="/apply/"]') or item.find("a", href=True)
                job_url = (
                    urllib.parse.urljoin(self.URL, link_el["href"].strip())
                    if link_el
                    else self.URL
                )
                if job_url in seen_urls:
                    diag.record_skip("duplicate")
                    continue
                seen_urls.add(job_url)

                if is_relevant_job(title):
                    _, basis = classify_job_with_basis(title)
                    job = Job(
                        title=title,
                        company=self.COMPANY,
                        url=job_url,
                        source=self.name,
                        match_basis=basis,
                    )
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                    continue

                work_type = clean_text(item.get("data-type") or "")
                meta_details, body_details = self._extract_inline_details(item)
                is_intern_type = work_type.lower() == "internship"
                if matches_non_target_domain(title) or (
                    not is_intern_type and not self.needs_detail_evaluation(title)
                ):
                    diag.record_skip(self.classify_skip_reason(title))
                    continue

                if not body_details and job_url != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        body_details = self.fetch_detail_text(job_url, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

                details = " ".join(part for part in (meta_details, body_details) if part)
                job = self.build_classified_job(
                    title=title,
                    company=self.COMPANY,
                    url=job_url,
                    source=self.name,
                    details=details,
                )
                if job:
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(title, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"Singer scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"Singer parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
