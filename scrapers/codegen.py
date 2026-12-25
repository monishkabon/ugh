import urllib.parse
from bs4 import BeautifulSoup
from typing import List

from scrapers import http_client
from scrapers.base import (
    STATUS_LAYOUT_MISMATCH,
    STATUS_NETWORK_ERROR,
    BaseScraper,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class CodeGenScraper(BaseScraper):
    """Static HTML scraper for CodeGen Careers (Next.js /en/company/careers)."""

    URL = "https://codegen.co.uk/en/company/careers"
    EMPTY_MARKERS = (
        "no roles match your search",
        "no open positions",
        "no current openings",
    )

    def __init__(self):
        super().__init__("CodeGen")

    def _evaluate_candidate(
        self,
        title: str,
        job_url: str,
        listing_html: str,
        seen_urls: set,
        found_jobs: List[Job],
    ) -> None:
        diag = self.last_diagnostic
        if not title or len(title) > 200:
            return
        if job_url in seen_urls:
            return
        seen_urls.add(job_url)
        diag.raw_count += 1

        if is_relevant_job(title):
            job = Job(
                title=title,
                company="CodeGen",
                url=job_url,
                source="CodeGen",
            )
            found_jobs.append(job)
            diag.record_match(job.alert_type)
            return

        if not self.needs_detail_evaluation(title):
            diag.record_skip(self.classify_skip_reason(title))
            return

        details = ""
        if job_url != self.URL:
            if diag.detail_fetches_used < self.max_detail_fetches:
                details = self.fetch_detail_text(job_url, listing_html=listing_html)
            else:
                diag.detail_fetches_skipped_cap += 1

        job = self.build_classified_job(
            title=title,
            company="CodeGen",
            url=job_url,
            source="CodeGen",
            details=details,
        )
        if job:
            found_jobs.append(job)
            diag.record_match(job.alert_type)
        else:
            diag.record_skip(self.classify_skip_reason(title, details=details))

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        diag = self.reset_diagnostic()

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            # Look for job role links (legacy /careers/roles/ and current /careers/<slug>)
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "careers/roles" in href or (
                    "careers/" in href and href.rstrip("/") != "/en/company/careers"
                ):
                    title = a.get("aria-label") or clean_text(a.get_text())
                    full_url = urllib.parse.urljoin(self.URL, href)
                    if full_url.rstrip("/") == self.URL.rstrip("/"):
                        continue
                    self._evaluate_candidate(title, full_url, listing_html, seen_urls, found_jobs)

            # Check featured-role headings with overlayed links (skip section headings)
            if diag.raw_count == 0:
                for heading in soup.find_all(["h3", "h4", "h5"]):
                    htext = clean_text(heading.get_text())
                    if htext.lower() in {"featured roles", "why work with us", "culture & values", "career growth", "innovative projects", "global exposure"}:
                        continue
                    parent = heading.find_parent("div")
                    link = parent.find("a", href=True) if parent else None
                    if not link:
                        continue
                    job_url = urllib.parse.urljoin(self.URL, link["href"])
                    if job_url.rstrip("/") == self.URL.rstrip("/"):
                        continue
                    self._evaluate_candidate(htext, job_url, listing_html, seen_urls, found_jobs)

            page_text_lower = soup.get_text(" ", strip=True).lower()
            has_empty_marker = any(marker in page_text_lower for marker in self.EMPTY_MARKERS)
            if diag.raw_count == 0:
                if has_empty_marker:
                    self.logger.info("CodeGen careers page confirms no active roles match.")
                    self.finalize_diagnostic(
                        empty_confirmed=True,
                        note="Careers page displays empty-roles message.",
                    )
                else:
                    self.logger.warning(
                        "CodeGen layout mismatch: 0 roles parsed and no empty-state marker found."
                    )
                    self.set_diagnostic_status(
                        STATUS_LAYOUT_MISMATCH,
                        "0 roles parsed and no recognized empty-state marker found.",
                        http_status=response.status_code,
                    )

        except http_client.RequestException as e:
            self.logger.error(f"CodeGen static scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"CodeGen parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        return found_jobs
