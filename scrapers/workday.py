import time
import requests
from typing import List, Dict, Any, Tuple

from scrapers.base import (
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    extract_dict_details,
    extract_html_detail_text,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class WorkdayScraper(BaseScraper):
    """Scrapes Workday-based career portals (LSEG and Sysco LABS)."""

    # Consolidated queries keep request counts low to avoid HTTP 429 rate limiting.
    CONSOLIDATED_QUERIES = ["intern", "trainee", "graduate"]

    TENANTS = [
        {
            "company": "LSEG",
            "source": "LSEG (Workday)",
            "api_url": "https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/jobs",
            "base_url": "https://lseg.wd3.myworkdayjobs.com/Careers",
            "applied_facets": {},
            "queries": ["", *CONSOLIDATED_QUERIES],
            "max_pages": 2,
        },
        {
            "company": "Sysco LABS",
            "source": "Sysco LABS (Workday)",
            "api_url": "https://wd5.myworkdaysite.com/wday/cxs/sysco/syscocareers/jobs",
            "base_url": "https://wd5.myworkdaysite.com/en-US/recruiting/sysco/syscocareers",
            "applied_facets": {
                "locations": ["b014cc62fe6601b8d666502cd5287f36"]  # Sri Lanka
            },
            "queries": [""],
            "max_pages": 3,
        },
    ]

    def __init__(self, max_retries: int = 2, request_delay: float = 0.5):
        super().__init__("Workday (LSEG & Sysco LABS)")
        self.max_retries = max_retries
        self.request_delay = request_delay

    @staticmethod
    def _extract_workday_detail(data: Any) -> str:
        if not isinstance(data, dict) or "jobPostingInfo" not in data:
            return ""
        info = data.get("jobPostingInfo") or {}
        if not isinstance(info, dict):
            return ""
        return extract_html_detail_text(info.get("jobDescription", ""))

    def _post_with_retry(self, api_url: str, headers: dict, payload: dict) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                time.sleep(self.request_delay * (2 ** attempt))
            try:
                response = requests.post(api_url, headers=headers, json=payload, timeout=25)
                if response.status_code == 429:
                    self.last_diagnostic.http_status = 429
                    if attempt < self.max_retries:
                        self.logger.warning(
                            f"Workday HTTP 429 for {api_url} (attempt {attempt + 1}/{self.max_retries + 1}), backing off."
                        )
                        continue
                    response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_exc = exc
                resp = getattr(exc, "response", None)
                if getattr(resp, "status_code", None) == 429 and attempt < self.max_retries:
                    self.last_diagnostic.http_status = 429
                    continue
                raise
        if last_exc:
            raise last_exc
        raise requests.RequestException(f"Workday request failed for {api_url}")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        pending_candidates: List[Tuple[int, dict, str, str, str, str, str, str]] = []
        diag = self.reset_diagnostic()
        any_success = False
        saw_rate_limit = False

        headers = {
            **DEFAULT_HEADERS,
            "Content-Type": "application/json",
        }

        for tenant in self.TENANTS:
            company_name = tenant["company"]
            source_name = tenant["source"]
            api_url = tenant["api_url"]
            base_url = tenant["base_url"]
            applied_facets = tenant["applied_facets"]
            queries = tenant["queries"]
            max_pages = tenant.get("max_pages", 2)
            detail_api_base = api_url[:-5] if api_url.endswith("/jobs") else api_url
            tenant_rate_limited = False

            for query in queries:
                if tenant_rate_limited:
                    break
                for page in range(max_pages):
                    if self.request_delay > 0 and (query != queries[0] or page > 0):
                        time.sleep(self.request_delay)
                    try:
                        payload: Dict[str, Any] = {
                            "appliedFacets": applied_facets,
                            "limit": 20,
                            "offset": page * 20,
                            "searchText": query,
                        }

                        response = self._post_with_retry(api_url, headers, payload)
                        diag.http_status = response.status_code
                        response.raise_for_status()
                        any_success = True
                        data = response.json()

                        job_postings = data.get("jobPostings", [])
                        if not job_postings:
                            break

                        for posting in job_postings:
                            raw_title = clean_text(posting.get("title", ""))
                            external_path = posting.get("externalPath", "")
                            bullet_fields = posting.get("bulletFields", [])
                            location_str = clean_text(bullet_fields[0]) if bullet_fields else ""

                            if not raw_title or not external_path:
                                diag.record_skip("incomplete")
                                continue

                            diag.raw_count += 1
                            job_url = f"{base_url}{external_path}"
                            if job_url in seen_urls:
                                diag.record_skip("duplicate")
                                continue
                            seen_urls.add(job_url)

                            display_title = (
                                f"{raw_title} ({location_str})"
                                if location_str and location_str not in raw_title
                                else raw_title
                            )

                            if is_relevant_job(raw_title):
                                job = Job(
                                    title=display_title,
                                    company=company_name,
                                    url=job_url,
                                    source=source_name,
                                )
                                found_jobs.append(job)
                                diag.record_match(job.alert_type)
                                continue

                            if not self.needs_detail_evaluation(raw_title):
                                diag.record_skip(self.classify_skip_reason(raw_title))
                                continue

                            pending_candidates.append(
                                (
                                    self.candidate_priority(raw_title),
                                    posting,
                                    raw_title,
                                    display_title,
                                    company_name,
                                    job_url,
                                    source_name,
                                    f"{detail_api_base}{external_path}",
                                )
                            )

                        total_available = data.get("total", 0)
                        if len(job_postings) < 20 or (total_available and (page + 1) * 20 >= total_available):
                            break

                    except requests.RequestException as e:
                        resp = getattr(e, "response", None)
                        status_code = getattr(resp, "status_code", None)
                        if status_code == 429:
                            saw_rate_limit = True
                            tenant_rate_limited = True
                            diag.http_status = 429
                            self.logger.warning(
                                f"Workday rate limit reached (HTTP 429) for {company_name} (query '{query}')."
                            )
                            break
                        self.logger.error(
                            f"Workday scrape failed for {company_name} (query '{query}'): {e}"
                        )
                        if not any_success:
                            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e), http_status=status_code)
                        break
                    except Exception as e:
                        self.logger.error(
                            f"Workday parsing error for {company_name} (query '{query}'): {e}"
                        )
                        if not any_success:
                            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
                        break

        pending_candidates.sort(key=lambda item: item[0])
        for (
            _,
            posting,
            raw_title,
            display_title,
            company_name,
            job_url,
            source_name,
            detail_url,
        ) in pending_candidates:
            details = extract_dict_details(posting, ("description", "jobDescription"))
            if not details:
                if diag.detail_fetches_used < self.max_detail_fetches:
                    details = self.fetch_detail_text(
                        detail_url,
                        headers=headers,
                        json_extractor=self._extract_workday_detail,
                    )
                else:
                    diag.detail_fetches_skipped_cap += 1

            job = self.build_classified_job(
                title=display_title,
                company=company_name,
                url=job_url,
                source=source_name,
                details=details,
                match_title=raw_title,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(raw_title, details=details))

        if saw_rate_limit and not any_success:
            self.set_diagnostic_status(
                STATUS_RATE_LIMITED,
                "Rate limited (HTTP 429) across queried Workday tenants.",
                http_status=429,
            )
        elif saw_rate_limit:
            self.set_diagnostic_status(
                STATUS_RATE_LIMITED,
                "Partial results collected; one or more Workday tenants returned HTTP 429.",
                http_status=429,
            )
        else:
            self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
