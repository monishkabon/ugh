from typing import Any, List, Tuple

from scrapers import http_client
from scrapers.base import (
    STATUS_NETWORK_ERROR,
    BaseScraper,
    extract_dict_details,
    extract_html_detail_text,
)
from models.job import ALERT_TYPE_INTERNSHIP, Job
from utils.text import clean_text
from utils.matcher import is_relevant_job, matches_role
from config.settings import DEFAULT_HEADERS


class SmartRecruitersScraper(BaseScraper):
    """Scrapes IFS careers (including IGT1) via the SmartRecruiters public API, filtered to Sri Lanka or remote."""

    BASE_API_URL = "https://api.smartrecruiters.com/v1/companies/IFS1/postings"
    SRI_LANKA_CITIES = frozenset({"colombo", "port city", "kandy", "galle"})

    def __init__(self):
        super().__init__("IFS (SmartRecruiters)")

    @classmethod
    def _is_lanka_or_remote(cls, posting: dict) -> bool:
        location = posting.get("location") or {}
        if not isinstance(location, dict):
            return False
        if location.get("remote") is True:
            return True

        country = clean_text(str(location.get("country") or "")).lower()
        region = clean_text(str(location.get("region") or "")).lower()
        city = clean_text(str(location.get("city") or "")).lower()
        full_location = clean_text(str(location.get("fullLocation") or "")).lower()

        if country in {"lk", "sri lanka"}:
            return True
        if "sri lanka" in region or "sri lanka" in full_location:
            return True
        if any(loc_city in city or loc_city in full_location for loc_city in cls.SRI_LANKA_CITIES):
            return True
        if "remote" in city or "remote" in full_location:
            return True
        return False

    @staticmethod
    def _extract_posting_detail(data: Any) -> str:
        if not isinstance(data, dict) or "content" in data:
            return ""
        parts = [extract_dict_details(data, ("description",))]
        sections = (data.get("jobAd") or {}).get("sections", {})
        if isinstance(sections, dict):
            for sec_name in ("qualifications", "jobDescription", "additionalInformation"):
                sec = sections.get(sec_name)
                if isinstance(sec, dict) and isinstance(sec.get("text"), str):
                    cleaned = extract_html_detail_text(sec["text"])
                    if cleaned:
                        parts.append(cleaned)
        return " ".join(p for p in parts if p)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        offset = 0
        limit = 100
        has_more = True
        diag = self.reset_diagnostic()
        any_success = False
        pending_candidates: List[Tuple[int, dict, str, str, str, str, str]] = []

        try:
            while has_more:
                api_url = f"{self.BASE_API_URL}?offset={offset}&limit={limit}"
                response = http_client.get(api_url, headers=DEFAULT_HEADERS, timeout=30)
                diag.http_status = response.status_code
                response.raise_for_status()
                any_success = True
                data = response.json()

                postings = data.get("content", [])
                if not postings:
                    break

                for posting in postings:
                    if not self._is_lanka_or_remote(posting):
                        continue

                    raw_title = clean_text(posting.get("name", ""))
                    job_id = posting.get("id", "")
                    company_name = clean_text(
                        posting.get("company", {}).get("name", "IFS")
                    )
                    location = posting.get("location", {})
                    city = clean_text(location.get("city", ""))

                    if not raw_title or not job_id:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    job_url = f"https://careers.smartrecruiters.com/IFS1/{job_id}"
                    if city:
                        display_title = f"{raw_title} ({city})"
                    elif location.get("remote") is True:
                        display_title = f"{raw_title} (Remote)"
                    else:
                        display_title = raw_title

                    if is_relevant_job(raw_title):
                        job = Job(
                            title=display_title,
                            company=company_name,
                            url=job_url,
                            source="IFS (SmartRecruiters)",
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    inline_details = extract_dict_details(posting, ("description", "qualifications"))
                    if "employment type: intern" in inline_details.lower():
                        if matches_role(raw_title):
                            job = Job(
                                title=display_title,
                                company=company_name,
                                url=job_url,
                                source="IFS (SmartRecruiters)",
                                alert_type=ALERT_TYPE_INTERNSHIP,
                            )
                            found_jobs.append(job)
                            diag.record_match(job.alert_type)
                        else:
                            diag.record_skip("non_role")
                        continue

                    if not self.needs_detail_evaluation(raw_title):
                        diag.record_skip(self.classify_skip_reason(raw_title))
                        continue

                    lower_inline = inline_details.lower()
                    if any(
                        disqual in lower_inline
                        for disqual in (
                            "experience level: mid-senior",
                            "experience level: senior",
                            "experience level: director",
                            "experience level: executive",
                        )
                    ):
                        diag.record_skip("senior")
                        continue

                    pending_candidates.append(
                        (
                            self.candidate_priority(raw_title),
                            posting,
                            job_id,
                            raw_title,
                            display_title,
                            company_name,
                            job_url,
                        )
                    )

                total_count = data.get("totalFound", 0)
                offset += limit
                has_more = offset < total_count

            pending_candidates.sort(key=lambda item: item[0])
            for _, posting, job_id, raw_title, display_title, company_name, job_url in pending_candidates:
                inline_details = extract_dict_details(posting, ("description", "qualifications"))
                detail_text = ""
                if "jobAd" in posting:
                    detail_text = self._extract_posting_detail(posting)
                elif diag.detail_fetches_used < self.max_detail_fetches:
                    detail_text = self.fetch_detail_text(
                        f"{self.BASE_API_URL}/{job_id}",
                        json_extractor=self._extract_posting_detail,
                    )
                else:
                    diag.detail_fetches_skipped_cap += 1

                combined_details = " ".join(p for p in (inline_details, detail_text) if p)
                job = self.build_classified_job(
                    title=display_title,
                    company=company_name,
                    url=job_url,
                    source="IFS (SmartRecruiters)",
                    details=combined_details,
                    match_title=raw_title,
                )
                if job:
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(raw_title, details=combined_details))

        except http_client.RequestException as e:
            self.logger.error(f"IFS SmartRecruiters scrape failed: {e}")
            if not any_success:
                self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"IFS SmartRecruiters parsing error: {e}")
            if not any_success:
                self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
