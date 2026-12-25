import re
from bs4 import BeautifulSoup
from typing import List, Tuple

from scrapers import http_client
from scrapers.base import (
    STATUS_NETWORK_ERROR,
    BaseScraper,
    extract_html_detail_text,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class TopJobsScraper(BaseScraper):
    """Scrapes TopJobs.lk IT and Internship categories."""

    CATEGORY_URLS = [
        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=INK",
    ]
    _MODAL_BOILERPLATE_RE = re.compile(
        r"×?\s*Seems you have change your Email address!.*?Yes\s+No",
        re.IGNORECASE | re.DOTALL,
    )

    def __init__(self):
        super().__init__("TopJobs")

    @classmethod
    def _clean_detail_text(cls, raw_html: str) -> str:
        text = extract_html_detail_text(raw_html)
        if not text:
            return ""
        return clean_text(cls._MODAL_BOILERPLATE_RE.sub(" ", text))

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_keys = set()
        diag = self.reset_diagnostic()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []
        any_success = False

        for category_url in self.CATEGORY_URLS:
            try:
                response = http_client.get(category_url, headers=DEFAULT_HEADERS, timeout=30)
                diag.http_status = response.status_code
                response.raise_for_status()
                any_success = True
                listing_html = response.text if isinstance(response.text, str) else ""
                soup = BeautifulSoup(response.text, "html.parser")

                # TopJobs uses table rows with onclick handlers for job listings
                for tr in soup.find_all("tr", onclick=True):
                    onclick_attr = tr.get("onclick", "")
                    if "createAlert" not in onclick_attr:
                        continue
                    match = re.search(
                        r"createAlert\('([^']*)','([^']*)','([^']*)','([^']*)'",
                        onclick_attr,
                    )
                    if not match:
                        continue
                    _, ac, jc, ec = match.groups()
                    job_url = (
                        f"https://www.topjobs.lk/employer/JobAdvertismentServlet?"
                        f"ac={ac}&jc={jc}&ec={ec}&pg=applicant/vacancybyfunctionalarea.jsp"
                    )

                    title_tag = tr.find("h2")
                    company_tag = tr.find("h1")

                    title = clean_text(title_tag.get_text()) if title_tag else ""
                    company = clean_text(company_tag.get_text()) if company_tag else "TopJobs Listing"
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    dedup_key = (title.lower(), company.lower())
                    if dedup_key in seen_keys:
                        diag.record_skip("duplicate")
                        continue
                    seen_keys.add(dedup_key)

                    if is_relevant_job(title):
                        job = Job(
                            title=title,
                            company=company,
                            url=job_url,
                            source="TopJobs",
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    if not self.needs_detail_evaluation(title):
                        diag.record_skip(self.classify_skip_reason(title))
                        continue

                    pending_candidates.append(
                        (self.candidate_priority(title), title, company, job_url, listing_html)
                    )

            except http_client.RequestException as e:
                self.logger.error(f"TopJobs scrape failed for {category_url}: {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
            except Exception as e:
                self.logger.error(f"TopJobs parsing error for {category_url}: {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        # Prioritize generic-intern and explicit early-career titles before plain role titles
        pending_candidates.sort(key=lambda item: item[0])
        for _, title, company, job_url, listing_html in pending_candidates:
            details = ""
            if diag.detail_fetches_used < self.max_detail_fetches:
                raw_details = self.fetch_detail_text(job_url, listing_html=listing_html)
                if raw_details:
                    details = clean_text(self._MODAL_BOILERPLATE_RE.sub(" ", raw_details))
            else:
                diag.detail_fetches_skipped_cap += 1

            job = self.build_classified_job(
                title=title,
                company=company,
                url=job_url,
                source="TopJobs",
                details=details,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(title, details=details))

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
