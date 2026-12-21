from dataclasses import dataclass, field
import logging
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Sequence

from bs4 import BeautifulSoup
import requests

from config.settings import DEFAULT_HEADERS, DEFAULT_MAX_DETAIL_FETCHES as SETTINGS_MAX_DETAIL_FETCHES
from models.job import ALERT_TYPE_ENTRY_LEVEL, Job
from utils.matcher import (
    classify_job_alert_type,
    classify_job_with_basis,
    is_early_career_candidate,
    is_relevant_job,
    matches_early_career,
    matches_internship,
    matches_non_target_domain,
    matches_role,
    matches_senior_or_managerial,
)
from utils.text import clean_text

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_EMPTY_CONFIRMED = "empty_confirmed"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_BLOCKED = "blocked"
STATUS_LAYOUT_MISMATCH = "layout_mismatch"
STATUS_API_ERROR = "api_error"
STATUS_NETWORK_ERROR = "network_error"

DEGRADED_STATUSES = frozenset({
    STATUS_RATE_LIMITED,
    STATUS_BLOCKED,
    STATUS_LAYOUT_MISMATCH,
    STATUS_API_ERROR,
    STATUS_NETWORK_ERROR,
})


@dataclass
class PortalDiagnostic:
    """Structured per-portal execution diagnostic recorded during a scrape run."""

    portal_name: str
    status: str = STATUS_OK
    http_status: Optional[int] = None
    raw_count: int = 0
    detail_fetches_used: int = 0
    detail_fetches_skipped_cap: int = 0
    matched_internships: int = 0
    matched_entry_level: int = 0
    skip_reasons: Dict[str, int] = field(default_factory=dict)
    message: str = ""

    def record_skip(self, reason: str, count: int = 1) -> None:
        if not reason or count <= 0:
            return
        self.skip_reasons[reason] = self.skip_reasons.get(reason, 0) + count

    def record_match(self, alert_type: str) -> None:
        if alert_type == ALERT_TYPE_ENTRY_LEVEL:
            self.matched_entry_level += 1
        else:
            self.matched_internships += 1

    @property
    def total_matched(self) -> int:
        return self.matched_internships + self.matched_entry_level

    @property
    def is_degraded(self) -> bool:
        return self.status in DEGRADED_STATUSES

    def format_line(self) -> str:
        http_part = f"http={self.http_status}" if self.http_status is not None else "http=n/a"
        skips = ", ".join(
            f"{k}={v}" for k, v in sorted(self.skip_reasons.items()) if v > 0
        ) or "none"
        msg_part = f" | note={self.message}" if self.message else ""
        return (
            f"[{self.status}] {self.portal_name}: {http_part} raw={self.raw_count} "
            f"matched={self.total_matched} (intern={self.matched_internships}, entry={self.matched_entry_level}) "
            f"details={self.detail_fetches_used} capped={self.detail_fetches_skipped_cap} "
            f"skipped=[{skips}]{msg_part}"
        )


def extract_html_detail_text(raw_html: Any) -> str:
    """Extract readable main-content text from an HTML detail page."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    container = soup.find("main") or soup.find("article") or soup.body or soup
    return clean_text(container.get_text(" ", strip=True))


def extract_dict_details(item: dict, text_fields: Sequence[str]) -> str:
    """Extract normalized qualification/description details from an API item dict."""
    if not isinstance(item, dict):
        return ""

    parts: List[str] = []
    for key in text_fields:
        val = item.get(key)
        if isinstance(val, dict):
            val = (
                val.get("rendered")
                or val.get("label")
                or val.get("text")
                or val.get("name")
                or ""
            )
        if isinstance(val, str) and val.strip():
            cleaned = (
                extract_html_detail_text(val) if "<" in val and ">" in val else clean_text(val)
            )
            if cleaned:
                parts.append(cleaned)

    for level_key in ("experienceLevel", "experience_level", "seniority", "jobLevel"):
        level_val = item.get(level_key)
        if isinstance(level_val, dict):
            level_val = level_val.get("label") or level_val.get("name") or ""
        if isinstance(level_val, str) and level_val.strip():
            parts.append(f"Experience level: {clean_text(level_val)}")

    for type_key in ("typeOfEmployment", "job_type", "employment_type", "workerType"):
        type_val = item.get(type_key)
        if isinstance(type_val, dict):
            type_val = type_val.get("label") or type_val.get("name") or ""
        if isinstance(type_val, str) and type_val.strip():
            parts.append(f"Employment type: {clean_text(type_val)}")

    min_exp = item.get("min_experience", item.get("minimumExperience"))
    max_exp = item.get("max_experience", item.get("maximumExperience"))
    if min_exp is not None and max_exp is not None:
        parts.append(f"Experience: {min_exp}-{max_exp} years")
    elif max_exp is not None:
        parts.append(f"Experience: up to {max_exp} years")
    elif min_exp is not None:
        parts.append(f"Experience: {min_exp} years")

    return " ".join(parts)


class BaseScraper(ABC):
    """Abstract base class for all site scrapers."""

    DEFAULT_MAX_DETAIL_FETCHES = SETTINGS_MAX_DETAIL_FETCHES

    def __init__(self, name: str, max_detail_fetches: Optional[int] = None):
        self.name = name
        self.max_detail_fetches = (
            self.DEFAULT_MAX_DETAIL_FETCHES
            if max_detail_fetches is None
            else max_detail_fetches
        )
        self.logger = logging.getLogger(f"scraper.{self.name}")
        self.last_diagnostic = PortalDiagnostic(portal_name=self.name)

    def reset_diagnostic(self) -> PortalDiagnostic:
        self.last_diagnostic = PortalDiagnostic(portal_name=self.name)
        return self.last_diagnostic

    def set_diagnostic_status(
        self,
        status: str,
        message: str = "",
        http_status: Optional[int] = None,
    ) -> None:
        self.last_diagnostic.status = status
        if message:
            self.last_diagnostic.message = message
        if http_status is not None:
            self.last_diagnostic.http_status = http_status

    def finalize_diagnostic(self, empty_confirmed: bool = False, note: str = "") -> PortalDiagnostic:
        diag = self.last_diagnostic
        if diag.status == STATUS_OK and diag.raw_count == 0:
            if empty_confirmed:
                diag.status = STATUS_EMPTY_CONFIRMED
                if note and not diag.message:
                    diag.message = note
            else:
                diag.status = STATUS_LAYOUT_MISMATCH
                if not diag.message:
                    diag.message = note or "No listings parsed and no empty-state marker found."
        elif note and not diag.message:
            diag.message = note
        return diag

    @staticmethod
    def needs_detail_evaluation(title: str) -> bool:
        """True when a posting requires detail text to decide vague-internship domain or entry-level eligibility."""
        if not title or is_relevant_job(title) or matches_non_target_domain(title):
            return False
        return matches_internship(title) or is_early_career_candidate(title)

    @staticmethod
    def candidate_priority(title: str) -> int:
        """Lower number = higher priority for bounded detail-page fetches."""
        if matches_internship(title):
            return 0
        if matches_early_career(title):
            return 1
        return 2

    def classify_skip_reason(self, title: str, details: str = "") -> str:
        """Infer a human-readable exclusion reason when a candidate does not match."""
        if not title or not title.strip():
            return "incomplete"
        if matches_senior_or_managerial(title) and not is_early_career_candidate(title):
            return "senior"
        if not matches_role(title) and not matches_internship(title):
            return "non_role"
        if matches_internship(title) and not matches_role(title):
            return "non_role"
        if details:
            return "over_2yr_exp"
        return "no_early_career_signal"

    @abstractmethod
    def scrape(self) -> List[Job]:
        """Execute scraping logic and return a list of matched Job objects."""
        pass

    def build_classified_job(
        self,
        title: str,
        company: str,
        url: str,
        source: str,
        details: str = "",
        match_title: Optional[str] = None,
    ) -> Optional[Job]:
        """Classify a posting and return a Job when internship or entry-level rules match."""
        eval_title = match_title if match_title is not None else title
        alert_type, match_basis = classify_job_with_basis(eval_title, details=details)
        if not alert_type:
            return None
        return Job(
            title=title,
            company=company,
            url=url,
            source=source,
            alert_type=alert_type,
            match_basis=match_basis,
        )

    def fetch_detail_text(
        self,
        url: str,
        headers: Optional[dict] = None,
        listing_html: str = "",
        timeout: int = 15,
        session: Optional[requests.Session] = None,
        json_extractor: Optional[Callable[[Any], str]] = None,
    ) -> str:
        """Fetch and extract detail text for a single candidate posting without raising."""
        self.last_diagnostic.detail_fetches_used += 1
        try:
            req_headers = headers if headers is not None else DEFAULT_HEADERS
            response = (
                session.get(url, headers=req_headers, timeout=timeout)
                if session is not None
                else requests.get(url, headers=req_headers, timeout=timeout)
            )
            if getattr(response, "status_code", 200) >= 400:
                self.logger.warning(
                    f"{self.name} detail request returned HTTP {response.status_code} for {url}"
                )
                return ""
            if json_extractor is not None:
                data = response.json()
                return clean_text(json_extractor(data) or "")
            raw_text = getattr(response, "text", "")
            if not isinstance(raw_text, str) or not raw_text.strip():
                return ""
            if listing_html and raw_text == listing_html:
                return ""
            return extract_html_detail_text(raw_text)
        except Exception as exc:
            self.logger.warning(f"{self.name} detail fetch failed for {url}: {exc}")
            return ""
