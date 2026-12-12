import urllib.parse
import requests
from typing import List, Set

from scrapers.base import BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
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
        detail_state = {"count": 0}

        headers = dict(DEFAULT_HEADERS)
        headers["Accept"] = "application/json, text/plain, */*"

        # 1. Fetch latest general job pages
        for page in range(1, self.max_recent_pages + 1):
            url = f"{self.BASE_SEARCH_URL}?page={page}&pageSize=100&sortBy=SortedCreateDate+DESC"
            self._fetch_and_parse(url, headers, seen_job_ids, found_jobs, detail_state)

        # 2. Fetch keyword-targeted queries to catch internships and early-career roles beyond recent pages
        for kw in self.EARLY_CAREER_KEYWORDS:
            encoded_kw = urllib.parse.quote_plus(kw)
            url = f"{self.BASE_SEARCH_URL}?page=1&pageSize=100&keyword={encoded_kw}&sortBy=SortedCreateDate+DESC"
            self._fetch_and_parse(url, headers, seen_job_ids, found_jobs, detail_state)

        return found_jobs

    def _fetch_and_parse(
        self,
        url: str,
        headers: dict,
        seen_job_ids: Set[str],
        found_jobs: List[Job],
        detail_state: dict,
    ) -> None:
        try:
            response = requests.get(url, headers=headers, timeout=25)
            response.raise_for_status()
            data = response.json()

            if not isinstance(data, list):
                self.logger.warning(f"Unexpected response format from {url}: {type(data)}")
                return

            for item in data:
                raw_id = item.get("jobId")
                if not raw_id:
                    continue

                job_id_str = str(raw_id).strip()
                if job_id_str in seen_job_ids:
                    continue
                seen_job_ids.add(job_id_str)

                raw_title = item.get("jobTitle") or ""
                title = clean_text(raw_title)
                if not title:
                    continue

                company = clean_text(item.get("organizationName") or "XpressJobs Listing")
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
                if not details and detail_state["count"] < self.max_detail_fetches:
                    detail_state["count"] += 1
                    details = self.fetch_detail_text(
                        job_url,
                        headers=DEFAULT_HEADERS,
                    )

                job = self.build_classified_job(
                    title=title,
                    company=company,
                    url=job_url,
                    source=self.name,
                    details=details,
                )
                if job:
                    found_jobs.append(job)

        except requests.RequestException as e:
            self.logger.error(f"Request failed for XpressJobs URL {url}: {e}")
        except Exception as e:
            self.logger.error(f"Error parsing XpressJobs data from {url}: {e}")
