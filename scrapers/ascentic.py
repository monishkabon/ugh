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


class AscenticScraper(BaseScraper):
    """
    Scrapes job postings from Ascentic via their Teamtailor JSON Feed
    with fallback to static HTML parsing.
    """

    FEED_URL = "https://career.ascentic.se/jobs.json"
    CAREERS_PAGE_URL = "https://career.ascentic.se/jobs"
    COMPANY = "Ascentic"

    def __init__(self):
        super().__init__(self.COMPANY)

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

        # Tier 1: Try Teamtailor JSON Feed (/jobs.json)
        try:
            rest_headers = {**DEFAULT_HEADERS, "Accept": "application/json"}
            response = requests.get(self.FEED_URL, headers=rest_headers, timeout=20)
            if response.status_code != 200:
                raise requests.HTTPError(
                    f"HTTP {response.status_code}", response=response
                )

            data = response.json()
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ValueError("Unexpected Ascentic JSON feed structure")
            if not items:
                self.logger.info("Ascentic JSON feed returned 0 active postings.")
                return []

            for item in items:
                if not isinstance(item, dict):
                    continue
                title = clean_text(html.unescape(str(item.get("title") or "")))
                job_url = clean_text(str(item.get("url") or ""))
                job_posting = item.get("_jobposting")
                inline_details = extract_dict_details(item, ("content_html",))
                if not inline_details and isinstance(job_posting, dict):
                    inline_details = extract_dict_details(job_posting, ("description",))

                self._evaluate_candidate(
                    title,
                    job_url,
                    inline_details,
                    "",
                    seen_urls,
                    found_jobs,
                    detail_state,
                )

            return found_jobs
        except requests.RequestException as e:
            self.logger.warning(f"Ascentic JSON feed failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"Ascentic JSON feed parsing failed, falling back to HTML: {e}")

        # Tier 2: Fallback to HTML parsing of career.ascentic.se/jobs
        try:
            response = requests.get(
                self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20
            )
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for link in soup.find_all("a", href=lambda h: h and "/jobs/" in h):
                title = clean_text(html.unescape(link.get_text(" ", strip=True)))
                job_url = urllib.parse.urljoin(self.CAREERS_PAGE_URL, link["href"].strip())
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
            self.logger.error(f"Ascentic HTML scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"Ascentic HTML parsing error: {e}")

        return found_jobs
