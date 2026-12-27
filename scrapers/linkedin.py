import logging
import random
import re
import time
from bs4 import BeautifulSoup
from typing import Iterable, List, Optional, Sequence, Set, Tuple

import config.settings as settings
from scrapers import http_client
from scrapers.base import (
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    ErrorDiagnostic,
    build_error_diagnostic,
    extract_html_detail_text,
)
from models.job import Job
from services.storage import load_seen_jobs
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS

logger = logging.getLogger(__name__)


class LinkedInScraper(BaseScraper):
    """
    Scrapes LinkedIn public job postings for Sri Lanka posted within the last 24 hours.
    Uses 3 consolidated boolean queries, polite jittered pacing, 10-30s / Retry-After 429 backoff,
    and immediate card-snippet fallback if detail requests are rate-limited.
    """

    SEARCH_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    DETAIL_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    DEFAULT_LOCATION = "Sri Lanka"
    # f_TPR=r86400 limits results to postings within the past 24 hours (86,400 seconds)
    TIME_POSTED_RANGE = "r86400"

    # Consolidated boolean queries reduce request volume from 7 to 3 searches (with f_TPR=r86400 pool)
    DEFAULT_ROLE_QUERIES = [
        '("software" OR "full stack" OR "frontend" OR "backend" OR "qa" OR "quality" OR "ui ux" OR "it") AND ("intern" OR "trainee")',
        '("data" OR "data science" OR "ml" OR "ai" OR "devops" OR "cloud" OR "cyber security" OR "network") AND ("intern" OR "trainee")',
    ]

    DEFAULT_EARLY_CAREER_QUERIES = [
        '("software engineer" OR "developer" OR "data analyst" OR "qa engineer" OR "devops" OR "cyber security" OR "it support") AND ("junior" OR "associate" OR "graduate" OR "entry level")',
    ]

    def __init__(
        self,
        location: str = DEFAULT_LOCATION,
        queries: Optional[List[str]] = None,
        max_retries: int = 2,
        request_delay: float = 4.0,
        detail_delay: float = 4.5,
        backoff_delays: Sequence[float] = (10.0, 20.0, 30.0),
        seen_urls: Optional[Iterable[str]] = None,
        seen_job_ids: Optional[Iterable[str]] = None,
    ):
        super().__init__("LinkedIn")
        self.location = location
        self.max_retries = max_retries
        self.request_delay = request_delay
        self.detail_delay = detail_delay
        self.backoff_delays = tuple(backoff_delays)
        self.queries = queries if queries is not None else [
            *self.DEFAULT_ROLE_QUERIES,
            *self.DEFAULT_EARLY_CAREER_QUERIES,
        ]
        self._seen_urls: Set[str] = {
            u.strip() for u in (seen_urls or ()) if isinstance(u, str) and u.strip()
        }
        self._seen_job_ids: Optional[Set[str]] = (
            {jid.strip() for jid in seen_job_ids if isinstance(jid, str) and jid.strip()}
            if seen_job_ids is not None
            else None
        )

    def _load_active_seen_job_ids(self) -> Set[str]:
        """Return caller-supplied seen job IDs or load from config.settings.SEEN_JOBS_FILE."""
        if self._seen_job_ids is not None:
            return set(self._seen_job_ids)
        try:
            return set(load_seen_jobs(settings.SEEN_JOBS_FILE))
        except Exception as exc:
            self.logger.warning(f"LinkedIn could not load seen jobs file: {exc}")
            return set()

    def _build_detail_url(self, job_url: str) -> str:
        match = re.search(r"-(\d+)(?:/)?$", job_url)
        if match:
            return self.DETAIL_API_URL.format(job_id=match.group(1))
        return job_url

    def _fetch_query(self, session: http_client.Session, query: str) -> Optional[http_client.Response]:
        params = {
            "keywords": query,
            "location": self.location,
            "f_TPR": self.TIME_POSTED_RANGE,
            "start": 0,
        }
        for attempt in range(self.max_retries + 1):
            response = session.get(self.SEARCH_API_URL, params=params, timeout=15)
            self.last_diagnostic.http_status = response.status_code
            if response.status_code == 429:
                if attempt < self.max_retries:
                    resp_headers = getattr(response, "headers", None)
                    retry_after = (
                        resp_headers.get("Retry-After")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else None
                    )
                    backoff = self.compute_backoff_delay(
                        attempt + 1,
                        base_delays=self.backoff_delays,
                        jitter_range=(0.5, 2.0),
                        retry_after=retry_after,
                    )
                    self.logger.warning(
                        f"LinkedIn rate limit (HTTP 429) for query '{query}' "
                        f"(attempt {attempt + 1}/{self.max_retries + 1}), backing off {backoff:.1f}s."
                    )
                    time.sleep(backoff)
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
        active_seen_urls = self._seen_urls
        active_seen_job_ids = self._load_active_seen_job_ids()
        pending_candidates: List[Tuple[int, str, str, str, str, str]] = []
        diag = self.reset_diagnostic()
        any_success = False
        rate_limited_queries = 0
        consecutive_429 = 0
        last_search_429_diag: Optional[ErrorDiagnostic] = None
        last_detail_429_diag: Optional[ErrorDiagnostic] = None

        headers = http_client.sanitize_headers({
            **DEFAULT_HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.linkedin.com/jobs/search",
        })

        session = http_client.create_session(headers=headers)

        for idx, query in enumerate(self.queries):
            if idx > 0 and self.request_delay > 0:
                time.sleep(self.request_delay + random.uniform(0.0, 1.5))
            req_start = time.monotonic()
            response = None
            try:
                response = self._fetch_query(session, query)
                elapsed_ms = int((time.monotonic() - req_start) * 1000)
                if response is None:
                    continue

                if response.status_code == 429:
                    rate_limited_queries += 1
                    consecutive_429 += 1
                    last_search_429_diag = build_error_diagnostic(
                        portal_name=self.name,
                        error_category=STATUS_RATE_LIMITED,
                        response=response,
                        url=self.SEARCH_API_URL,
                        http_status=429,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="search",
                    )
                    if consecutive_429 >= 2:
                        self.logger.warning(
                            "LinkedIn sustained HTTP 429 throttling detected; stopping remaining queries."
                        )
                        break
                    continue

                consecutive_429 = 0
                self.raise_for_status(response, url=self.SEARCH_API_URL)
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
                        job = self.build_classified_job(
                            title=title,
                            company=company,
                            url=clean_url,
                            source="LinkedIn",
                        ) or Job(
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

                    if (
                        clean_url in active_seen_urls
                        or Job.compute_job_id(title, company, clean_url) in active_seen_job_ids
                    ):
                        diag.record_skip("already_seen")
                        continue

                    snippet = card.find(class_="job-search-card__snippet")
                    snippet_text = extract_html_detail_text(str(snippet)) if snippet else ""
                    pending_candidates.append(
                        (self.candidate_priority(title), title, company, clean_url, snippet_text, listing_html)
                    )

            except http_client.RequestException as e:
                elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.warning(f"LinkedIn request failed for query '{query}': {e}")
                if not any_success and rate_limited_queries == 0:
                    self.record_error_diagnostic(
                        STATUS_NETWORK_ERROR,
                        response=getattr(e, "response", None) or response,
                        exc=e,
                        url=self.SEARCH_API_URL,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="search",
                    )
            except Exception as e:
                elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.error(f"LinkedIn parsing error for query '{query}': {e}")
                if not any_success and rate_limited_queries == 0:
                    self.record_error_diagnostic(
                        STATUS_NETWORK_ERROR,
                        response=getattr(e, "response", None) or response,
                        exc=e,
                        url=self.SEARCH_API_URL,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="parse",
                    )

        pending_candidates.sort(key=lambda item: item[0])
        detail_rate_limited = False
        detail_http_calls = 0

        for _, title, company, clean_url, snippet_text, listing_html in pending_candidates:
            details = ""
            if not detail_rate_limited:
                if diag.detail_fetches_used < self.max_detail_fetches:
                    if self.detail_delay > 0 and (detail_http_calls > 0 or any_success):
                        time.sleep(self.detail_delay + random.uniform(0.5, 3.0))
                    detail_http_calls += 1
                    details = self.fetch_detail_text(
                        self._build_detail_url(clean_url),
                        headers=headers,
                        listing_html=listing_html,
                        session=session,
                        max_429_retries=0,
                    )
                    if self._last_detail_http_status == 429:
                        detail_rate_limited = True
                        last_detail_429_diag = self._last_detail_diagnostic
                        self.logger.warning(
                            "LinkedIn detail endpoint returned HTTP 429; falling back immediately to card snippets."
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

        if rate_limited_queries > 0 or diag.detail_429_count > 1:
            partial_ctx = (
                f"{rate_limited_queries}/{len(self.queries)} search, {diag.detail_429_count} detail"
            )
            msg = (
                f"HTTP 429 on {rate_limited_queries}/{len(self.queries)} search query(ies), "
                f"{diag.detail_429_count} detail request(s)."
            )
            chosen_diag = (
                last_search_429_diag
                or last_detail_429_diag
                or build_error_diagnostic(
                    portal_name=self.name,
                    error_category=STATUS_RATE_LIMITED,
                    url=self.SEARCH_API_URL,
                    http_status=429,
                    ip_family="default",
                    phase="search" if rate_limited_queries > 0 else "detail",
                    partial_context=partial_ctx,
                    note=msg,
                )
            )
            chosen_diag.error_category = STATUS_RATE_LIMITED
            chosen_diag.partial_context = partial_ctx
            self.set_diagnostic_status(
                STATUS_RATE_LIMITED,
                msg,
                http_status=429,
                error_diagnostic=chosen_diag,
            )
        elif diag.detail_429_count == 1:
            note = (
                f"HTTP 429 on 0/{len(self.queries)} search query(ies), "
                f"1 detail request(s); fell back to card snippets."
            )
            self.logger.warning(
                f"LinkedIn transient detail HTTP 429 ({note}) — keeping portal non-degraded."
            )
            if any_success:
                diag.http_status = 200
            self.finalize_diagnostic(
                empty_confirmed=any_success and diag.raw_count == 0,
                note=note,
            )
        else:
            self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)

        return found_jobs
