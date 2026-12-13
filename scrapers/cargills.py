import html
from typing import List, Set
import requests

from scrapers.base import BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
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
        detail_fetches = 0

        try:
            headers = {
                **DEFAULT_HEADERS,
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": self.BASE_URL,
            }
            response = requests.get(self.API_URL, headers=headers, timeout=20)
            response.raise_for_status()
            data = response.json()

            vacancies = data.get("Vacancys") or []
            if not isinstance(vacancies, list) or not vacancies:
                self.logger.info("Cargills PeoplesHR API returned 0 active postings.")
                return []

            for item in vacancies:
                if not isinstance(item, dict):
                    continue
                title = clean_text(html.unescape(str(item.get("Vacancy") or "")))
                if not title:
                    continue

                adv_id = item.get("AdvId")
                job_url = (
                    f"{self.DETAIL_BASE_URL}/{adv_id}"
                    if adv_id is not None and str(adv_id).strip()
                    else self.BASE_URL
                )
                if job_url in seen_urls:
                    continue

                company = (
                    clean_text(html.unescape(str(item.get("BizUnit") or "")))
                    or self.DEFAULT_COMPANY
                )

                if is_relevant_job(title):
                    seen_urls.add(job_url)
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

                details = extract_dict_details(
                    item, ("AdvertismentDesc", "Description", "CorporateTitle")
                )
                if not details and job_url != self.BASE_URL and detail_fetches < self.max_detail_fetches:
                    detail_fetches += 1
                    details = self.fetch_detail_text(job_url)

                job = self.build_classified_job(
                    title=title,
                    company=company,
                    url=job_url,
                    source=self.name,
                    details=details,
                )
                if job:
                    seen_urls.add(job_url)
                    found_jobs.append(job)

        except requests.RequestException as e:
            self.logger.error(f"Cargills scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"Cargills parsing error: {e}")

        return found_jobs
