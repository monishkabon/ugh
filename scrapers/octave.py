import html
import urllib.parse
from typing import List, Set
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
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
        diag = self.reset_diagnostic()

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for card in soup.select("div.career"):
                desig_el = card.select_one(".desig") or card.find(["h2", "h3", "h4", "h5"])
                link_el = card.find("a", href=True)
                if not desig_el or not link_el:
                    diag.record_skip("incomplete")
                    continue

                title = clean_text(html.unescape(desig_el.get_text(" ", strip=True)))
                if not title:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                job_url = urllib.parse.urljoin(self.URL, link_el["href"].strip())
                if not job_url or job_url in seen_urls:
                    diag.record_skip("duplicate")
                    continue

                if is_relevant_job(title):
                    seen_urls.add(job_url)
                    job = Job(
                        title=title,
                        company=self.COMPANY,
                        url=job_url,
                        source=self.name,
                    )
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                    continue

                if not self.needs_detail_evaluation(title):
                    diag.record_skip(self.classify_skip_reason(title))
                    continue

                details = ""
                if job_url != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(job_url, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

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
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(title, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"OCTAVE scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"OCTAVE parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
