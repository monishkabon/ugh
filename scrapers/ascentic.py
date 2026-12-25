import html
import urllib.parse
from typing import List, Set
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class AscenticScraper(BaseScraper):
    """
    Scrapes job postings from Ascentic via their Teamtailor JSON Feed
    with fallback to static HTML parsing.
    """

    FEED_URL = "https://career.ascentic.se/jobs.json"
    CAREERS_PAGE_URL = "https://career.ascentic.se/jobs"
    COMPANY = "Ascentic"

    def __init__(self):
        super().__init__(self.COMPANY)

    def _evaluate_candidate(
        self,
        title: str,
        job_url: str,
        inline_details: str,
        listing_html: str,
        seen_urls: Set[str],
        found_jobs: List[Job],
    ) -> None:
        diag = self.last_diagnostic
        if not title or not job_url:
            diag.record_skip("incomplete")
            return
        diag.raw_count += 1
        if job_url in seen_urls:
            diag.record_skip("duplicate")
            return
        seen_urls.add(job_url)

        if is_relevant_job(title):
            job = Job(
                title=title,
                company=self.COMPANY,
                url=job_url,
                source=self.name,
            )
            found_jobs.append(job)
            diag.record_match(job.alert_type)
            return

        if not self.needs_detail_evaluation(title):
            diag.record_skip(self.classify_skip_reason(title))
            return

        details = inline_details
        if not details and job_url != self.CAREERS_PAGE_URL:
            if diag.detail_fetches_used < self.max_detail_fetches:
                details = self.fetch_detail_text(job_url, listing_html=listing_html)
            else:
                diag.detail_fetches_skipped_cap += 1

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

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        # Tier 1: Try Teamtailor JSON Feed (/jobs.json)
        try:
            rest_headers = {**DEFAULT_HEADERS, "Accept": "application/json"}
            response = http_client.get(self.FEED_URL, headers=rest_headers, timeout=20)
            diag.http_status = response.status_code
            if response.status_code != 200:
                raise http_client.HTTPError(
                    f"HTTP {response.status_code}", response=response
                )

            data = response.json()
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ValueError("Unexpected Ascentic JSON feed structure")
            if not items:
                self.logger.info("Ascentic JSON feed returned 0 active postings.")
                self.finalize_diagnostic(empty_confirmed=True, note="JSON feed returned 0 active postings.")
                return []

            for item in items:
                if not isinstance(item, dict):
                    continue
                title = clean_text(html.unescape(str(item.get("title") or "")))
                job_url = clean_text(str(item.get("url") or ""))
                job_posting = item.get("_jobposting")
                inline_details = extract_dict_details(item, ("content_html",))
                if not inline_details and isinstance(job_posting, dict):
                    inline_details = extract_dict_details(job_posting, ("description",))

                self._evaluate_candidate(
                    title,
                    job_url,
                    inline_details,
                    "",
                    seen_urls,
                    found_jobs,
                )

            self.finalize_diagnostic(empty_confirmed=diag.raw_count == 0)
            return found_jobs
        except http_client.RequestException as e:
            self.logger.warning(f"Ascentic JSON feed failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"Ascentic JSON feed parsing failed, falling back to HTML: {e}")

        # Tier 2: Fallback to HTML parsing of career.ascentic.se/jobs
        try:
            response = http_client.get(
                self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20
            )
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for link in soup.find_all("a", href=lambda h: h and "/jobs/" in h):
                title = clean_text(html.unescape(link.get_text(" ", strip=True)))
                job_url = urllib.parse.urljoin(self.CAREERS_PAGE_URL, link["href"].strip())
                self._evaluate_candidate(
                    title,
                    job_url,
                    "",
                    listing_html,
                    seen_urls,
                    found_jobs,
                )

        except http_client.RequestException as e:
            self.logger.error(f"Ascentic HTML scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"Ascentic HTML parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
