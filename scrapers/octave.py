import html
import urllib.parse
from typing import List, Set
import requests
from bs4 import BeautifulSoup

from scrapers.base import BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
from config.settings import DEFAULT_HEADERS


class OctaveScraper(BaseScraper):
    """Static HTML scraper for OCTAVE Careers."""

    URL = "https://www.octave.lk/our-careers/"
    COMPANY = "OCTAVE"

    def __init__(self):
        super().__init__(self.COMPANY)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        detail_fetches = 0

        try:
            response = requests.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for card in soup.select("div.career"):
                desig_el = card.select_one(".desig") or card.find(["h2", "h3", "h4", "h5"])
                link_el = card.find("a", href=True)
                if not desig_el or not link_el:
                    continue

                title = clean_text(html.unescape(desig_el.get_text(" ", strip=True)))
                if not title:
                    continue

                job_url = urllib.parse.urljoin(self.URL, link_el["href"].strip())
                if not job_url or job_url in seen_urls:
                    continue

                if is_relevant_job(title):
                    seen_urls.add(job_url)
                    found_jobs.append(
                        Job(
                            title=title,
                            company=self.COMPANY,
                            url=job_url,
                            source=self.name,
                        )
                    )
                    continue

                if not is_early_career_candidate(title):
                    continue

                details = ""
                if job_url != self.URL and detail_fetches < self.max_detail_fetches:
                    detail_fetches += 1
                    details = self.fetch_detail_text(job_url, listing_html=listing_html)

                job = self.build_classified_job(
                    title=title,
                    company=self.COMPANY,
                    url=job_url,
                    source=self.name,
                    details=details,
                )
                if job:
                    seen_urls.add(job_url)
                    found_jobs.append(job)

        except requests.RequestException as e:
            self.logger.error(f"OCTAVE scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"OCTAVE parsing error: {e}")

        return found_jobs
