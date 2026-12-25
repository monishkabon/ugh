from bs4 import BeautifulSoup
from typing import List, Tuple

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class ITProScraper(BaseScraper):
    """Scrapes itpro.lk using the shared impersonated HTTP client and BeautifulSoup."""

    URL = "https://itpro.lk/jobs/information-technology/"

    def __init__(self):
        super().__init__("ITPro")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        diag = self.reset_diagnostic()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(response.text, "html.parser")

            job_cards = soup.find_all("article", class_="job-card")
            for card in job_cards:
                try:
                    link_el = card.find("a", href=True)
                    title_el = card.find("h2", class_="jc-title")
                    company_el = card.find("span", class_="jc-company")

                    if not link_el or not title_el:
                        diag.record_skip("incomplete")
                        continue

                    title = clean_text(title_el.text)
                    href = link_el["href"]
                    company = clean_text(company_el.text) if company_el else "Unknown Company"
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    if is_relevant_job(title):
                        job = Job(
                            title=title,
                            company=company,
                            url=href,
                            source="ITPro",
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    if not self.needs_detail_evaluation(title):
                        diag.record_skip(self.classify_skip_reason(title))
                        continue

                    pending_candidates.append(
                        (self.candidate_priority(title), title, company, href, listing_html)
                    )
                except Exception as e:
                    self.logger.debug(f"Error parsing ITPro job card: {e}")
                    diag.record_skip("incomplete")

            pending_candidates.sort(key=lambda item: item[0])
            for _, title, company, href, listing_html in pending_candidates:
                details = ""
                if href != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(href, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

                job = self.build_classified_job(
                    title=title,
                    company=company,
                    url=href,
                    source="ITPro",
                    details=details,
                )
                if job:
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(title, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"ITPro scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"ITPro parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
