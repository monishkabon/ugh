import urllib.parse
import requests
from bs4 import BeautifulSoup
from typing import List

from scrapers.base import BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
from config.settings import DEFAULT_HEADERS


class CodeGenScraper(BaseScraper):
    """Static HTML scraper for CodeGen Careers."""

    URL = "https://codegen.co.uk/careers/"

    def __init__(self):
        super().__init__("CodeGen")

    def _evaluate_candidate(
        self,
        title: str,
        job_url: str,
        listing_html: str,
        seen_urls: set,
        found_jobs: List[Job],
        detail_state: dict,
    ) -> None:
        if not title or len(title) > 200 or job_url in seen_urls:
            return

        if is_relevant_job(title):
            seen_urls.add(job_url)
            found_jobs.append(
                Job(
                    title=title,
                    company="CodeGen",
                    url=job_url,
                    source="CodeGen",
                )
            )
            return

        if not is_early_career_candidate(title):
            return

        details = ""
        if job_url != self.URL and detail_state["count"] < self.max_detail_fetches:
            detail_state["count"] += 1
            details = self.fetch_detail_text(job_url, listing_html=listing_html)

        job = self.build_classified_job(
            title=title,
            company="CodeGen",
            url=job_url,
            source="CodeGen",
            details=details,
        )
        if job:
            seen_urls.add(job_url)
            found_jobs.append(job)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        detail_state = {"count": 0}

        try:
            response = requests.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(response.text, "html.parser")

            # Look for job links or role cards
            for a in soup.find_all("a", href=True):
                href = a["href"]
                # Career role links on CodeGen: /en/company/careers/roles/... or similar
                if "careers/roles" in href or "careers" in href:
                    title = a.get("aria-label") or clean_text(a.get_text())
                    full_url = urllib.parse.urljoin(self.URL, href)
                    self._evaluate_candidate(
                        title, full_url, listing_html, seen_urls, found_jobs, detail_state
                    )

            # Also check any headings in featured roles if links were overlayed
            for heading in soup.find_all(["h3", "h4", "h5"]):
                htext = clean_text(heading.get_text())
                parent = heading.find_parent("div")
                link = parent.find("a", href=True) if parent else None
                job_url = urllib.parse.urljoin(self.URL, link["href"]) if link else self.URL
                self._evaluate_candidate(
                    htext, job_url, listing_html, seen_urls, found_jobs, detail_state
                )

        except requests.RequestException as e:
            self.logger.error(f"CodeGen static scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"CodeGen parsing error: {e}")

        return found_jobs
