"""Shared base scraper for Oracle Cloud HCM Candidate Experience REST APIs."""
from typing import Any, List, Set
import requests

from config.settings import DEFAULT_HEADERS
from models.job import Job
from scrapers.base import BaseScraper, extract_dict_details, extract_html_detail_text
from utils.matcher import is_early_career_candidate, is_relevant_job
from utils.text import clean_text


class OracleHcmScraper(BaseScraper):
    """Shared pagination and early-career filtering for Oracle Cloud HCM portals."""

    DETAIL_FIELDS = (
        "ShortDescriptionStr",
        "ExternalDescriptionStr",
        "DescriptionStr",
        "ExternalQualificationsStr",
        "Qualifications",
        "Experience",
        "JobLevel",
    )

    def __init__(
        self,
        name: str,
        base_api_url: str,
        job_base_url: str,
        site_number: str,
        default_company: str,
        log_label: str,
        page_limit: int = 100,
    ):
        super().__init__(name)
        self.base_api_url = base_api_url
        self.job_base_url = job_base_url
        self.site_number = site_number
        self.default_company = default_company
        self.log_label = log_label
        self.page_limit = page_limit

    def _extract_detail_json(self, data: Any) -> str:
        if not isinstance(data, dict) or "items" in data or "requisitionList" in data:
            return ""
        parts = [
            extract_html_detail_text(data.get(field, ""))
            for field in (
                "ShortDescriptionStr",
                "ExternalDescriptionStr",
                "ExternalQualificationsStr",
                "DescriptionStr",
            )
            if isinstance(data.get(field), str)
        ]
        return " ".join(p for p in parts if p)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_ids: Set[str] = set()
        detail_fetches = 0

        headers = dict(DEFAULT_HEADERS)
        headers["ora-irc-language"] = "en"
        headers["Accept"] = "application/json"

        limit = self.page_limit
        offset = 0
        has_more = True

        while has_more:
            try:
                url = (
                    f"{self.base_api_url}?onlyData=true&expand=requisitionList.workLocation"
                    f"&finder=findReqs;siteNumber={self.site_number},limit={limit},offset={offset},sortBy=POSTING_DATES_DESC"
                )
                response = requests.get(url, headers=headers, timeout=25)
                response.raise_for_status()
                data = response.json()

                items = data.get("items", [])
                if not items:
                    break

                container = items[0]
                requisitions = container.get("requisitionList", [])
                if not requisitions:
                    break

                for req in requisitions:
                    raw_id = req.get("Id")
                    if not raw_id:
                        continue

                    job_id_str = str(raw_id).strip()
                    if job_id_str in seen_ids:
                        continue
                    seen_ids.add(job_id_str)

                    raw_title = req.get("Title") or ""
                    title = clean_text(raw_title)
                    if not title:
                        continue

                    employer = (
                        clean_text(req.get("LegalEmployer") or "")
                        or clean_text(req.get("Organization") or "")
                        or clean_text(req.get("BusinessUnit") or "")
                        or self.default_company
                    )
                    job_url = f"{self.job_base_url}/{job_id_str}"

                    if is_relevant_job(title):
                        found_jobs.append(
                            Job(
                                title=title,
                                company=employer,
                                url=job_url,
                                source=self.name,
                            )
                        )
                        continue

                    if not is_early_career_candidate(title):
                        continue

                    details = extract_dict_details(req, self.DETAIL_FIELDS)
                    if not details and detail_fetches < self.max_detail_fetches:
                        detail_fetches += 1
                        details = self.fetch_detail_text(
                            f"{self.base_api_url}/{job_id_str}?onlyData=true",
                            headers=headers,
                            json_extractor=self._extract_detail_json,
                        )

                    job = self.build_classified_job(
                        title=title,
                        company=employer,
                        url=job_url,
                        source=self.name,
                        details=details,
                    )
                    if job:
                        found_jobs.append(job)

                total_count = container.get("TotalJobsCount", 0)
                offset += limit
                has_more = offset < total_count and len(requisitions) == limit

            except requests.RequestException as e:
                self.logger.error(f"{self.log_label} API request failed (offset {offset}): {e}")
                break
            except Exception as e:
                self.logger.error(f"{self.log_label} parsing error (offset {offset}): {e}")
                break

        return found_jobs
