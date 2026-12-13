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


class SingerScraper(BaseScraper):
    """Static HTML scraper for Singer Sri Lanka Careers."""

    URL = "https://star.ai.singersl.lk/"
    COMPANY = "Singer Sri Lanka"

    def __init__(self):
        super().__init__(self.COMPANY)

    @staticmethod
    def _extract_inline_details(item) -> tuple[str, str]:
        meta_parts: List[str] = []
        work_type = clean_text(item.get("data-type") or "")
        if work_type:
            meta_parts.append(f"Employment type: {work_type}")
        department = clean_text(item.get("data-department") or "")
        if department:
            meta_parts.append(f"Department: {department}")

        body_parts: List[str] = []
        for selector in (".vacancy__summary", ".vacancy__detail"):
            el = item.select_one(selector)
            if el:
                text = clean_text(el.get_text(" ", strip=True))
                if text:
                    body_parts.append(text)
        return " ".join(meta_parts), " ".join(body_parts)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        detail_fetches = 0

        try:
            response = requests.get(self.URL, headers=DEFAULT_HEADERS, timeout=20)
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            for item in soup.select("li.vacancy"):
                title_el = item.select_one(".vacancy__title") or item.find(["h3", "h2", "h4"])
                if not title_el:
                    continue
                title = clean_text(html.unescape(title_el.get_text(" ", strip=True)))
                if not title:
                    continue

                link_el = item.select_one('a[href*="/apply/"]') or item.find("a", href=True)
                job_url = (
                    urllib.parse.urljoin(self.URL, link_el["href"].strip())
                    if link_el
                    else self.URL
                )
                if job_url in seen_urls:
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

                work_type = clean_text(item.get("data-type") or "")
                if work_type.lower() == "internship":
                    job = self.build_classified_job(
                        title=title,
                        company=self.COMPANY,
                        url=job_url,
                        source=self.name,
                        details=f"Employment type: {work_type}",
                    )
                    if job:
                        seen_urls.add(job_url)
                        found_jobs.append(job)
                    continue

                if not is_early_career_candidate(title):
                    continue

                meta_details, body_details = self._extract_inline_details(item)
                if (
                    not body_details
                    and job_url != self.URL
                    and detail_fetches < self.max_detail_fetches
                ):
                    detail_fetches += 1
                    body_details = self.fetch_detail_text(job_url, listing_html=listing_html)

                details = " ".join(part for part in (meta_details, body_details) if part)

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
            self.logger.error(f"Singer scrape failed: {e}")
        except Exception as e:
            self.logger.error(f"Singer parsing error: {e}")

        return found_jobs
