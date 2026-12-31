import html
import time
from typing import List, Set

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class HnbScraper(BaseScraper):
    """
    Scrapes job postings from Hatton National Bank (HNB) via the XpressJobs
    organization API backing hnb.lk/about-us/careers/current-openings.
    """

    API_URL = "https://xpress.jobs/api/jobs/organizationJobs"
    JOB_BASE_URL = "https://xpress.jobs/jobs/view"
    ORGANIZATION_ID = 1379
    DEFAULT_COMPANY = "Hatton National Bank PLC"
    DETAIL_FIELDS = (
        "overview",
        "description",
        "jobDescription",
        "summary",
        "shortDescription",
        "experience",
        "qualifications",
        "requirements",
    )

    def __init__(self, max_pages: int = 5, page_size: int = 50):
        super().__init__("HNB")
        self.max_pages = max_pages
        self.page_size = page_size

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_job_ids: Set[str] = set()
        diag = self.reset_diagnostic()
        any_success = False

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "application/json, text/plain, */*",
        }

        for page in range(1, self.max_pages + 1):
            url = (
                f"{self.API_URL}?page={page}&pageSize={self.page_size}"
                f"&sortBy=SortedCreateDate+DESC&organizationId={self.ORGANIZATION_ID}"
            )
            req_start = time.monotonic()
            response = None
            egress_mode = diag.egress_mode or http_client.EGRESS_DIRECT
            egress_trail = diag.egress_trail or ""
            try:
                egress_res = self.egress_get(url, headers=headers, timeout=20)
                egress_mode = egress_res.egress_mode
                egress_trail = egress_res.egress_trail
                if egress_res.exc is not None:
                    raise egress_res.exc
                response = egress_res.response
                diag.http_status = response.status_code
                self.raise_for_status(response, url=url)
                any_success = True
                data = response.json()

                jobs = data.get("jobs") if isinstance(data, dict) else None
                if not isinstance(jobs, list) or not jobs:
                    break

                for item in jobs:
                    if not isinstance(item, dict):
                        continue
                    raw_id = item.get("jobId")
                    if not raw_id:
                        diag.record_skip("incomplete")
                        continue
                    job_id_str = str(raw_id).strip()
                    if job_id_str in seen_job_ids:
                        diag.record_skip("duplicate")
                        continue
                    seen_job_ids.add(job_id_str)

                    title = clean_text(html.unescape(str(item.get("jobTitle") or "")))
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    company = (
                        clean_text(html.unescape(str(item.get("organizationName") or "")))
                        or self.DEFAULT_COMPANY
                    )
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

                    details = extract_dict_details(item, self.DETAIL_FIELDS)
                    if not details or "refer to the job advert" in details.lower():
                        if diag.detail_fetches_used < self.max_detail_fetches:
                            fetched = self.fetch_detail_text(job_url, headers=DEFAULT_HEADERS)
                            if fetched:
                                details = " ".join(p for p in (details, fetched) if p)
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

                if len(jobs) < self.page_size:
                    break

            except http_client.RequestException as e:
                elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.error(f"HNB scrape failed on page {page}: {e}")
                if not any_success:
                    self.record_error_diagnostic(
                        STATUS_NETWORK_ERROR,
                        response=getattr(e, "response", None) or response,
                        exc=e,
                        url=url,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="listing",
                        egress_mode=egress_mode,
                        egress_trail=egress_trail,
                    )
                break
            except Exception as e:
                elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.error(f"HNB parsing error on page {page}: {e}")
                if not any_success:
                    self.record_error_diagnostic(
                        STATUS_NETWORK_ERROR,
                        response=getattr(e, "response", None) or response,
                        exc=e,
                        url=url,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="parse",
                        egress_mode=egress_mode,
                        egress_trail=egress_trail,
                    )
                break

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
