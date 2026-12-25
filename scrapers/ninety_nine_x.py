import json
from bs4 import BeautifulSoup
from typing import Any, List, Tuple

from scrapers import http_client
from scrapers.base import STATUS_NETWORK_ERROR, BaseScraper, extract_dict_details
from models.job import Job
from utils.text import clean_text
from utils.matcher import classify_job_with_basis, is_relevant_job, matches_non_target_domain
from config.settings import DEFAULT_HEADERS


class NinetyNineXScraper(BaseScraper):
    """Scrapes 99x.io careers page via embedded JSON hydration data."""

    URL = "https://99x.io/careers/open-positions"
    DETAIL_FIELDS = ("description", "requirements", "qualifications", "experience", "summary")

    def __init__(self):
        super().__init__("99x")

    @classmethod
    def _extract_job_items(cls, node: Any) -> List[dict]:
        """Collect job-item dicts from both flat props.items and nested React4XP regions."""
        collected: List[dict] = []
        if isinstance(node, dict):
            raw_items = node.get("items")
            if isinstance(raw_items, list):
                for entry in raw_items:
                    if isinstance(entry, dict) and (
                        "title" in entry or "name" in entry
                    ) and ("href" in entry or "intro" in entry):
                        collected.append(entry)
            for key, value in node.items():
                if key != "items":
                    collected.extend(cls._extract_job_items(value))
        elif isinstance(node, list):
            for entry in node:
                collected.extend(cls._extract_job_items(entry))
        return collected

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        diag = self.reset_diagnostic()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []

        try:
            response = http_client.get(self.URL, headers=DEFAULT_HEADERS, timeout=30)
            diag.http_status = response.status_code
            response.raise_for_status()
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(response.text, "html.parser")

            script_tags = soup.find_all("script", {"type": "application/json"})
            for script_tag in script_tags:
                if not script_tag.string:
                    continue
                try:
                    json_data = json.loads(script_tag.string)
                    items = self._extract_job_items(json_data)

                    for item in items:
                        job_name = clean_text(
                            item.get("title") or item.get("name") or ""
                        )
                        job_href = item.get("href", "") or self.URL
                        job_intro = clean_text(item.get("intro", ""))

                        if not job_name:
                            diag.record_skip("incomplete")
                            continue

                        diag.raw_count += 1
                        if job_href in seen_urls:
                            diag.record_skip("duplicate")
                            continue
                        seen_urls.add(job_href)

                        if is_relevant_job(job_name) or (
                            not matches_non_target_domain(job_name) and is_relevant_job(job_intro)
                        ):
                            _, basis = classify_job_with_basis(
                                job_name if is_relevant_job(job_name) else job_intro
                            )
                            job = Job(
                                title=job_name,
                                company="99x",
                                url=job_href,
                                source="99x",
                                match_basis=basis,
                            )
                            found_jobs.append(job)
                            diag.record_match(job.alert_type)
                            continue

                        if not self.needs_detail_evaluation(job_name):
                            diag.record_skip(self.classify_skip_reason(job_name))
                            continue

                        inline_details = " ".join(
                            part
                            for part in (job_intro, extract_dict_details(item, self.DETAIL_FIELDS))
                            if part
                        )
                        pending_candidates.append(
                            (self.candidate_priority(job_name), job_name, job_href, inline_details, listing_html)
                        )
                except (json.JSONDecodeError, AttributeError):
                    continue

            pending_candidates.sort(key=lambda item: item[0])
            for _, job_name, job_href, inline_details, listing_html in pending_candidates:
                details = inline_details
                if not details and job_href != self.URL:
                    if diag.detail_fetches_used < self.max_detail_fetches:
                        details = self.fetch_detail_text(job_href, listing_html=listing_html)
                    else:
                        diag.detail_fetches_skipped_cap += 1

                job = self.build_classified_job(
                    title=job_name,
                    company="99x",
                    url=job_href,
                    source="99x",
                    details=details,
                )
                if job:
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(job_name, details=details))

        except http_client.RequestException as e:
            self.logger.error(f"99x scrape failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))
        except Exception as e:
            self.logger.error(f"99x parsing error: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
