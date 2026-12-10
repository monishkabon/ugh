import logging
from abc import ABC, abstractmethod
from typing import Any, Callable, List, Optional, Sequence

from bs4 import BeautifulSoup
import requests

from config.settings import DEFAULT_HEADERS
from models.job import Job
from utils.matcher import classify_job_alert_type
from utils.text import clean_text

logger = logging.getLogger(__name__)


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

    DEFAULT_MAX_DETAIL_FETCHES = 20

    def __init__(self, name: str, max_detail_fetches: int = DEFAULT_MAX_DETAIL_FETCHES):
        self.name = name
        self.max_detail_fetches = max_detail_fetches
        self.logger = logging.getLogger(f"scraper.{self.name}")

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
        alert_type = classify_job_alert_type(eval_title, details=details)
        if not alert_type:
            return None
        return Job(
            title=title,
            company=company,
            url=url,
            source=source,
            alert_type=alert_type,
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
