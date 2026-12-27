import html
import json
import re
import time
import urllib.parse
from typing import Any, List, Optional, Sequence, Set, Tuple
from bs4 import BeautifulSoup

from scrapers import http_client
from scrapers.base import (
    IPV4_CURL_OPTIONS,
    STATUS_LAYOUT_MISMATCH,
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    extract_dict_details,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class SoftSoraScraper(BaseScraper):
    """
    Scrapes job postings from SoftSora's Next.js careers page via embedded hydration/JSON-LD
    payloads and HTML link/Elementor fallback, with bounded retry/backoff for network blips.
    """

    CAREERS_PAGE_URL = "https://softsora.com/careers"
    IPV4_CURL_OPTIONS = IPV4_CURL_OPTIONS
    EMPTY_MARKERS = (
        "no current openings",
        "no open positions",
        "join the talent pool",
        "no roles currently open",
    )
    _JOB_CONTAINER_KEYS = frozenset({
        "jobs",
        "jobpostings",
        "job_postings",
        "openings",
        "positions",
        "careers",
        "vacancies",
        "listings",
    })
    _NEXT_F_STRING_RE = re.compile(r'self\.__next_f\.push\(\[\s*\d+\s*,\s*"((?:[^"\\]|\\.)*)"\s*\]\)')

    def __init__(
        self,
        max_retries: int = 2,
        backoff_delays: Sequence[float] = (5.0, 10.0),
    ):
        super().__init__("SoftSora")
        self.max_retries = max_retries
        self.backoff_delays = backoff_delays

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
            job = self.build_classified_job(
                title=title,
                company="SoftSora",
                url=job_url,
                source=self.name,
                details=inline_details,
            ) or Job(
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

    @classmethod
    def _extract_job_dicts_from_node(
        cls,
        node: Any,
        inside_job_collection: bool = False,
    ) -> List[Tuple[str, str, str]]:
        """Recursively collect (title, url, inline_details) from hydration or JSON-LD payloads."""
        results: List[Tuple[str, str, str]] = []
        if isinstance(node, list):
            for item in node:
                results.extend(cls._extract_job_dicts_from_node(item, inside_job_collection))
            return results

        if not isinstance(node, dict):
            return results

        node_type = str(node.get("@type") or "").strip().lower()
        if node_type == "jobposting":
            title = clean_text(html.unescape(str(node.get("title") or node.get("name") or "")))
            raw_url = str(node.get("url") or "").strip()
            job_url = urllib.parse.urljoin(cls.CAREERS_PAGE_URL, raw_url) if raw_url else cls.CAREERS_PAGE_URL
            details = extract_dict_details(node, ("description", "qualifications", "responsibilities"))
            if title:
                results.append((title, job_url, details))
            return results

        raw_title = node.get("jobTitle") or node.get("title") or node.get("position") or (
            node.get("name") if inside_job_collection else None
        )
        raw_url = (
            node.get("url")
            or node.get("href")
            or node.get("link")
            or node.get("applyUrl")
            or node.get("slug")
        )
        if isinstance(raw_title, dict):
            raw_title = raw_title.get("rendered") or ""

        if isinstance(raw_title, str) and raw_title.strip() and isinstance(raw_url, str) and raw_url.strip():
            url_str = raw_url.strip()
            is_career_path = any(
                seg in url_str.lower()
                for seg in ("/careers/", "/career/", "/jobs/", "/job/")
            )
            if inside_job_collection or is_career_path:
                if not url_str.startswith(("http://", "https://", "/")):
                    url_str = f"/careers/{url_str.lstrip('/')}"
                full_url = urllib.parse.urljoin(cls.CAREERS_PAGE_URL, url_str)
                if full_url.rstrip("/") != cls.CAREERS_PAGE_URL.rstrip("/"):
                    title = clean_text(html.unescape(raw_title))
                    if title and "talent pool" not in title.lower():
                        details = extract_dict_details(
                            node,
                            ("description", "summary", "excerpt", "content", "requirements", "qualifications"),
                        )
                        results.append((title, full_url, details))

        for key, value in node.items():
            child_in_jobs = inside_job_collection or (
                isinstance(key, str) and key.strip().lower() in cls._JOB_CONTAINER_KEYS
            )
            results.extend(cls._extract_job_dicts_from_node(value, child_in_jobs))
        return results

    @classmethod
    def _extract_hydration_candidates(cls, soup: BeautifulSoup) -> List[Tuple[str, str, str]]:
        """Extract job candidates from Next.js JSON/RSC scripts and JSON-LD blocks."""
        candidates: List[Tuple[str, str, str]] = []

        for script in soup.find_all("script"):
            script_text = script.string or script.get_text() or ""
            if not script_text.strip():
                continue

            script_id = (script.get("id") or "").strip()
            script_type = (script.get("type") or "").strip().lower()

            if script_id == "__NEXT_DATA__" or script_type in ("application/json", "application/ld+json"):
                try:
                    payload = json.loads(script_text)
                    candidates.extend(cls._extract_job_dicts_from_node(payload))
                except (ValueError, TypeError):
                    continue
                continue

            if "self.__next_f.push" in script_text:
                for match in cls._NEXT_F_STRING_RE.finditer(script_text):
                    try:
                        chunk = json.loads(f'"{match.group(1)}"')
                    except (ValueError, TypeError):
                        continue
                    for idx, ch in enumerate(chunk):
                        if ch in "{[":
                            try:
                                parsed = json.loads(chunk[idx:])
                                candidates.extend(cls._extract_job_dicts_from_node(parsed))
                                break
                            except (ValueError, TypeError):
                                continue
        return candidates

    def _fetch_careers_page(self) -> Optional[http_client.Response]:
        """Fetch SoftSora careers page with bounded retry/backoff on transient network or server errors."""
        diag = self.last_diagnostic
        for attempt in range(self.max_retries + 1):
            attempt_start = time.monotonic()
            response = None
            try:
                response = http_client.get(
                    self.CAREERS_PAGE_URL,
                    headers=DEFAULT_HEADERS,
                    timeout=(15, 30),
                    curl_options=self.IPV4_CURL_OPTIONS,
                )
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                raw_status = getattr(response, "status_code", 200)
                status_code = raw_status if isinstance(raw_status, int) else 200
                diag.http_status = status_code

                if status_code == 429:
                    if attempt < self.max_retries:
                        resp_headers = getattr(response, "headers", None)
                        retry_after = (
                            resp_headers.get("Retry-After")
                            if resp_headers is not None and hasattr(resp_headers, "get")
                            else None
                        )
                        wait_s = self.compute_backoff_delay(
                            attempt + 1,
                            base_delays=self.backoff_delays,
                            jitter_range=(0.1, 0.5),
                            retry_after=retry_after,
                        )
                        self.logger.warning(
                            f"SoftSora returned HTTP 429 (attempt {attempt + 1}/{self.max_retries + 1}), backing off {wait_s:.1f}s."
                        )
                        time.sleep(wait_s)
                        continue
                    self.logger.warning("SoftSora rate limit reached (HTTP 429) after retries.")
                    self.record_error_diagnostic(
                        STATUS_RATE_LIMITED,
                        response=response,
                        url=self.CAREERS_PAGE_URL,
                        http_status=429,
                        ip_family="ipv4",
                        elapsed_ms=elapsed_ms,
                        phase="listing",
                        note="SoftSora returned HTTP 429 after retries.",
                    )
                    return None

                if status_code >= 500:
                    if attempt < self.max_retries:
                        wait_s = self.compute_backoff_delay(
                            attempt + 1,
                            base_delays=self.backoff_delays,
                            jitter_range=(0.1, 0.5),
                        )
                        self.logger.warning(
                            f"SoftSora returned HTTP {status_code} (attempt {attempt + 1}/{self.max_retries + 1}), retrying in {wait_s:.1f}s."
                        )
                        time.sleep(wait_s)
                        continue
                    self.raise_for_status(response, url=self.CAREERS_PAGE_URL)

                self.raise_for_status(response, url=self.CAREERS_PAGE_URL)
                return response

            except http_client.RequestException as exc:
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                if attempt < self.max_retries:
                    wait_s = self.compute_backoff_delay(
                        attempt + 1,
                        base_delays=self.backoff_delays,
                        jitter_range=(0.1, 0.5),
                    )
                    self.logger.warning(
                        f"SoftSora request blip (attempt {attempt + 1}/{self.max_retries + 1}): {exc}; retrying in {wait_s:.1f}s."
                    )
                    time.sleep(wait_s)
                    continue
                self.logger.error(f"SoftSora HTML scrape failed: {exc}")
                self.record_error_diagnostic(
                    STATUS_NETWORK_ERROR,
                    response=getattr(exc, "response", None) or response,
                    exc=exc,
                    url=self.CAREERS_PAGE_URL,
                    ip_family="ipv4",
                    elapsed_ms=elapsed_ms,
                    phase="listing",
                )
                return None
        return None

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        diag = self.reset_diagnostic()

        response = self._fetch_careers_page()
        if response is None:
            return found_jobs

        try:
            listing_html = response.text if isinstance(response.text, str) else ""
            soup = BeautifulSoup(listing_html, "html.parser")

            # 1. Next.js hydration / JSON-LD structured listings
            for title, job_url, inline_details in self._extract_hydration_candidates(soup):
                self._evaluate_candidate(
                    title,
                    job_url,
                    inline_details,
                    listing_html,
                    seen_urls,
                    found_jobs,
                )

            # 2. Legacy Elementor loop post items
            if diag.raw_count == 0:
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

            # 3. Next.js / generic career posting links (e.g. /careers/<slug>)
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

        except Exception as e:
            self.logger.error(f"SoftSora HTML parsing error: {e}")
            self.record_error_diagnostic(
                STATUS_NETWORK_ERROR,
                response=response,
                exc=e,
                url=self.CAREERS_PAGE_URL,
                ip_family="ipv4",
                phase="parse",
            )

        return found_jobs
