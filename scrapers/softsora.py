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


class SoftSoraScraper(BaseScraper):
    """
    Scrapes job postings from SoftSora via their WordPress REST API
    (career custom post type) with fallback to Elementor loop HTML parsing.
    """

    REST_API_URL = "https://softsora.com/wp-json/wp/v2/career"
    CAREERS_PAGE_URL = "https://softsora.com/careers/"

    def __init__(self):
        super().__init__("SoftSora")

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
                    company="SoftSora",
                    url=job_url,
                    source=self.name,
                )
            )
            return

        if not is_early_career_candidate(title):
            return

        details = inline_details
        if not details and job_url != self.CAREERS_PAGE_URL and detail_state["count"] < self.max_detail_fetches:
            detail_state["count"] += 1
            details = self.fetch_detail_text(job_url, listing_html=listing_html)

        job = self.build_classified_job(
            title=title,
            company="SoftSora",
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

        # Tier 1: Try WordPress REST API custom post type endpoint
        try:
            rest_headers = dict(DEFAULT_HEADERS)
            rest_headers["Accept"] = "application/json"

            response = requests.get(self.REST_API_URL, headers=rest_headers, timeout=20)
            if response.status_code == 200:
                posts = response.json()
                if isinstance(posts, list):
                    if not posts:
                        self.logger.info("SoftSora REST API returned 0 active postings.")
                        return []

                    for post in posts:
                        raw_title = post.get("title", {}).get("rendered", "")
                        title = clean_text(html.unescape(raw_title))
                        job_url = post.get("link", "").strip()
                        inline_details = extract_dict_details(post, ("content", "excerpt"))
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
            self.logger.warning(f"SoftSora REST API query failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"SoftSora REST API parsing failed, falling back to HTML: {e}")

        # Tier 2: Fallback to HTML parsing of Elementor Loop Grid
        try:
            response = requests.get(self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20)
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""

            soup = BeautifulSoup(response.text, "html.parser")

            # Check for empty state message
            nothing_found = soup.find(class_="e-loop-nothing-found-message")
            if nothing_found and "no current openings" in nothing_found.get_text().lower():
                self.logger.info("SoftSora careers page reports no active openings.")
                return []

            # Check for loop post items
            items = soup.select(".elementor-loop-item, .e-loop-item")
            for item in items:
                link_elem = item.find("a", href=True)
                title_elem = item.find(["h1", "h2", "h3", "h4", "h5", "a"])
                if not link_elem or not title_elem:
                    continue

                raw_title = title_elem.get_text(strip=True)
                title = clean_text(html.unescape(raw_title))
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
            self.logger.error(f"SoftSora HTML scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"SoftSora HTML parsing error: {e}")

        return found_jobs
