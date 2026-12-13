import html
import urllib.parse
from typing import List, Set
import requests
from bs4 import BeautifulSoup

from scrapers.base import BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
from config.settings import DEFAULT_HEADERS


class MitespScraper(BaseScraper):
    """
    Scrapes job postings from Millennium IT ESP (MITESP) via their Manatal
    careers-page REST API with fallback to static HTML parsing.
    """

    API_URL = "https://www.careers-page.com/api/v1.0/c/mitesp/jobs/?page_size=50&page=1"
    CAREERS_PAGE_URL = "https://www.careers-page.com/mitesp"
    JOB_BASE_URL = "https://www.careers-page.com/mitesp/job"
    COMPANY = "Millennium IT ESP"

    def __init__(self, max_pages: int = 10):
        super().__init__(self.COMPANY)
        self.max_pages = max_pages

    def _evaluate_candidate(
        self,
        title: str,
        job_url: str,
        inline_details: str,
        listing_html: str,
        seen_urls: Set[str],
        found_jobs: List[Job],
        detail_state: dict,
    ) -> None:
        if not title or not job_url or job_url in seen_urls:
            return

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
            return

        if not is_early_career_candidate(title):
            return

        details = inline_details
        if (
            not details
            and job_url != self.CAREERS_PAGE_URL
            and detail_state["count"] < self.max_detail_fetches
        ):
            detail_state["count"] += 1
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

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        detail_state = {"count": 0}

        # Tier 1: Try Manatal careers-page REST API
        try:
            rest_headers = {**DEFAULT_HEADERS, "Accept": "application/json"}
            next_url = self.API_URL
            page_count = 0

            while next_url and page_count < self.max_pages:
                response = requests.get(next_url, headers=rest_headers, timeout=20)
                if response.status_code != 200:
                    if page_count == 0:
                        raise requests.HTTPError(
                            f"HTTP {response.status_code}", response=response
                        )
                    break

                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                    raise ValueError("Unexpected MITESP API payload structure")

                results = data["results"]
                if not results and page_count == 0:
                    self.logger.info("MITESP REST API returned 0 active postings.")
                    return []

                for item in results:
                    title = clean_text(html.unescape(item.get("position_name") or ""))
                    job_hash = clean_text(item.get("hash") or "")
                    job_url = (
                        f"{self.JOB_BASE_URL}/{job_hash}"
                        if job_hash
                        else self.CAREERS_PAGE_URL
                    )
                    inline_details = extract_dict_details(item, ("description",))
                    self._evaluate_candidate(
                        title,
                        job_url,
                        inline_details,
                        "",
                        seen_urls,
                        found_jobs,
                        detail_state,
                    )

                next_url = data.get("next")
                page_count += 1

            return found_jobs
        except requests.RequestException as e:
            self.logger.warning(f"MITESP REST API query failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"MITESP REST API parsing failed, falling back to HTML: {e}")

        # Tier 2: Fallback to HTML parsing of careers-page listing
        try:
            response = requests.get(self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20)
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for item in soup.select("li.media"):
                link_elem = item.find("a", href=lambda h: h and "/mitesp/job/" in h)
                if not link_elem:
                    link_elem = item.find("a", href=True)
                title_elem = item.find(["h5", "h4", "h3", "h2", "a"])
                if not link_elem or not title_elem:
                    continue

                title = clean_text(html.unescape(title_elem.get_text(" ", strip=True)))
                href = link_elem["href"].strip()
                job_url = urllib.parse.urljoin(self.CAREERS_PAGE_URL, href)
                self._evaluate_candidate(
                    title,
                    job_url,
                    "",
                    listing_html,
                    seen_urls,
                    found_jobs,
                    detail_state,
                )

        except requests.RequestException as e:
            self.logger.error(f"MITESP HTML scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"MITESP HTML parsing error: {e}")

        return found_jobs
