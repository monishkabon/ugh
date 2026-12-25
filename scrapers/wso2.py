import urllib.parse
from bs4 import BeautifulSoup
from typing import List, Tuple

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class WSO2Scraper(BaseScraper):
    """Static HTML scraper for WSO2 Careers (replaces heavy Playwright browser)."""

    URL = "https://wso2.com/careers"

    def __init__(self):
        super().__init__("WSO2")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        diag = self.reset_diagnostic()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(response.text, "html.parser")

            for a in soup.find_all("a", href=True):
                href = a["href"]
                if not href.startswith("/careers/") and "wso2.com/careers/" not in href:
                    continue

                full_url = urllib.parse.urljoin(self.URL, href)
                if full_url in seen_urls:
                    diag.record_skip("duplicate")
                    continue

                title_tag = a.find("h5")
                raw_title = clean_text(title_tag.get_text()) if title_tag else clean_text(a.get_text())
                if not raw_title or len(raw_title) > 200:
                    diag.record_skip("incomplete")
                    continue

                diag.raw_count += 1
                seen_urls.add(full_url)
                title = raw_title
                location_tag = a.find("span", class_="cCountry")
                if location_tag:
                    loc = clean_text(location_tag.get_text())
                    if loc and loc not in title:
                        title = f"{title} ({loc})"

                if is_relevant_job(raw_title):
                    job = Job(
                        title=title,
                        company="WSO2",
                        url=full_url,
                        source="WSO2",
                    )
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                    continue

                if not self.needs_detail_evaluation(raw_title):
                    diag.record_skip(self.classify_skip_reason(raw_title))
                    continue

                pending_candidates.append(
                    (self.candidate_priority(raw_title), title, raw_title, full_url, listing_html)
                )

            pending_candidates.sort(key=lambda item: item[0])
            for _, title, raw_title, full_url, listing_html in pending_candidates:
                details = ""
                if full_url != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(full_url, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

                job = self.build_classified_job(
                    title=title,
                    company="WSO2",
                    url=full_url,
                    source="WSO2",
                    details=details,
                    match_title=raw_title,
                )
                if job:
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(raw_title, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"WSO2 static scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"WSO2 parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
