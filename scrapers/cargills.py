import html
from typing import List, Set

from scrapers import http_client
from scrapers.base import (
    STATUS_API_ERROR,
    STATUS_NETWORK_ERROR,
    BaseScraper,
    extract_dict_details,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class CargillsScraper(BaseScraper):
    """
    Scrapes job postings from Cargills Ceylon via their PeoplesHR
    vacancy JSON API.
    """

    BASE_URL = "https://careerscargills.peopleshr.com/"
    API_URL = "https://careerscargills.peopleshr.com/Home/GetVacanciesToApply"
    DETAIL_BASE_URL = "https://careerscargills.peopleshr.com/Advertisements/ViewAdvertisementDetails"
    DEFAULT_COMPANY = "Cargills Ceylon"

    def __init__(self):
        super().__init__("Cargills")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        try:
            session = http_client.create_session()
            # Warm session cookies from the landing page before calling the JSON endpoint
            try:
                session.get(self.BASE_URL, headers=DEFAULT_HEADERS, timeout=15)
            except http_client.RequestException as warm_err:
                self.logger.warning(f"Cargills session warm-up failed: {warm_err}")

            headers = http_client.sanitize_headers({
                **DEFAULT_HEADERS,
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": self.BASE_URL,
            })
            response = session.get(self.API_URL, headers=headers, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            data = response.json()

            if not isinstance(data, dict):
                self.logger.error("Cargills PeoplesHR API returned non-dict payload.")
                self.set_diagnostic_status(
                    STATUS_API_ERROR,
                    "Unexpected non-JSON-object payload.",
                    http_status=response.status_code,
                )
                return []

            status_info = data.get("Status") if isinstance(data.get("Status"), dict) else {}
            is_successful = status_info.get("IsSuccessfull")
            status_msg = clean_text(str(status_info.get("Message") or ""))
            vacancies = data.get("Vacancys")
            has_metadata = bool(data.get("JobTypes") or data.get("FunctionalRoles"))

            if not isinstance(vacancies, list):
                self.logger.error("Cargills PeoplesHR API missing 'Vacancys' list.")
                self.set_diagnostic_status(
                    STATUS_API_ERROR,
                    status_msg or "Missing 'Vacancys' list in API response.",
                    http_status=response.status_code,
                )
                return []

            if not vacancies:
                # PeoplesHR returns IsSuccessfull=false with JobTypes populated when there are simply 0 vacancies.
                if is_successful is False and not has_metadata:
                    self.logger.warning(
                        f"Cargills PeoplesHR API reported unsuccessful status: {status_msg or 'unknown error'}"
                    )
                    self.set_diagnostic_status(
                        STATUS_API_ERROR,
                        status_msg or "API returned IsSuccessfull=false without portal metadata.",
                        http_status=response.status_code,
                    )
                    return []
                self.logger.info("Cargills PeoplesHR API returned 0 active postings.")
                self.finalize_diagnostic(
                    empty_confirmed=True,
                    note="PeoplesHR API returned 0 active postings.",
                )
                return []

            for item in vacancies:
                if not isinstance(item, dict):
                    continue
                title = clean_text(html.unescape(str(item.get("Vacancy") or "")))
                if not title:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                adv_id = item.get("AdvId")
                job_url = (
                    f"{self.DETAIL_BASE_URL}/{adv_id}"
                    if adv_id is not None and str(adv_id).strip()
                    else self.BASE_URL
                )
                if job_url in seen_urls:
                    diag.record_skip("duplicate")
                    continue
                seen_urls.add(job_url)

                company = (
                    clean_text(html.unescape(str(item.get("BizUnit") or "")))
                    or self.DEFAULT_COMPANY
                )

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

                details = extract_dict_details(
                    item, ("AdvertismentDesc", "Description", "CorporateTitle")
                )
                if not details and job_url != self.BASE_URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(job_url, session=session)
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

        except http_client.RequestException as e:
            self.logger.error(f"Cargills scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"Cargills parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic(empty_confirmed=diag.raw_count == 0 and diag.http_status == 200)
        return found_jobs
