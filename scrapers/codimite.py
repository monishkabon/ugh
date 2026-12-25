import html
import urllib.parse
from typing import Any, List, Set
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class CodimiteScraper(BaseScraper):
    """
    Scrapes job postings from Codimite via their BambooHR careers API
    with fallback to static HTML parsing of codimite.ai/careers/.
    """

    BAMBOOHR_LIST_URL = "https://codimitepvt.bamboohr.com/careers/list"
    BAMBOOHR_JOB_BASE_URL = "https://codimitepvt.bamboohr.com/careers"
    CAREERS_PAGE_URL = "https://codimite.ai/careers/"
    COMPANY = "Codimite"

    def __init__(self):
        super().__init__(self.COMPANY)

    @staticmethod
    def _extract_bamboohr_detail(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        opening = (data.get("result") or {}).get("jobOpening")
        if not isinstance(opening, dict):
            return ""
        return extract_dict_details(opening, ("description", "departmentLabel"))

    def _evaluate_candidate(
        self,
        title: str,
        job_url: str,
        seen_urls: Set[str],
        found_jobs: List[Job],
        detail_fetcher,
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
                company=self.COMPANY,
                url=job_url,
                source=self.name,
            )
            found_jobs.append(job)
            diag.record_match(job.alert_type)
            return

        if not self.needs_detail_evaluation(title):
            diag.record_skip(self.classify_skip_reason(title))
            return

        details = detail_fetcher()
        job = self.build_classified_job(
            title=title,
            company=self.COMPANY,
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

        # Tier 1: Try BambooHR JSON API
        try:
            rest_headers = {**DEFAULT_HEADERS, "Accept": "application/json"}
            response = http_client.get(
                self.BAMBOOHR_LIST_URL, headers=rest_headers, timeout=20
            )
            diag.http_status = response.status_code
            if response.status_code != 200:
                raise http_client.HTTPError(
                    f"HTTP {response.status_code}", response=response
                )

            data = response.json()
            results = data.get("result") if isinstance(data, dict) else None
            if not isinstance(results, list):
                raise ValueError("Unexpected BambooHR payload structure")
            if not results:
                self.logger.info("Codimite BambooHR API returned 0 active postings.")
                self.finalize_diagnostic(empty_confirmed=True, note="BambooHR API returned 0 active postings.")
                return []

            for item in results:
                if not isinstance(item, dict):
                    continue
                job_id = clean_text(str(item.get("id") or ""))
                title = clean_text(html.unescape(str(item.get("jobOpeningName") or "")))
                if not job_id or not title:
                    diag.record_skip("incomplete")
                    continue

                job_url = f"{self.BAMBOOHR_JOB_BASE_URL}/{job_id}"
                inline_meta = extract_dict_details(
                    item, ("departmentLabel", "employmentStatusLabel")
                )

                def _fetch_bamboohr_details(jid=job_id, meta=inline_meta) -> str:
                    detail_text = ""
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        detail_text = self.fetch_detail_text(
                            f"{self.BAMBOOHR_JOB_BASE_URL}/{jid}/detail",
                            headers=rest_headers,
                            json_extractor=self._extract_bamboohr_detail,
                        )
                    else:
                        diag.detail_fetches_skipped_cap += 1
                    return " ".join(part for part in (meta, detail_text) if part)

                self._evaluate_candidate(
                    title, job_url, seen_urls, found_jobs, _fetch_bamboohr_details
                )

            self.finalize_diagnostic(empty_confirmed=diag.raw_count == 0)
            return found_jobs
        except http_client.RequestException as e:
            self.logger.warning(f"Codimite BambooHR API failed, falling back to HTML: {e}")
        except Exception as e:
            self.logger.warning(f"Codimite BambooHR parsing failed, falling back to HTML: {e}")

        # Tier 2: Fallback to HTML parsing of codimite.ai/careers/#openings-section
        try:
            response = http_client.get(
                self.CAREERS_PAGE_URL, headers=DEFAULT_HEADERS, timeout=20
            )
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            section = soup.find(id="openings-section") or soup
            for card in section.select(".job-cards"):
                title_el = card.select_one(".job-title") or card.find(["h3", "h2", "h4"])
                link_el = card.find("a", href=True)
                if not title_el or not link_el:
                    diag.record_skip("incomplete")
                    continue

                title = clean_text(html.unescape(title_el.get_text(" ", strip=True)))
                job_url = urllib.parse.urljoin(self.CAREERS_PAGE_URL, link_el["href"].strip())

                def _fetch_html_details(url=job_url) -> str:
                    if url != self.CAREERS_PAGE_URL:
                        if diag.detail_fetches_used < self.max_detail_fetches:
                            return self.fetch_detail_text(url, listing_html=listing_html)
                        diag.detail_fetches_skipped_cap += 1
                    return ""

                self._evaluate_candidate(
                    title, job_url, seen_urls, found_jobs, _fetch_html_details
                )

        except http_client.RequestException as e:
            self.logger.error(f"Codimite HTML scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"Codimite HTML parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
