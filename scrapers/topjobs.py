from dataclasses import dataclass, field
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from config import settings
from config.settings import DEFAULT_HEADERS
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from scrapers import http_client
from scrapers.base import (
    IPV4_CURL_OPTIONS,
    STATUS_BLOCKED,
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    build_error_diagnostic,
    log_http_403_diagnostic,
)
from utils.matcher import (
    assess_experience_eligibility,
    classify_job_with_basis,
    find_matching_role,
    is_relevant_job,
    matches_early_career,
    matches_internship,
    matches_non_target_domain,
    matches_role,
    matches_role_in_details,
    matches_senior_or_managerial,
)
from utils.text import clean_text

DETAIL_MODE_TEXT_RICH = "text_rich"
DETAIL_MODE_IMAGE_ONLY = "image_only"
DETAIL_MODE_EMPTY_OR_FAILED = "empty_or_failed"

FA_ORDER: Tuple[str, ...] = ("SDQ", "HNS", "ITT")
DEFAULT_FA_CODES: Tuple[str, ...] = ("SDQ", "HNS")
OPTIONAL_FA_CODES: Tuple[str, ...] = ("ITT",)
ALL_FA_LABELS: Dict[str, str] = {
    "SDQ": "IT-Sware/DB/QA/Web/Graphics/GIS",
    "HNS": "IT-HWare/Networks/Systems",
    "ITT": "IT-Telecoms",
}
FA_URL_TEMPLATE = "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA={fa}"
TOPJOBS_BASE_URL = "https://www.topjobs.lk/"


@dataclass
class TopJobsCandidate:
    """Deduplicated TopJobs listing collected across one or more IT functional areas."""

    vacancy_key: str
    title: str
    company: str
    url: str
    source_fas: List[str] = field(default_factory=list)
    listing_html: str = ""
    order_index: int = 0

    def add_fa(self, fa_code: str) -> None:
        if fa_code and fa_code not in self.source_fas:
            self.source_fas.append(fa_code)

    @property
    def source_fa(self) -> str:
        ordered = [fa for fa in FA_ORDER if fa in self.source_fas]
        extras = [fa for fa in self.source_fas if fa not in FA_ORDER]
        return ",".join(ordered + extras)


@dataclass(frozen=True)
class DetailContent:
    """Classification result for a fetched TopJobs JobAdvertismentServlet page."""

    mode: str
    text: str
    advert_image_url: Optional[str] = None


class TopJobsScraper(BaseScraper):
    """Scrapes targeted TopJobs.lk IT functional areas with pre-fetch gating and image-only fallback."""

    DEFAULT_FA_CODES = DEFAULT_FA_CODES
    OPTIONAL_FA_CODES = OPTIONAL_FA_CODES
    ALL_FA_LABELS = ALL_FA_LABELS
    CATEGORY_URLS = [FA_URL_TEMPLATE.format(fa=fa) for fa in DEFAULT_FA_CODES]
    MIN_DETAIL_TEXT_CHARS = 120
    IPV4_CURL_OPTIONS = IPV4_CURL_OPTIONS
    DEFAULT_CONNECT_TIMEOUT = 10
    DEFAULT_READ_TIMEOUT = 20
    DEFAULT_DETAIL_READ_TIMEOUT = 15

    _CHROME_TAGS = (
        "script",
        "style",
        "nav",
        "header",
        "footer",
        "noscript",
        "form",
        "select",
        "option",
        "button",
    )

    _MODAL_BOILERPLATE_RE = re.compile(
        r"×?\s*Seems you have change your Email address!.*?Yes\s+No",
        re.IGNORECASE | re.DOTALL,
    )

    _BOILERPLATE_PATTERNS = (
        _MODAL_BOILERPLATE_RE,
        re.compile(
            r"Apply for jobs from your topjobs account(?:\s+or\s+create\s+a\s+new\s+account)?"
            r"(?:\s+to\s+track\s+your\s+applications?)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Please\s+(?:sign|log)\s*in\s+to\s+(?:your\s+)?topjobs(?:\s+account)?(?:\s+to\s+apply)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Don'?t\s+have\s+(?:a\s+)?topjobs\s+account\??(?:\s*Register\s*(?:now|here|free)?)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Already\s+have\s+(?:a\s+)?topjobs\s+account\??(?:\s*(?:Sign|Log)\s*in\s*(?:now|here)?)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Please\s+refer\s+(?:to\s+)?the\s+(?:vacancy|advert(?:isement)?|image|flyer|poster)"
            r"(?:\s+(?:above|below))?(?:\s+for\s+(?:more\s+)?details)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Refer\s+(?:to\s+)?the\s+(?:vacancy|advert(?:isement)?|image)"
            r"(?:\s+(?:above|below))?(?:\s+for\s+(?:more\s+)?details)?\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"Click\s+(?:here|on\s+the\s+image)\s+to\s+(?:view|enlarge|apply)[^.\n]*\.?",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?<![a-z0-9])(?:"
            r"Back\s+to\s+vacancies|"
            r"Print\s+this\s+vacancy|"
            r"Share\s+this\s+vacancy|"
            r"Email\s+this\s+vacancy|"
            r"Report\s+this\s+vacancy|"
            r"Save\s+this\s+vacancy|"
            r"Create\s+job\s+alert|"
            r"Apply\s+Online|"
            r"Apply\s+Now|"
            r"Copyright\s*©?\s*\d{4}[^.\n]*topjobs[^.\n]*|"
            r"topjobs\s+Sri\s+Lanka|"
            r"All\s+rights\s+reserved|"
            r"Terms\s*(?:&|and)\s*Conditions|"
            r"Privacy\s+Policy"
            r")(?![a-z0-9])\.?",
            re.IGNORECASE,
        ),
    )

    _DECORATIVE_IMAGE_RE = re.compile(
        r"(?<![a-z0-9])(?:"
        r"logo|icon|favicon|sprite|badge|social|facebook|linkedin|twitter|whatsapp|"
        r"pixel|analytics|tracking|loader|spinner|avatar|btn|button|arrow|close|"
        r"spacer|blank|topjobs[_-]?logo"
        r")(?![a-z0-9])",
        re.IGNORECASE,
    )

    def __init__(
        self,
        enable_itt: Optional[bool] = None,
        max_detail_fetches: Optional[int] = None,
        image_text_extractor: Optional[Callable[[str], str]] = None,
        connect_timeout: Optional[int] = None,
        read_timeout: Optional[int] = None,
    ):
        super().__init__("TopJobs", max_detail_fetches=max_detail_fetches)
        self.enable_itt = self._resolve_enable_itt(enable_itt)
        self.image_text_extractor = image_text_extractor
        self.connect_timeout = self._resolve_timeout_setting(
            connect_timeout, "TOPJOBS_CONNECT_TIMEOUT", settings.TOPJOBS_CONNECT_TIMEOUT
        )
        self.read_timeout = self._resolve_timeout_setting(
            read_timeout, "TOPJOBS_READ_TIMEOUT", settings.TOPJOBS_READ_TIMEOUT
        )
        self.request_timeout: Tuple[int, int] = (self.connect_timeout, self.read_timeout)
        self.detail_timeout: Tuple[int, int] = (
            self.connect_timeout,
            min(self.read_timeout, self.DEFAULT_DETAIL_READ_TIMEOUT),
        )
        self.active_fa_codes: Tuple[str, ...] = (
            DEFAULT_FA_CODES + OPTIONAL_FA_CODES if self.enable_itt else DEFAULT_FA_CODES
        )
        self.category_urls: List[str] = [
            FA_URL_TEMPLATE.format(fa=fa) for fa in self.active_fa_codes
        ]
        self.last_telemetry: Dict[str, Any] = self._empty_telemetry()

    @staticmethod
    def _resolve_timeout_setting(
        explicit: Optional[int],
        env_key: str,
        default_value: int,
    ) -> int:
        if explicit is not None and explicit > 0:
            return int(explicit)
        raw = (os.getenv(env_key, "") or "").strip()
        if raw:
            try:
                parsed = int(raw)
                if parsed > 0:
                    return parsed
            except ValueError:
                pass
        return int(default_value) if default_value > 0 else 10

    @staticmethod
    def _resolve_enable_itt(enable_itt: Optional[bool]) -> bool:
        if enable_itt is not None:
            return bool(enable_itt)
        if "ENABLE_TOPJOBS_ITT" in os.environ:
            return os.environ["ENABLE_TOPJOBS_ITT"].strip().lower() in ("1", "true", "yes")
        return bool(settings.ENABLE_TOPJOBS_ITT)

    def _empty_telemetry(self) -> Dict[str, Any]:
        return {
            "raw_by_fa": {fa: 0 for fa in self.active_fa_codes},
            "deduplicated_count": 0,
            "rejected_pre_fetch": 0,
            "detail_fetches_executed": 0,
            "detail_fetches_capped": 0,
            "detail_modes": {
                DETAIL_MODE_TEXT_RICH: 0,
                DETAIL_MODE_IMAGE_ONLY: 0,
                DETAIL_MODE_EMPTY_OR_FAILED: 0,
            },
        }

    @staticmethod
    def _extract_vacancy_key(ac: str, jc: str, ec: str, job_url: str) -> str:
        ac_clean, jc_clean, ec_clean = ac.strip(), jc.strip(), ec.strip()
        if ac_clean or jc_clean or ec_clean:
            return f"{ac_clean}:{jc_clean}:{ec_clean}"
        parts = urlsplit(job_url.strip())
        query_items = sorted(
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k.lower() != "pg"
        )
        return urlunsplit((
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path,
            urlencode(query_items),
            "",
        ))

    @staticmethod
    def _parse_pixel_dim(raw_val: Any) -> Optional[int]:
        if raw_val is None:
            return None
        match = re.match(r"^\s*(\d+)", str(raw_val))
        return int(match.group(1)) if match else None

    @classmethod
    def _strip_boilerplate_text(cls, text: str) -> str:
        if not text:
            return ""
        cleaned = text
        for pattern in cls._BOILERPLATE_PATTERNS:
            cleaned = pattern.sub(" ", cleaned)
        cleaned = clean_text(cleaned)
        if not re.search(r"[A-Za-z0-9]", cleaned):
            return ""
        # Strip leading/trailing isolated punctuation left behind by chrome removal
        cleaned = re.sub(r"^[\s|.,;:•·\-–—/]+|[\s|.,;:•·\-–—/]+$", "", cleaned)
        return clean_text(cleaned)

    @classmethod
    def _clean_detail_text(cls, raw_html: str) -> str:
        if not isinstance(raw_html, str) or not raw_html.strip():
            return ""
        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup(list(cls._CHROME_TAGS)):
            tag.decompose()
        container = soup.find("main") or soup.find("article") or soup.body or soup
        return cls._strip_boilerplate_text(container.get_text(" ", strip=True))

    @classmethod
    def _extract_advert_image_url(cls, soup: BeautifulSoup, page_url: str = "") -> Optional[str]:
        container = soup.find("main") or soup.find("article") or soup.body or soup
        for img in container.find_all("img"):
            src = (img.get("src") or img.get("data-src") or "").strip()
            if not src:
                continue
            src_lower = src.lower()
            if src_lower.startswith("data:image/svg"):
                continue
            if src_lower.startswith("data:image/gif") and len(src) < 200:
                continue

            width = cls._parse_pixel_dim(img.get("width"))
            height = cls._parse_pixel_dim(img.get("height"))
            if (width is not None and width <= 50) or (height is not None and height <= 50):
                continue

            path_part = "" if src_lower.startswith("data:") else urlsplit(src).path
            alt_text = str(img.get("alt") or "")
            classes = " ".join(img.get("class") or [])
            img_id = str(img.get("id") or "")
            meta_blob = f"{path_part} {alt_text} {classes} {img_id}"
            if cls._DECORATIVE_IMAGE_RE.search(meta_blob):
                continue

            if src_lower.startswith("data:"):
                return src
            return urljoin(page_url or TOPJOBS_BASE_URL, src)
        return None

    @classmethod
    def _classify_detail_page(cls, raw_html: str, page_url: str = "") -> DetailContent:
        if not isinstance(raw_html, str) or not raw_html.strip():
            return DetailContent(mode=DETAIL_MODE_EMPTY_OR_FAILED, text="", advert_image_url=None)
        try:
            soup = BeautifulSoup(raw_html, "html.parser")
        except Exception:
            return DetailContent(mode=DETAIL_MODE_EMPTY_OR_FAILED, text="", advert_image_url=None)

        for tag in soup(list(cls._CHROME_TAGS)):
            tag.decompose()

        advert_image_url = cls._extract_advert_image_url(soup, page_url=page_url)
        container = soup.find("main") or soup.find("article") or soup.body or soup
        cleaned_text = cls._strip_boilerplate_text(container.get_text(" ", strip=True))

        if advert_image_url:
            has_meaningful_text = (
                len(cleaned_text) >= cls.MIN_DETAIL_TEXT_CHARS
                or assess_experience_eligibility(cleaned_text) is not None
                or matches_role_in_details(cleaned_text)
            )
            if has_meaningful_text:
                return DetailContent(
                    mode=DETAIL_MODE_TEXT_RICH,
                    text=cleaned_text,
                    advert_image_url=advert_image_url,
                )
            return DetailContent(
                mode=DETAIL_MODE_IMAGE_ONLY,
                text=cleaned_text,
                advert_image_url=advert_image_url,
            )

        if cleaned_text:
            return DetailContent(
                mode=DETAIL_MODE_TEXT_RICH,
                text=cleaned_text,
                advert_image_url=None,
            )
        return DetailContent(mode=DETAIL_MODE_EMPTY_OR_FAILED, text="", advert_image_url=None)

    def _fetch_detail_html(
        self,
        url: str,
        listing_html: str = "",
        timeout: Optional[Any] = None,
        max_429_retries: int = 2,
        backoff_delays: Tuple[float, ...] = (5.0, 15.0),
    ) -> str:
        """Fetch raw HTML for a TopJobs detail page with IPv4 enforcement, split timeout, and 429 hygiene."""
        self._last_detail_http_status = None
        self._last_detail_diagnostic = None
        self.last_diagnostic.detail_fetches_used += 1
        req_headers = http_client.sanitize_headers(DEFAULT_HEADERS)
        req_timeout = timeout if timeout is not None else self.detail_timeout

        for attempt in range(max_429_retries + 1):
            attempt_start = time.monotonic()
            attempt_egress_mode = self.last_diagnostic.egress_mode or http_client.EGRESS_DIRECT
            attempt_egress_trail = self.last_diagnostic.egress_trail or ""
            try:
                egress_res = self.egress_get(
                    url,
                    headers=req_headers,
                    timeout=req_timeout,
                    curl_options=self.IPV4_CURL_OPTIONS,
                )
                attempt_egress_mode = egress_res.egress_mode
                attempt_egress_trail = egress_res.egress_trail
                if egress_res.exc is not None:
                    raise egress_res.exc
                response = egress_res.response
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                raw_status = getattr(response, "status_code", 200)
                status_code = raw_status if isinstance(raw_status, int) else 200
                self._last_detail_http_status = status_code

                if status_code == 429:
                    self.last_diagnostic.record_detail_429()
                    self._last_detail_diagnostic = build_error_diagnostic(
                        portal_name=self.name,
                        error_category=STATUS_RATE_LIMITED,
                        response=response,
                        url=url,
                        http_status=429,
                        ip_family="ipv4",
                        elapsed_ms=elapsed_ms,
                        phase="detail",
                        egress_mode=attempt_egress_mode,
                        egress_trail=attempt_egress_trail,
                    )
                    if self.is_cloudflare_challenge(response) or attempt >= max_429_retries:
                        self.logger.warning(f"{self.name} detail request returned HTTP 429 for {url}")
                        return ""
                    resp_headers = getattr(response, "headers", None)
                    retry_after = (
                        resp_headers.get("Retry-After")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else None
                    )
                    wait_s = self.compute_backoff_delay(
                        attempt + 1,
                        base_delays=backoff_delays,
                        retry_after=retry_after,
                    )
                    self.logger.warning(
                        f"{self.name} detail request returned HTTP 429 for {url} "
                        f"(attempt {attempt + 1}/{max_429_retries + 1}), backing off {wait_s:.1f}s."
                    )
                    time.sleep(wait_s)
                    continue

                if status_code >= 400:
                    if status_code == 403:
                        log_http_403_diagnostic(
                            source=self.name,
                            response=response,
                            url=url,
                            target_logger=self.logger,
                        )
                    self._last_detail_diagnostic = build_error_diagnostic(
                        portal_name=self.name,
                        error_category=STATUS_BLOCKED if status_code == 403 else STATUS_NETWORK_ERROR,
                        response=response,
                        url=url,
                        http_status=status_code,
                        ip_family="ipv4",
                        elapsed_ms=elapsed_ms,
                        phase="detail",
                        egress_mode=attempt_egress_mode,
                        egress_trail=attempt_egress_trail,
                    )
                    self.logger.warning(
                        f"{self.name} detail request returned HTTP {status_code} for {url}"
                    )
                    return ""

                raw_text = getattr(response, "text", "")
                if not isinstance(raw_text, str) or not raw_text.strip():
                    return ""
                if listing_html and raw_text == listing_html:
                    return ""
                return raw_text
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                resp = getattr(exc, "response", None)
                exc_status = getattr(resp, "status_code", None)
                if exc_status == 403:
                    log_http_403_diagnostic(
                        source=self.name,
                        response=resp,
                        url=url,
                        target_logger=self.logger,
                    )
                self._last_detail_diagnostic = build_error_diagnostic(
                    portal_name=self.name,
                    error_category=STATUS_RATE_LIMITED if exc_status == 429 else STATUS_NETWORK_ERROR,
                    response=resp,
                    exc=exc,
                    url=url,
                    http_status=exc_status if isinstance(exc_status, int) else None,
                    ip_family="ipv4",
                    elapsed_ms=elapsed_ms,
                    phase="detail",
                    egress_mode=attempt_egress_mode,
                    egress_trail=attempt_egress_trail,
                )
                if exc_status == 429:
                    self._last_detail_http_status = 429
                    self.last_diagnostic.record_detail_429()
                    if attempt < max_429_retries:
                        resp_headers = getattr(resp, "headers", None)
                        retry_after = (
                            resp_headers.get("Retry-After")
                            if resp_headers is not None and hasattr(resp_headers, "get")
                            else None
                        )
                        wait_s = self.compute_backoff_delay(
                            attempt + 1,
                            base_delays=backoff_delays,
                            retry_after=retry_after,
                        )
                        time.sleep(wait_s)
                        continue
                self.logger.warning(f"{self.name} detail fetch failed for {url}: {exc}")
                return ""
        return ""

    @staticmethod
    def _candidate_sort_key(candidate: TopJobsCandidate) -> Tuple[int, int, int]:
        """Prioritize confirmed early-career/intern tech roles from SDQ/HNS ahead of ambiguous titles."""
        title = candidate.title
        has_role = matches_role(title)
        is_intern = matches_internship(title)
        is_early = matches_early_career(title)

        if (is_early or is_intern) and has_role:
            tier = 0
        elif is_intern:
            tier = 1
        else:
            tier = 2

        fa_rank = 0 if ("SDQ" in candidate.source_fas or "HNS" in candidate.source_fas) else 1
        return (tier, fa_rank, candidate.order_index)

    @staticmethod
    def _evaluate_image_only_fallback(candidate: TopJobsCandidate) -> Tuple[Optional[str], str]:
        """Evaluate eligibility for image-only listings from title + normalized keywords + verified IT FA."""
        title = candidate.title
        if not title or matches_non_target_domain(title):
            return None, ""
        has_verified_fa = any(fa in ALL_FA_LABELS for fa in candidate.source_fas)
        if not has_verified_fa:
            return None, ""

        role_kw = find_matching_role(title)
        if matches_internship(title):
            if role_kw or has_verified_fa:
                return ALERT_TYPE_INTERNSHIP, f"image_only_fallback:{role_kw or candidate.source_fa}"
            return None, ""

        if (
            matches_early_career(title)
            and role_kw
            and not matches_senior_or_managerial(title)
        ):
            return ALERT_TYPE_ENTRY_LEVEL, f"image_only_fallback:{role_kw}"

        return None, ""

    def _run_image_text_extractor(self, advert_image_url: str) -> str:
        """Invoke optional OCR extensibility hook safely when configured."""
        if self.image_text_extractor is None or not advert_image_url:
            return ""
        try:
            extracted = self.image_text_extractor(advert_image_url)
            return self._strip_boilerplate_text(extracted) if isinstance(extracted, str) else ""
        except Exception as exc:
            self.logger.warning(f"TopJobs image_text_extractor failed for {advert_image_url}: {exc}")
            return ""

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        diag = self.reset_diagnostic()
        telemetry = self._empty_telemetry()
        candidates_by_key: Dict[str, TopJobsCandidate] = {}
        any_success = False
        last_error = ""
        last_exc: Optional[BaseException] = None
        last_resp: Any = None
        last_url: Optional[str] = None
        last_elapsed_ms: Optional[int] = None
        last_egress_mode: str = http_client.EGRESS_DIRECT
        last_egress_trail: str = ""
        order_counter = 0

        # Phase 1: Fetch all enabled IT functional areas with per-category error isolation
        for fa_code in self.active_fa_codes:
            category_url = FA_URL_TEMPLATE.format(fa=fa_code)
            req_start = time.monotonic()
            response = None
            try:
                egress_res = self.egress_get(
                    category_url,
                    headers=DEFAULT_HEADERS,
                    timeout=self.request_timeout,
                    curl_options=self.IPV4_CURL_OPTIONS,
                )
                last_egress_mode = egress_res.egress_mode
                last_egress_trail = egress_res.egress_trail
                if egress_res.exc is not None:
                    raise egress_res.exc
                response = egress_res.response
                diag.http_status = response.status_code
                self.raise_for_status(response, url=category_url)
                any_success = True
                listing_html = response.text if isinstance(response.text, str) else ""
                soup = BeautifulSoup(listing_html, "html.parser")

                for tr in soup.find_all("tr", onclick=True):
                    onclick_attr = tr.get("onclick", "")
                    if "createAlert" not in onclick_attr:
                        continue
                    match = re.search(
                        r"createAlert\('([^']*)','([^']*)','([^']*)','([^']*)'",
                        onclick_attr,
                    )
                    if not match:
                        continue
                    _, ac, jc, ec = match.groups()
                    job_url = (
                        f"https://www.topjobs.lk/employer/JobAdvertismentServlet?"
                        f"ac={ac}&jc={jc}&ec={ec}&pg=applicant/vacancybyfunctionalarea.jsp"
                    )

                    title_tag = tr.find("h2")
                    company_tag = tr.find("h1")

                    title = clean_text(title_tag.get_text()) if title_tag else ""
                    company = clean_text(company_tag.get_text()) if company_tag else "TopJobs Listing"
                    if not title:
                        diag.record_skip("incomplete")
                        continue

                    diag.raw_count += 1
                    telemetry["raw_by_fa"][fa_code] = telemetry["raw_by_fa"].get(fa_code, 0) + 1

                    # Phase 2: Cross-category deduplication & source_fa merge before detail fetching
                    vacancy_key = self._extract_vacancy_key(ac, jc, ec, job_url)
                    existing = candidates_by_key.get(vacancy_key)
                    if existing is not None:
                        existing.add_fa(fa_code)
                        diag.record_skip("duplicate")
                        continue

                    candidates_by_key[vacancy_key] = TopJobsCandidate(
                        vacancy_key=vacancy_key,
                        title=title,
                        company=company,
                        url=job_url,
                        source_fas=[fa_code],
                        listing_html=listing_html,
                        order_index=order_counter,
                    )
                    order_counter += 1

            except http_client.RequestException as exc:
                last_elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.error(f"TopJobs scrape failed for FA={fa_code} ({category_url}): {exc}")
                last_error = str(exc)
                last_exc = exc
                last_resp = getattr(exc, "response", None) or response
                last_url = category_url
            except Exception as exc:
                last_elapsed_ms = int((time.monotonic() - req_start) * 1000)
                self.logger.error(f"TopJobs parsing error for FA={fa_code} ({category_url}): {exc}")
                last_error = str(exc)
                last_exc = exc
                last_resp = getattr(exc, "response", None) or response
                last_url = category_url

        if not any_success and (last_exc is not None or last_error):
            self.record_error_diagnostic(
                STATUS_NETWORK_ERROR,
                response=last_resp,
                exc=last_exc,
                url=last_url,
                ip_family="ipv4",
                elapsed_ms=last_elapsed_ms,
                phase="listing",
                egress_mode=last_egress_mode,
                egress_trail=last_egress_trail,
            )

        telemetry["deduplicated_count"] = len(candidates_by_key)

        # Phase 3: Pre-fetch eligibility gating (0 detail slots consumed by rejected titles)
        pending_candidates: List[TopJobsCandidate] = []
        for candidate in candidates_by_key.values():
            if is_relevant_job(candidate.title):
                alert_type, match_basis = classify_job_with_basis(candidate.title)
                job = Job(
                    title=candidate.title,
                    company=candidate.company,
                    url=candidate.url,
                    source="TopJobs",
                    alert_type=alert_type or ALERT_TYPE_INTERNSHIP,
                    match_basis=match_basis,
                    source_fa=candidate.source_fa,
                )
                found_jobs.append(job)
                diag.record_match(job.alert_type)
                continue

            if not self.needs_detail_evaluation(candidate.title):
                telemetry["rejected_pre_fetch"] += 1
                diag.record_skip(self.classify_skip_reason(candidate.title))
                continue

            pending_candidates.append(candidate)

        # Phase 4: Priority-ordered bounded detail fetching & content classification
        pending_candidates.sort(key=self._candidate_sort_key)
        for candidate in pending_candidates:
            if diag.detail_fetches_used >= self.max_detail_fetches:
                diag.detail_fetches_skipped_cap += 1
                telemetry["detail_fetches_capped"] += 1
                diag.record_skip("capped")
                continue

            raw_html = self._fetch_detail_html(
                candidate.url,
                listing_html=candidate.listing_html,
            )
            telemetry["detail_fetches_executed"] += 1
            content = self._classify_detail_page(raw_html, page_url=candidate.url)
            telemetry["detail_modes"][content.mode] += 1

            if content.mode == DETAIL_MODE_TEXT_RICH:
                job = self.build_classified_job(
                    title=candidate.title,
                    company=candidate.company,
                    url=candidate.url,
                    source="TopJobs",
                    details=content.text,
                )
                if job:
                    job.source_fa = candidate.source_fa
                    job.detail_mode = DETAIL_MODE_TEXT_RICH
                    found_jobs.append(job)
                    diag.record_match(job.alert_type)
                else:
                    diag.record_skip(self.classify_skip_reason(candidate.title, details=content.text))
                continue

            if content.mode == DETAIL_MODE_IMAGE_ONLY:
                fallback_alert_type, fallback_basis = self._evaluate_image_only_fallback(candidate)
                if fallback_alert_type is None:
                    diag.record_skip(self.classify_skip_reason(candidate.title))
                    continue

                # Optional OCR hook runs ONLY for title-approved image_only listings
                if self.image_text_extractor is not None and content.advert_image_url:
                    ocr_text = self._run_image_text_extractor(content.advert_image_url)
                    has_ocr_signal = bool(
                        ocr_text
                        and (
                            len(ocr_text) >= self.MIN_DETAIL_TEXT_CHARS
                            or assess_experience_eligibility(ocr_text) is not None
                            or matches_role_in_details(ocr_text)
                        )
                    )
                    if has_ocr_signal:
                        job = self.build_classified_job(
                            title=candidate.title,
                            company=candidate.company,
                            url=candidate.url,
                            source="TopJobs",
                            details=ocr_text,
                        )
                        if job:
                            job.source_fa = candidate.source_fa
                            job.detail_mode = DETAIL_MODE_IMAGE_ONLY
                            job.advert_image_url = content.advert_image_url
                            found_jobs.append(job)
                            diag.record_match(job.alert_type)
                        else:
                            diag.record_skip(self.classify_skip_reason(candidate.title, details=ocr_text))
                        continue

                job = Job(
                    title=candidate.title,
                    company=candidate.company,
                    url=candidate.url,
                    source="TopJobs",
                    alert_type=fallback_alert_type,
                    match_basis=fallback_basis,
                    source_fa=candidate.source_fa,
                    detail_mode=DETAIL_MODE_IMAGE_ONLY,
                    advert_image_url=content.advert_image_url,
                )
                found_jobs.append(job)
                diag.record_match(job.alert_type)
                continue

            # empty_or_failed
            diag.record_skip("detail_empty_or_failed")

        # Phase 5: Structured telemetry logging & diagnostic finalization
        self.last_telemetry = telemetry
        fa_summary = ", ".join(f"{k}={v}" for k, v in telemetry["raw_by_fa"].items())
        mode_summary = ", ".join(f"{k}={v}" for k, v in telemetry["detail_modes"].items())
        self.logger.info(
            "TopJobs telemetry: raw_by_fa=[%s] dedup=%d rejected_pre_fetch=%d "
            "details=%d capped=%d detail_modes=[%s]",
            fa_summary,
            telemetry["deduplicated_count"],
            telemetry["rejected_pre_fetch"],
            telemetry["detail_fetches_executed"],
            telemetry["detail_fetches_capped"],
            mode_summary,
        )

        self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
