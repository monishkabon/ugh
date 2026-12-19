import logging
import random
import re
import time
import requests
from bs4 import BeautifulSoup
from typing import List, Optional, Tuple

from scrapers.base import (
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    extract_html_detail_text,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS

logger = logging.getLogger(__name__)


class LinkedInScraper(BaseScraper):
    """
    Scrapes LinkedIn public job postings for Sri Lanka posted within the last 24 hours.
    Uses consolidated boolean OR queries with polite pacing and bounded HTTP 429 backoff.
    """

    SEARCH_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    DETAIL_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    DEFAULT_LOCATION = "Sri Lanka"
    # f_TPR=r86400 limits results to postings within the past 24 hours (86,400 seconds)
    TIME_POSTED_RANGE = "r86400"

    # Consolidated boolean OR queries reduce 25 requests down to 7 to avoid HTTP 429 throttling
    DEFAULT_ROLE_QUERIES = [
        '"software intern" OR "trainee software" OR "full stack intern" OR "frontend intern" OR "backend intern"',
        '"qa intern" OR "trainee qa" OR "ui ux intern" OR "it intern"',
        '"data intern" OR "data science intern" OR "ml intern" OR "ai intern"',
        '"devops intern" OR "cloud intern" OR "cyber security intern" OR "network intern"',
    ]

    DEFAULT_EARLY_CAREER_QUERIES = [
        '"junior software engineer" OR "associate software engineer" OR "graduate software engineer" OR "entry level software engineer"',
        '"junior data analyst" OR "associate qa engineer" OR "junior devops engineer"',
        '"junior cyber security" OR "junior it support" OR "graduate engineer"',
    ]

    def __init__(
        self,
        location: str = DEFAULT_LOCATION,
        queries: Optional[List[str]] = None,
        max_retries: int = 2,
        request_delay: float = 1.0,
    ):
        super().__init__("LinkedIn")
        self.location = location
        self.max_retries = max_retries
        self.request_delay = request_delay
        self.queries = queries if queries is not None else [
            *self.DEFAULT_ROLE_QUERIES,
            *self.DEFAULT_EARLY_CAREER_QUERIES,
        ]

    def _build_detail_url(self, job_url: str) -> str:
        match = re.search(r"-(\d+)(?:/)?$", job_url)
        if match:
            return self.DETAIL_API_URL.format(job_id=match.group(1))
        return job_url

    def _fetch_query(self, session: requests.Session, query: str) -> Optional[requests.Response]:
        params = {
            "keywords": query,
            "location": self.location,
            "f_TPR": self.TIME_POSTED_RANGE,
            "start": 0,
        }
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                backoff = self.request_delay * (2 ** attempt) + random.uniform(0.0, 0.3)
                time.sleep(backoff)
            response = session.get(self.SEARCH_API_URL, params=params, timeout=15)
            self.last_diagnostic.http_status = response.status_code
            if response.status_code == 429:
                if attempt < self.max_retries:
                    self.logger.warning(
                        f"LinkedIn rate limit (HTTP 429) for query '{query}' "
                        f"(attempt {attempt + 1}/{self.max_retries + 1}), backing off."
                    )
                    continue
                self.logger.warning(
                    f"LinkedIn rate limit reached (HTTP 429) for query '{query}'. Skipping query."
                )
                return response
            return response
        return None

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        pending_candidates: List[Tuple[int, str, str, str, str, str]] = []
        diag = self.reset_diagnostic()
        any_success = False
        rate_limited_queries = 0
        consecutive_429 = 0

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.linkedin.com/jobs/search",
        }

        session = requests.Session()
        session.headers.update(headers)

        for idx, query in enumerate(self.queries):
            if idx > 0 and self.request_delay > 0:
                time.sleep(self.request_delay + random.uniform(0.0, 0.25))
            try:
                response = self._fetch_query(session, query)
                if response is None:
                    continue

                if response.status_code == 429:
                    rate_limited_queries += 1
                    consecutive_429 += 1
                    if consecutive_429 >= 3:
                        self.logger.warning(
                            "LinkedIn sustained HTTP 429 throttling detected; stopping remaining queries."
                        )
                        break
                    continue

                consecutive_429 = 0
                response.raise_for_status()
                any_success = True
                listing_html = response.text if isinstance(response.text, str) else ""

                soup = BeautifulSoup(listing_html, "html.parser")
                cards = soup.find_all("li")

                for card in cards:
                    title_tag = card.find("h3")
                    if not title_tag:
                        continue
                    title = clean_text(title_tag.get_text())
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    company_tag = card.find("h4")
                    company = clean_text(company_tag.get_text()) if company_tag else "Unknown Company"

                    link_tag = card.find("a", class_="base-card__full-link") or card.find("a")
                    if not link_tag or not link_tag.get("href"):
                        diag.record_skip("incomplete")
                        continue

                    raw_url = link_tag["href"]
                    clean_url = raw_url.split("?")[0].strip()
                    if not clean_url:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    if clean_url in seen_urls:
                        diag.record_skip("duplicate")
                        continue
                    seen_urls.add(clean_url)

                    if is_relevant_job(title):
                        job = Job(
                            title=title,
                            company=company,
                            url=clean_url,
                            source="LinkedIn",
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    if not self.needs_detail_evaluation(title):
                        diag.record_skip(self.classify_skip_reason(title))
                        continue

                    snippet = card.find(class_="job-search-card__snippet")
                    snippet_text = extract_html_detail_text(str(snippet)) if snippet else ""
                    pending_candidates.append(
                        (self.candidate_priority(title), title, company, clean_url, snippet_text, listing_html)
                    )

            except requests.RequestException as e:
                self.logger.warning(f"LinkedIn request failed for query '{query}': {e}")
                if not any_success and rate_limited_queries == 0:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
            except Exception as e:
                self.logger.error(f"LinkedIn parsing error for query '{query}': {e}")
                if not any_success and rate_limited_queries == 0:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        pending_candidates.sort(key=lambda item: item[0])
        for _, title, company, clean_url, snippet_text, listing_html in pending_candidates:
            details = ""
            if diag.detail_fetches_used < self.max_detail_fetches:
                details = self.fetch_detail_text(
                    self._build_detail_url(clean_url),
                    headers=headers,
                    listing_html=listing_html,
                    session=session,
                )
            else:
                diag.detail_fetches_skipped_cap += 1
            if not details:
                details = snippet_text

            job = self.build_classified_job(
                title=title,
                company=company,
                url=clean_url,
                source="LinkedIn",
                details=details,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(title, details=details))

        if rate_limited_queries > 0:
            self.set_diagnostic_status(
                STATUS_RATE_LIMITED,
                f"HTTP 429 on {rate_limited_queries}/{len(self.queries)} query(ies).",
                http_status=429,
            )
        else:
            self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)

        return found_jobs
