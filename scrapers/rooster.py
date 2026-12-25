from typing import List

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class RoosterScraper(BaseScraper):
    """Fast REST API scraper for rooster.jobs (replaces heavy Playwright browser)."""

    SEARCH_API_URL = "https://api.rooster.jobs/jobSearch/jobs/search"
    SEARCH_QUERIES = ["intern", "trainee", "graduate", "junior", "associate", "entry level"]
    DETAIL_FIELDS = (
        "description",
        "requirements",
        "qualifications",
        "experience",
        "summary",
        "job_description",
    )

    def __init__(self):
        super().__init__("Rooster")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        diag = self.reset_diagnostic()
        any_success = False

        headers = {
            **DEFAULT_HEADERS,
            "Content-Type": "application/json",
            "Referer": "https://rooster.jobs/",
        }

        for query in self.SEARCH_QUERIES:
            try:
                payload = {
                    "query": [query],
                    "limit": 50,
                    "page": 1,
                    "filters": {},
                }
                response = http_client.post(
                    self.SEARCH_API_URL, headers=headers, json=payload, timeout=15
                )
                diag.http_status = response.status_code
                response.raise_for_status()
                any_success = True
                data = response.json()

                job_items = data.get("body", {}).get("data", [])
                for item in job_items:
                    title = clean_text(item.get("title", ""))
                    item_id = item.get("id")
                    if not title or not item_id:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    company = clean_text(item.get("company_name") or "Unknown Company")
                    job_url = f"https://rooster.jobs/jobs/{item_id}"

                    if job_url in seen_urls:
                        diag.record_skip("duplicate")
                        continue
                    seen_urls.add(job_url)

                    if is_relevant_job(title):
                        job = Job(
                            title=title,
                            company=company,
                            url=job_url,
                            source="Rooster",
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    if not self.needs_detail_evaluation(title):
                        diag.record_skip(self.classify_skip_reason(title))
                        continue

                    details = extract_dict_details(item, self.DETAIL_FIELDS)
                    job = self.build_classified_job(
                        title=title,
                        company=company,
                        url=job_url,
                        source="Rooster",
                        details=details,
                    )
                    if job:
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                    else:
                        diag.record_skip(self.classify_skip_reason(title, details=details))

            except http_client.RequestException as e:
                self.logger.error(f"Rooster API scrape failed for query '{query}': {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
            except Exception as e:
                self.logger.error(f"Rooster parsing error for query '{query}': {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
