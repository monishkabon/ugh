import html
import json
import os
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Set, Tuple
from bs4 import BeautifulSoup

from config.settings import DEFAULT_HEADERS, ENABLE_VIRTUSA_SCRAPER
from models.job import Job
from scrapers import http_client
from scrapers.base import (
    STATUS_BLOCKED,
    STATUS_NETWORK_ERROR,
    STATUS_SKIPPED,
    BaseScraper,
    extract_dict_details,
    extract_html_detail_text,
)
from utils.matcher import assess_experience_eligibility, is_relevant_job
from utils.text import clean_text


class VirtusaScraper(BaseScraper):
    """
    Scrapes Sri Lanka openings from Virtusa's Phenom People career portal
    (www.virtusa.com/careers/job-search) via session-warmed POST /widgets (refineSearch)
    with phApp.ddo / JSON-LD HTML fallback.
    Disabled by default (ENABLE_VIRTUSA_SCRAPER=false, opt-in via .env) until one full
    live run is verified clean, while Sri Lanka openings remain covered via pipeline
    aggregators (LinkedIn, Rooster, TopJobs, XpressJobs).
    """

    ORIGIN_URL = "https://www.virtusa.com"
    BASE_URL = "https://www.virtusa.com/careers/job-search"
    SEARCH_PAGE_URL = "https://www.virtusa.com/careers/job-search/global/en/search-results"
    WIDGETS_API_URL = "https://www.virtusa.com/careers/job-search/widgets"
    JOB_BASE_URL = "https://www.virtusa.com/careers/job-search/global/en/job"
    COMPANY = "Virtusa"
    AGGREGATOR_FALLBACK_LABEL = "LinkedIn, Rooster, TopJobs, XpressJobs"

    SRI_LANKA_TOKENS = frozenset({
        "sri lanka",
        "colombo",
        "kandy",
        "galle",
        "port city",
        "moratuwa",
        "dehiwala",
        "negombo",
        "kurunegala",
        "jaffna",
        "western province",
        "rajagiriya",
        "battaramulla",
        "nawala",
        "nugegoda",
    })
    DETAIL_FIELDS = (
        "descriptionTeaser",
        "description",
        "qualifications",
        "requirements",
        "responsibilities",
        "experience",
        "category",
        "type",
        "jobLevel",
    )
    _WAF_BLOCK_MARKERS = (
        "access denied",
        "attention required! | cloudflare",
        "just a moment...",
        "verify you are human",
        "checking your browser",
        "request blocked",
        "errors.edgesuite.net",
    )
    _PHAPP_DDO_RE = re.compile(r"phApp\.ddo\s*=\s*", re.IGNORECASE)

    def __init__(
        self,
        enabled: Optional[bool] = None,
        max_pages: int = 5,
        page_size: int = 100,
    ):
        super().__init__("Virtusa")
        self._enabled_override = enabled
        self.max_pages = max_pages
        self.page_size = page_size

    def _is_enabled(self) -> bool:
        if self._enabled_override is not None:
            return bool(self._enabled_override)
        env_val = os.getenv("ENABLE_VIRTUSA_SCRAPER")
        if env_val is not None and env_val.strip():
            return env_val.strip().lower() in ("1", "true", "yes")
        return bool(ENABLE_VIRTUSA_SCRAPER)

    def _is_blocked_response(self, response: Any) -> bool:
        status_code = getattr(response, "status_code", None)
        if isinstance(status_code, int) and status_code in (401, 403):
            return True
        if self.is_cloudflare_challenge(response):
            return True
        raw_text = getattr(response, "text", "")
        if isinstance(raw_text, str) and raw_text:
            lower = raw_text.lower()
            if "phapp" not in lower and "refinesearch" not in lower:
                if isinstance(status_code, int) and status_code in (401, 403, 429, 503):
                    if any(marker in lower for marker in self._WAF_BLOCK_MARKERS):
                        return True
                elif "<title>access denied" in lower or "<title>just a moment" in lower:
                    return True
        return False

    def _mark_blocked(self, http_status: Optional[int], stage: str) -> None:
        status_label = f"HTTP {http_status}" if isinstance(http_status, int) else "anti-bot challenge"
        self.logger.warning(
            f"Virtusa blocked automated access ({status_label}) during {stage}; "
            f"aggregator coverage active via {self.AGGREGATOR_FALLBACK_LABEL}."
        )
        self.set_diagnostic_status(
            STATUS_BLOCKED,
            (
                f"Virtusa returned {status_label} (access blocked during {stage}); "
                f"aggregator coverage active via {self.AGGREGATOR_FALLBACK_LABEL}. "
                f"Set ENABLE_VIRTUSA_SCRAPER=false to suppress."
            ),
            http_status=http_status if isinstance(http_status, int) else 403,
        )

    @classmethod
    def _extract_phapp_ddo(cls, html_text: str) -> Optional[dict]:
        """Extract the JSON object assigned to window.phApp.ddo from Phenom SSR HTML."""
        if not isinstance(html_text, str) or "phApp.ddo" not in html_text:
            return None
        decoder = json.JSONDecoder()
        for match in cls._PHAPP_DDO_RE.finditer(html_text):
            brace_idx = html_text.find("{", match.end())
            if brace_idx == -1:
                continue
            try:
                parsed, _ = decoder.raw_decode(html_text, brace_idx)
                if isinstance(parsed, dict):
                    return parsed
            except (ValueError, TypeError):
                continue
        return None

    @classmethod
    def _extract_widgets_jobs(cls, data: Any) -> Tuple[List[dict], int, bool]:
        """Extract (jobs_list, total_hits, valid_schema) from Phenom /widgets JSON response."""
        if not isinstance(data, dict):
            return [], 0, False
        for key in ("refineSearch", "eagerLoadRefineSearch"):
            section = data.get(key)
            if isinstance(section, dict):
                section_data = section.get("data")
                if isinstance(section_data, dict) and isinstance(section_data.get("jobs"), list):
                    raw_total = (
                        section.get("totalHits")
                        if section.get("totalHits") is not None
                        else section_data.get("totalHits", section.get("hits", 0))
                    )
                    total = int(raw_total) if isinstance(raw_total, (int, float)) else 0
                    return [j for j in section_data["jobs"] if isinstance(j, dict)], total, True
        if isinstance(data.get("jobs"), list):
            raw_total = data.get("totalHits", len(data["jobs"]))
            total = int(raw_total) if isinstance(raw_total, (int, float)) else 0
            return [j for j in data["jobs"] if isinstance(j, dict)], total, True
        return [], 0, False

    @classmethod
    def _extract_html_postings(cls, listing_html: str) -> List[dict]:
        """Fallback extraction from phApp.ddo, JSON-LD JobPosting blocks, or /job/ anchor links."""
        if not isinstance(listing_html, str) or not listing_html.strip():
            return []

        ddo = cls._extract_phapp_ddo(listing_html)
        if ddo:
            jobs, _, valid = cls._extract_widgets_jobs(ddo)
            if valid:
                return jobs

        soup = BeautifulSoup(listing_html, "html.parser")
        ld_jobs: List[dict] = []
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            text = script.string or script.get_text() or ""
            if not text.strip():
                continue
            try:
                payload = json.loads(text)
            except (ValueError, TypeError):
                continue
            nodes = payload if isinstance(payload, list) else (
                payload.get("@graph", [payload]) if isinstance(payload, dict) else []
            )
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                if str(node.get("@type") or "").strip().lower() != "jobposting":
                    continue
                ld_jobs.append(node)
        if ld_jobs:
            return ld_jobs

        link_jobs: List[dict] = []
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"].strip()
            if "/job/" not in href.lower():
                continue
            title = clean_text(html.unescape(anchor.get_text(" ", strip=True)))
            if not title:
                continue
            link_jobs.append({
                "title": title,
                "url": cls._join_portal_url(href),
            })
        return link_jobs

    @classmethod
    def _extract_detail_text(cls, raw_text: str) -> str:
        """Extract job description/qualifications from Phenom jobDetail phApp.ddo, JSON-LD, or HTML."""
        if not isinstance(raw_text, str) or not raw_text.strip():
            return ""
        ddo = cls._extract_phapp_ddo(raw_text)
        if ddo:
            job_detail = ddo.get("jobDetail")
            if isinstance(job_detail, dict):
                job_data = (job_detail.get("data") or {}).get("job")
                if isinstance(job_data, dict):
                    extracted = extract_dict_details(job_data, cls.DETAIL_FIELDS)
                    if extracted:
                        return extracted

        soup = BeautifulSoup(raw_text, "html.parser")
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            text = script.string or script.get_text() or ""
            if not text.strip():
                continue
            try:
                payload = json.loads(text)
            except (ValueError, TypeError):
                continue
            nodes = payload if isinstance(payload, list) else [payload]
            for node in nodes:
                if isinstance(node, dict) and str(node.get("@type") or "").strip().lower() == "jobposting":
                    extracted = extract_dict_details(
                        node, ("description", "qualifications", "experienceRequirements", "responsibilities")
                    )
                    if extracted:
                        return extracted

        return extract_html_detail_text(raw_text)

    @classmethod
    def _collect_location_strings(cls, item: dict) -> List[str]:
        values: List[str] = []
        for field_name in ("country", "countryCode", "city", "state", "location", "cityStateCountry"):
            val = item.get(field_name)
            if isinstance(val, str) and val.strip():
                values.append(clean_text(val).lower())
            elif isinstance(val, list):
                for entry in val:
                    if isinstance(entry, str) and entry.strip():
                        values.append(clean_text(entry).lower())

        multi_loc = item.get("multi_location") or item.get("multi_location_array")
        if isinstance(multi_loc, list):
            for entry in multi_loc:
                if isinstance(entry, str) and entry.strip():
                    values.append(clean_text(entry).lower())
                elif isinstance(entry, dict):
                    for sub in entry.values():
                        if isinstance(sub, str) and sub.strip():
                            values.append(clean_text(sub).lower())

        job_location = item.get("jobLocation")
        loc_nodes = job_location if isinstance(job_location, list) else ([job_location] if isinstance(job_location, dict) else [])
        for loc in loc_nodes:
            if not isinstance(loc, dict):
                continue
            address = loc.get("address") if isinstance(loc.get("address"), dict) else loc
            for addr_key in ("addressCountry", "addressLocality", "addressRegion"):
                val = address.get(addr_key)
                if isinstance(val, str) and val.strip():
                    values.append(clean_text(val).lower())
        return values

    @classmethod
    def _is_sri_lanka_listing(cls, item: dict, filtered_query: bool = False) -> bool:
        """Verify posting belongs to Sri Lanka; excludes explicit non-Sri-Lanka locations."""
        loc_strings = cls._collect_location_strings(item)
        if not loc_strings:
            return filtered_query
        for text in loc_strings:
            if text in {"lk", "lka"}:
                return True
            if any(token in text for token in cls.SRI_LANKA_TOKENS):
                return True
        return False

    @classmethod
    def _extract_city(cls, item: dict) -> str:
        city = item.get("city")
        if isinstance(city, str) and city.strip():
            return clean_text(city)
        job_location = item.get("jobLocation")
        if isinstance(job_location, dict):
            address = job_location.get("address")
            if isinstance(address, dict) and isinstance(address.get("addressLocality"), str):
                return clean_text(address["addressLocality"])
        return ""

    @classmethod
    def _join_portal_url(cls, raw_url: str) -> str:
        """Resolve a relative or absolute Phenom URL while preserving the /careers/job-search prefix."""
        cleaned = (raw_url or "").strip()
        if not cleaned:
            return cls.SEARCH_PAGE_URL
        if cleaned.startswith(("http://", "https://")):
            return cleaned
        if cleaned.startswith("/careers/job-search"):
            return urllib.parse.urljoin(cls.ORIGIN_URL, cleaned)
        if cleaned.startswith("/"):
            return f"{cls.BASE_URL.rstrip('/')}{cleaned}"
        return urllib.parse.urljoin(f"{cls.BASE_URL.rstrip('/')}/", cleaned)

    @classmethod
    def _resolve_job_url(cls, item: dict) -> str:
        for key in ("jobUrl", "canonicalUrl", "url", "applyUrl"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                return cls._join_portal_url(val)
        for id_key in ("jobSeqNo", "reqId", "jobId", "id"):
            val = item.get(id_key)
            if val is not None and str(val).strip():
                return f"{cls.JOB_BASE_URL}/{urllib.parse.quote(str(val).strip())}"
        return cls.SEARCH_PAGE_URL

    def _process_postings(
        self,
        postings: List[dict],
        filtered_query: bool,
        seen_urls: Set[str],
        found_jobs: List[Job],
        pending_candidates: List[Tuple[int, str, str, str, str]],
    ) -> None:
        diag = self.last_diagnostic
        for item in postings:
            if not isinstance(item, dict):
                continue
            if not self._is_sri_lanka_listing(item, filtered_query=filtered_query):
                continue

            raw_title = clean_text(
                html.unescape(str(item.get("title") or item.get("jobTitle") or item.get("name") or ""))
            )
            if not raw_title:
                diag.record_skip("incomplete")
                continue

            job_url = self._resolve_job_url(item)
            diag.raw_count += 1
            if job_url in seen_urls:
                diag.record_skip("duplicate")
                continue
            seen_urls.add(job_url)

            city = self._extract_city(item)
            display_title = (
                f"{raw_title} ({city})"
                if city and city.lower() not in raw_title.lower()
                else raw_title
            )
            inline_details = extract_dict_details(item, self.DETAIL_FIELDS)

            if is_relevant_job(raw_title):
                job = self.build_classified_job(
                    title=display_title,
                    company=self.COMPANY,
                    url=job_url,
                    source=self.name,
                    details=inline_details,
                    match_title=raw_title,
                ) or Job(
                    title=display_title,
                    company=self.COMPANY,
                    url=job_url,
                    source=self.name,
                )
                found_jobs.append(job)
                diag.record_match(job.alert_type)
                continue

            if not self.needs_detail_evaluation(raw_title):
                diag.record_skip(self.classify_skip_reason(raw_title))
                continue

            pending_candidates.append(
                (self.candidate_priority(raw_title), raw_title, display_title, job_url, inline_details)
            )

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls: Set[str] = set()
        pending_candidates: List[Tuple[int, str, str, str, str]] = []
        diag = self.reset_diagnostic()

        if not self._is_enabled():
            self.logger.info(
                f"Direct Virtusa scraping disabled (Akamai WAF-gated; ENABLE_VIRTUSA_SCRAPER=false); "
                f"relying on aggregator coverage ({self.AGGREGATOR_FALLBACK_LABEL})."
            )
            self.set_diagnostic_status(
                STATUS_SKIPPED,
                (
                    f"Direct scraping disabled (Akamai WAF-gated); "
                    f"relying on aggregator coverage ({self.AGGREGATOR_FALLBACK_LABEL})."
                ),
            )
            return found_jobs

        session = http_client.create_session(
            headers={
                **DEFAULT_HEADERS,
                "Referer": f"{self.BASE_URL}/global/en",
            }
        )

        warmup_html = ""
        any_success = False
        widgets_succeeded = False

        # Step 1: Warm session against dedicated Phenom career portal (www.virtusa.com/careers/job-search)
        try:
            warm_resp = session.get(self.SEARCH_PAGE_URL, timeout=20)
            warm_status = getattr(warm_resp, "status_code", None)
            if isinstance(warm_status, int):
                diag.http_status = warm_status
            if self._is_blocked_response(warm_resp):
                self._mark_blocked(warm_status, "career portal warm-up")
                return found_jobs
            warm_resp.raise_for_status()
            any_success = True
            warmup_html = warm_resp.text if isinstance(getattr(warm_resp, "text", None), str) else ""
        except http_client.RequestException as exc:
            resp = getattr(exc, "response", None)
            resp_status = getattr(resp, "status_code", None)
            if resp is not None and self._is_blocked_response(resp):
                self._mark_blocked(resp_status, "career portal warm-up")
                return found_jobs
            self.logger.warning(f"Virtusa career portal warm-up failed: {exc}")
            # Continue to Tier 1 API in case direct widgets endpoint is reachable

        # Step 2 (Tier 1): Query Phenom People POST /widgets (refineSearch filtered to Sri Lanka)
        api_headers = http_client.sanitize_headers({
            **DEFAULT_HEADERS,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": self.ORIGIN_URL,
            "Referer": self.SEARCH_PAGE_URL,
        })
        for page in range(self.max_pages):
            offset = page * self.page_size
            payload = {
                "ddoKey": "refineSearch",
                "jobs": True,
                "from": offset,
                "size": self.page_size,
                "sort": {"order": "desc", "field": "dateCreated"},
                "counts": True,
                "all_fields": ["country", "city", "state", "category", "type"],
                "selected_fields": {"country": ["Sri Lanka"]},
            }
            try:
                response = session.post(
                    self.WIDGETS_API_URL,
                    headers=api_headers,
                    json=payload,
                    timeout=25,
                )
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int):
                    diag.http_status = status_code
                if self._is_blocked_response(response):
                    self._mark_blocked(status_code, "widgets API query")
                    return found_jobs
                response.raise_for_status()
                data = response.json()
                postings, total_hits, valid = self._extract_widgets_jobs(data)
                if not valid:
                    self.logger.warning("Virtusa widgets API returned unexpected payload structure.")
                    break
                any_success = True
                widgets_succeeded = True
                if not postings:
                    break
                self._process_postings(
                    postings,
                    filtered_query=True,
                    seen_urls=seen_urls,
                    found_jobs=found_jobs,
                    pending_candidates=pending_candidates,
                )
                if len(postings) < self.page_size or (total_hits and offset + len(postings) >= total_hits):
                    break
            except http_client.RequestException as exc:
                resp = getattr(exc, "response", None)
                resp_status = getattr(resp, "status_code", None)
                if resp is not None and self._is_blocked_response(resp):
                    self._mark_blocked(resp_status, "widgets API query")
                    return found_jobs
                self.logger.warning(f"Virtusa widgets API request failed (offset {offset}): {exc}")
                if not any_success and not warmup_html:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(exc), http_status=resp_status)
                break
            except Exception as exc:
                self.logger.warning(f"Virtusa widgets API parsing error (offset {offset}): {exc}")
                if not any_success and not warmup_html:
                    self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(exc))
                break

        # Step 3 (Tier 2): Fallback to embedded phApp.ddo / JSON-LD / HTML job links from warm-up HTML
        if not widgets_succeeded and warmup_html:
            html_postings = self._extract_html_postings(warmup_html)
            if html_postings:
                self._process_postings(
                    html_postings,
                    filtered_query=False,
                    seen_urls=seen_urls,
                    found_jobs=found_jobs,
                    pending_candidates=pending_candidates,
                )

        # Step 4: Evaluate pending candidates (inline first, bounded detail fetches when needed)
        pending_candidates.sort(key=lambda item: item[0])
        detail_blocked = False
        for _, raw_title, display_title, job_url, inline_details in pending_candidates:
            details = inline_details
            exp_verdict = assess_experience_eligibility(inline_details) if inline_details else None
            inline_decided = exp_verdict is not None
            if not inline_decided and not detail_blocked and job_url != self.SEARCH_PAGE_URL:
                if diag.detail_fetches_used < self.max_detail_fetches:
                    diag.detail_fetches_used += 1
                    try:
                        detail_resp = session.get(
                            job_url,
                            headers=http_client.sanitize_headers({
                                **DEFAULT_HEADERS,
                                "Referer": self.SEARCH_PAGE_URL,
                            }),
                            timeout=15,
                        )
                        if self._is_blocked_response(detail_resp):
                            detail_blocked = True
                            self.logger.warning(
                                f"Virtusa detail fetch blocked (HTTP {getattr(detail_resp, 'status_code', 'challenge')}) "
                                f"at {job_url}; falling back to inline summaries."
                            )
                        elif getattr(detail_resp, "status_code", 200) < 400:
                            fetched = self._extract_detail_text(getattr(detail_resp, "text", ""))
                            if fetched:
                                details = " ".join(p for p in (inline_details, fetched) if p)
                    except http_client.RequestException as detail_exc:
                        detail_err_resp = getattr(detail_exc, "response", None)
                        if detail_err_resp is not None and self._is_blocked_response(detail_err_resp):
                            detail_blocked = True
                        self.logger.warning(f"Virtusa detail fetch failed for {job_url}: {detail_exc}")
                else:
                    diag.detail_fetches_skipped_cap += 1

            job = self.build_classified_job(
                title=display_title,
                company=self.COMPANY,
                url=job_url,
                source=self.name,
                details=details,
                match_title=raw_title,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(raw_title, details=details))

        if diag.status == STATUS_NETWORK_ERROR:
            return found_jobs

        self.finalize_diagnostic(
            empty_confirmed=(widgets_succeeded or any_success) and diag.raw_count == 0,
            note="No active Sri Lanka openings returned." if (widgets_succeeded or any_success) and diag.raw_count == 0 else "",
        )
        return found_jobs
