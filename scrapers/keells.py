import urllib.parse
import requests
from bs4 import BeautifulSoup
from typing import List, Set

from scrapers.base import BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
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
        detail_fetches = 0

        offset = 0
        page_count = 0

        while page_count < self.max_pages:
            try:
                if offset == 0:
                    url = f"{self.ALL_JOBS_URL}/"
                else:
                    url = f"{self.ALL_JOBS_URL}/{offset}/?q=&sortColumn=referencedate&sortDirection=desc"

                response = requests.get(url, headers=DEFAULT_HEADERS, timeout=25)
                response.raise_for_status()
                listing_html = response.text if isinstance(response.text, str) else ""

                soup = BeautifulSoup(response.text, "html.parser")
                table = soup.find("table")
                if not table:
                    break

                # The first 2 rows are table headers; job rows follow
                rows = table.find_all("tr")
                job_rows = [r for r in rows if r.find("td")]
                if not job_rows:
                    break

                for row in job_rows:
                    link = row.find("a", href=True)
                    if not link:
                        continue

                    raw_title = link.get_text(strip=True)
                    title = clean_text(raw_title)
                    if not title:
                        continue

                    href = link["href"].strip()
                    job_url = urllib.parse.urljoin(self.BASE_URL, href)
                    if job_url in seen_urls:
                        continue

                    tds = row.find_all("td")
                    department = (
                        clean_text(tds[2].get_text(strip=True))
                        if len(tds) > 2 and clean_text(tds[2].get_text(strip=True))
                        else "John Keells Group"
                    )

                    if is_relevant_job(title):
                        seen_urls.add(job_url)
                        found_jobs.append(
                            Job(
                                title=title,
                                company=department,
                                url=job_url,
                                source=self.name,
                            )
                        )
                        continue

                    if not is_early_career_candidate(title):
                        continue

                    details = ""
                    if detail_fetches < self.max_detail_fetches:
                        detail_fetches += 1
                        details = self.fetch_detail_text(job_url, listing_html=listing_html)

                    job = self.build_classified_job(
                        title=title,
                        company=department,
                        url=job_url,
                        source=self.name,
                        details=details,
                    )
                    if job:
                        seen_urls.add(job_url)
                        found_jobs.append(job)

                offset += 10
                page_count += 1

            except requests.RequestException as e:
                self.logger.error(f"Keells scrape request failed (offset {offset}): {e}")
                break
            except Exception as e:
                self.logger.error(f"Keells parsing error (offset {offset}): {e}")
                break

        return found_jobs
