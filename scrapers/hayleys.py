import requests
from typing import List, Set

from scrapers.base import BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class HayleysScraper(BaseScraper):
    """
    Scrapes job postings from Hayleys Group via their Oracle Cloud HCM
    Candidate Experience REST API.
    """

    BASE_API_URL = (
        "https://emdm.fa.ap1.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    )
    JOB_BASE_URL = (
        "https://emdm.fa.ap1.oraclecloud.com/hcmUI/CandidateExperience/en/sites/hayleys-careers/job"
    )

    def __init__(self):
        super().__init__("Hayleys")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_ids: Set[str] = set()

        headers = dict(DEFAULT_HEADERS)
        headers["ora-irc-language"] = "en"
        headers["Accept"] = "application/json"

        limit = 100
        offset = 0
        has_more = True

        while has_more:
            try:
                url = (
                    f"{self.BASE_API_URL}?onlyData=true&expand=requisitionList.workLocation"
                    f"&finder=findReqs;siteNumber=CX_23001,limit={limit},offset={offset},sortBy=POSTING_DATES_DESC"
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
                    if not title or not is_relevant_job(title):
                        continue

                    employer = (
                        clean_text(req.get("LegalEmployer") or "")
                        or clean_text(req.get("Organization") or "")
                        or clean_text(req.get("BusinessUnit") or "")
                        or "Hayleys Group"
                    )

                    job_url = f"{self.JOB_BASE_URL}/{job_id_str}"

                    found_jobs.append(
                        Job(
                            title=title,
                            company=employer,
                            url=job_url,
                            source=self.name,
                        )
                    )

                total_count = container.get("TotalJobsCount", 0)
                offset += limit
                has_more = offset < total_count and len(requisitions) == limit

            except requests.RequestException as e:
                self.logger.error(f"Hayleys API request failed (offset {offset}): {e}")
                break
            except Exception as e:
                self.logger.error(f"Hayleys parsing error (offset {offset}): {e}")
                break

        return found_jobs
