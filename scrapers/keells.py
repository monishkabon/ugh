import urllib.parse
from bs4 import BeautifulSoup
from typing import List, Set, Tuple

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class KeellsScraper(BaseScraper):
    """
    Scrapes job postings from John Keells Group via their SAP SuccessFactors portal.
    Iterates through the public job table until all listings are retrieved.
    """

    BASE_URL = "https://careers.keells.com"
    ALL_JOBS_URL = "https://careers.keells.com/go/All-Jobs/516610"

    def __init__(self, max_pages: int = 20):
        super().__init__("John Keells")
        self.max_pages = max_pages

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []
        diag = self.reset_diagnostic()
        any_success = False

        offset = 0
        page_count = 0

        while page_count < self.max_pages:
            try:
                if offset == 0:
                    url = f"{self.ALL_JOBS_URL}/"
                else:
                    url = f"{self.ALL_JOBS_URL}/{offset}/?q=&sortColumn=referencedate&sortDirection=desc"

                response = http_client.get(url, headers=DEFAULT_HEADERS, timeout=25)
                diag.http_status = response.status_code
                response.raise_for_status()
                any_success = True
                listing_html = response.text if isinstance(response.text, str) else ""

                soup = BeautifulSoup(response.text, "html.parser")
                table = soup.find("table")
                if not table:
                    break

                rows = table.find_all("tr")
                job_rows = [r for r in rows if r.find("td")]
                if not job_rows:
                    break

                for row in job_rows:
                    link = row.find("a", href=True)
                    if not link:
                        diag.record_skip("incomplete")
                        continue

                    raw_title = link.get_text(strip=True)
                    title = clean_text(raw_title)
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    href = link["href"].strip()
                    job_url = urllib.parse.urljoin(self.BASE_URL, href)
                    if job_url in seen_urls:
                        diag.record_skip("duplicate")
                        continue
                    seen_urls.add(job_url)

                    tds = row.find_all("td")
                    department = (
                        clean_text(tds[2].get_text(strip=True))
                        if len(tds) > 2 and clean_text(tds[2].get_text(strip=True))
                        else "John Keells Group"
                    )

                    if is_relevant_job(title):
                        job = Job(
                            title=title,
                            company=department,
                            url=job_url,
                            source=self.name,
                        )
                        found_jobs.append(job)
                        diag.record_match(job.alert_type)
                        continue

                    if not self.needs_detail_evaluation(title):
                        diag.record_skip(self.classify_skip_reason(title))
                        continue

                    pending_candidates.append(
                        (self.candidate_priority(title), title, department, job_url, listing_html)
                    )

                offset += 10
                page_count += 1

            except http_client.RequestException as e:
                self.logger.error(f"Keells scrape request failed (offset {offset}): {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
                break
            except Exception as e:
                self.logger.error(f"Keells parsing error (offset {offset}): {e}")
                if not any_success:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
                break

        pending_candidates.sort(key=lambda item: item[0])
        for _, title, department, job_url, listing_html in pending_candidates:
            details = ""
            if diag.detail_fetches_used < self.max_detail_fetches:
                details = self.fetch_detail_text(job_url, listing_html=listing_html)
            else:
                diag.detail_fetches_skipped_cap += 1

            job = self.build_classified_job(
                title=title,
                company=department,
                url=job_url,
                source=self.name,
                details=details,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(title, details=details))

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
