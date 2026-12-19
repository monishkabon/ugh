import html
import urllib.parse
from typing import List, Set
import requests
from bs4 import BeautifulSoup

from scrapers.base import (
    STATUS_LAYOUT_MISMATCH,
    STATUS_NETWORK_ERROR,
    BaseScraper,
    extract_dict_details,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class SoftSoraScraper(BaseScraper):
    """
    Scrapes job postings from SoftSora via their legacy WordPress REST API
    (if active) with fallback to Next.js / Elementor HTML parsing.
    """

    REST_API_URL = "https://softsora.com/wp-json/wp/v2/career"
    CAREERS_PAGE_URL = "https://softsora.com/careers/"
    EMPTY_MARKERS = (
        "no current openings",
        "no open positions",
        "join the talent pool",
    )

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
    ) -> None:
        diag = self.last_diagnostic
        if not title or not job_url:
            diag.record_skip("incomplete")
            return
        diag.raw_count += 1
        if job_url in seen_urls:
            diag.record_skip("duplicate")
            return
        seen_urls.add(job_url)

        if is_relevant_job(title):
            job = Job(
                title=title,
                company="SoftSora",
                url=job_url,
                source=self.name,
            )
            found_jobs.append(job)
            diag.record_match(job.alert_type)
            return

        if not self.needs_detail_evaluation(title):
            diag.record_skip(self.classify_skip_reason(title))
            return

        details = inline_details
        if not details and job_url != self.CAREERS_PAGE_URL:
            if diag.detail_fetches_used < self.max_detail_fetches:
                details = self.fetch_detail_text(job_url, listing_html=listing_html)
            else:
                diag.detail_fetches_skipped_cap += 1

        job = self.build_classified_job(
            title=title,
            company="SoftSora",
            url=job_url,
            source=self.name,
            details=details,
        )
        if job:
            found_jobs.append(job)
            diag.record_match(job.alert_type)
        else:
            diag.record_skip(self.classify_skip_reason(title, details=details))

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        # Tier 1: Try legacy WordPress REST API custom post type endpoint
        try:
            rest_headers = dict(DEFAULT_HEADERS)
            rest_headers["Accept"] = "application/json"

            response = requests.get(self.REST_API_URL, headers=rest_headers, timeout=20)
            diag.http_status = response.status_code
            if response.status_code == 200:
                posts = response.json()
                if isinstance(posts, list):
                    if not posts:
                        self.logger.info("SoftSora REST API returned 0 active postings.")
                        self.finalize_diagnostic(
                            empty_confirmed=True,
                            note="REST API returned 0 active postings.",
                        )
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
                        )

                    self.finalize_diagnostic(empty_confirmed=diag.raw_count == 0)
                    return found_jobs
            else:
                self.logger.warning(
                    f"SoftSora REST API returned HTTP {response.status_code}, falling back to HTML."
                )
        except requests.RequestException as e:
            self.logger.warning(f"SoftSora REST API query failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"SoftSora REST API parsing failed, falling back to HTML: {e}")

        # Tier 2: HTML parsing (supports legacy Elementor loops and current Next.js page)
        try:
            response = requests.get(self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""

            soup = BeautifulSoup(listing_html, "html.parser")

            # Legacy Elementor loop post items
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
                )

            # Next.js / generic career posting links (e.g. /careers/<slug>)
            if diag.raw_count == 0:
                for link_elem in soup.find_all("a", href=True):
                    href = link_elem["href"].strip()
                    if "/careers/" not in href and "/career/" not in href:
                        continue
                    job_url = urllib.parse.urljoin(self.CAREERS_PAGE_URL, href)
                    if job_url.rstrip("/") == self.CAREERS_PAGE_URL.rstrip("/"):
                        continue
                    title = clean_text(html.unescape(link_elem.get_text(" ", strip=True)))
                    if not title or "talent pool" in title.lower():
                        continue
                    self._evaluate_candidate(
                        title,
                        job_url,
                        "",
                        listing_html,
                        seen_urls,
                        found_jobs,
                    )

            page_text_lower = soup.get_text(" ", strip=True).lower()
            nothing_found = soup.find(class_="e-loop-nothing-found-message")
            is_empty = (
                bool(nothing_found and "no current openings" in nothing_found.get_text().lower())
                or any(marker in page_text_lower for marker in self.EMPTY_MARKERS)
            )
            if diag.raw_count == 0:
                if is_empty:
                    self.logger.info("SoftSora careers page reports no active openings.")
                    self.finalize_diagnostic(
                        empty_confirmed=True,
                        note="Careers page displays talent-pool/no-openings state.",
                    )
                else:
                    self.logger.warning(
                        "SoftSora layout mismatch: 0 postings parsed and no empty-state marker found."
                    )
                    self.set_diagnostic_status(
                        STATUS_LAYOUT_MISMATCH,
                        "0 postings parsed and no recognized empty-state marker found.",
                        http_status=response.status_code,
                    )

        except requests.RequestException as e:
            self.logger.error(f"SoftSora HTML scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"SoftSora HTML parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        return found_jobs
