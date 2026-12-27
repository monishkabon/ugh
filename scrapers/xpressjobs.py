import time
import urllib.parse
from typing import List, Set, Tuple

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class XpressJobsScraper(BaseScraper):
    """
    Scrapes job postings from XpressJobs via their public JSON API.
    Retrieves recent job listings as well as targeted internship and early-career queries.
    """

    BASE_SEARCH_URL = "https://xpress.jobs/api/jobs/searchJobs"
    JOB_BASE_URL = "https://xpress.jobs/jobs/view"
    EARLY_CAREER_KEYWORDS = ["intern", "trainee", "graduate", "junior", "associate", "entry level"]
    DETAIL_FIELDS = (
        "description",
        "jobDescription",
        "summary",
        "shortDescription",
        "experience",
        "qualifications",
        "requirements",
    )

    def __init__(self, max_recent_pages: int = 3):
        super().__init__("XpressJobs")
        self.max_recent_pages = max_recent_pages

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_job_ids: Set[str] = set()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []
        diag = self.reset_diagnostic()
        any_success = False

        headers = dict(DEFAULT_HEADERS)
        headers["Accept"] = "application/json, text/plain, */*"

        urls = [
            f"{self.BASE_SEARCH_URL}?page={page}&pageSize=100&sortBy=SortedCreateDate+DESC"
            for page in range(1, self.max_recent_pages + 1)
        ] + [
            f"{self.BASE_SEARCH_URL}?page=1&pageSize=100&keyword={urllib.parse.quote_plus(kw)}&sortBy=SortedCreateDate+DESC"
            for kw in self.EARLY_CAREER_KEYWORDS
        ]

        for url in urls:
            if self._fetch_and_parse(url, headers, seen_job_ids, found_jobs, pending_candidates):
                any_success = True

        pending_candidates.sort(key=lambda item: item[0])
        for _, title, company, job_url, inline_details in pending_candidates:
            details = inline_details
            if not details:
                if diag.detail_fetches_used < self.max_detail_fetches:
                    details = self.fetch_detail_text(job_url, headers=DEFAULT_HEADERS)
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
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(title, details=details))

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs

    def _fetch_and_parse(
        self,
        url: str,
        headers: dict,
        seen_job_ids: Set[str],
        found_jobs: List[Job],
        pending_candidates: List[Tuple[int, str, str, str, str]],
    ) -> bool:
        diag = self.last_diagnostic
        req_start = time.monotonic()
        response = None
        try:
            response = http_client.get(url, headers=headers, timeout=25)
            diag.http_status = response.status_code
            self.raise_for_status(response, url=url)
            data = response.json()

            if not isinstance(data, list):
                self.logger.warning(f"Unexpected response format from {url}: {type(data)}")
                return False

            for item in data:
                raw_id = item.get("jobId")
                if not raw_id:
                    diag.record_skip("incomplete")
                    continue

                job_id_str = str(raw_id).strip()
                if job_id_str in seen_job_ids:
                    diag.record_skip("duplicate")
                    continue
                seen_job_ids.add(job_id_str)

                raw_title = item.get("jobTitle") or ""
                title = clean_text(raw_title)
                if not title:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                company = clean_text(item.get("organizationName") or "XpressJobs Listing")
                job_url = f"{self.JOB_BASE_URL}/{job_id_str}"

                if is_relevant_job(title):
                    job = Job(
                        title=title,
                        company=company,
                        url=job_url,
                        source=self.name,
                    )
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                    continue

                if not self.needs_detail_evaluation(title):
                    diag.record_skip(self.classify_skip_reason(title))
                    continue

                inline_details = extract_dict_details(item, self.DETAIL_FIELDS)
                pending_candidates.append(
                    (self.candidate_priority(title), title, company, job_url, inline_details)
                )
            return True

        except http_client.RequestException as e:
            elapsed_ms = int((time.monotonic() - req_start) * 1000)
            self.logger.error(f"Request failed for XpressJobs URL {url}: {e}")
            if diag.raw_count == 0:
                self.record_error_diagnostic(
                    STATUS_NETWORK_ERROR,
                    response=getattr(e, "response", None) or response,
                    exc=e,
                    url=url,
                    ip_family="default",
                    elapsed_ms=elapsed_ms,
                    phase="search",
                )
            return False
        except Exception as e:
            elapsed_ms = int((time.monotonic() - req_start) * 1000)
            self.logger.error(f"Error parsing XpressJobs data from {url}: {e}")
            if diag.raw_count == 0:
                self.record_error_diagnostic(
                    STATUS_NETWORK_ERROR,
                    response=getattr(e, "response", None) or response,
                    exc=e,
                    url=url,
                    ip_family="default",
                    elapsed_ms=elapsed_ms,
                    phase="parse",
                )
            return False
