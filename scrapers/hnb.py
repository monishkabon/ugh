import html
from typing import List, Set
import requests

from scrapers.base import BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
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
        detail_fetches = 0

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "application/json, text/plain, */*",
        }

        for page in range(1, self.max_pages + 1):
            try:
                url = (
                    f"{self.API_URL}?page={page}&pageSize={self.page_size}"
                    f"&sortBy=SortedCreateDate+DESC&organizationId={self.ORGANIZATION_ID}"
                )
                response = requests.get(url, headers=headers, timeout=20)
                response.raise_for_status()
                data = response.json()

                jobs = data.get("jobs") if isinstance(data, dict) else None
                if not isinstance(jobs, list) or not jobs:
                    break

                for item in jobs:
                    if not isinstance(item, dict):
                        continue
                    raw_id = item.get("jobId")
                    if not raw_id:
                        continue
                    job_id_str = str(raw_id).strip()
                    if job_id_str in seen_job_ids:
                        continue
                    seen_job_ids.add(job_id_str)

                    title = clean_text(html.unescape(str(item.get("jobTitle") or "")))
                    if not title:
                        continue

                    company = (
                        clean_text(html.unescape(str(item.get("organizationName") or "")))
                        or self.DEFAULT_COMPANY
                    )
                    job_url = f"{self.JOB_BASE_URL}/{job_id_str}"

                    if is_relevant_job(title):
                        found_jobs.append(
                            Job(
                                title=title,
                                company=company,
                                url=job_url,
                                source=self.name,
                            )
                        )
                        continue

                    if not is_early_career_candidate(title):
                        continue

                    details = extract_dict_details(item, self.DETAIL_FIELDS)
                    if (
                        not details or "refer to the job advert" in details.lower()
                    ) and detail_fetches < self.max_detail_fetches:
                        detail_fetches += 1
                        fetched = self.fetch_detail_text(job_url, headers=DEFAULT_HEADERS)
                        if fetched:
                            details = " ".join(p for p in (details, fetched) if p)

                    job = self.build_classified_job(
                        title=title,
                        company=company,
                        url=job_url,
                        source=self.name,
                        details=details,
                    )
                    if job:
                        found_jobs.append(job)

                if len(jobs) < self.page_size:
                    break

            except requests.RequestException as e:
                self.logger.error(f"HNB scrape failed on page {page}: {e}")
                break
            except Exception as e:
                self.logger.error(f"HNB parsing error on page {page}: {e}")
                break

        return found_jobs
