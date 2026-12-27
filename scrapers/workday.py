import random
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from scrapers import http_client
from scrapers.base import (
    BLOCKER_CLOUDFLARE_CHALLENGE,
    STATUS_BLOCKED,
    STATUS_NETWORK_ERROR,
    STATUS_RATE_LIMITED,
    BaseScraper,
    ErrorDiagnostic,
    build_error_diagnostic,
    extract_dict_details,
    extract_html_detail_text,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS


class WorkdayScraper(BaseScraper):
    """Scrapes Workday-based career portals (LSEG and Sysco LABS) with per-tenant sessions and 429 resilience."""

    # Consolidated queries keep request counts low and avoid redundant global unfiltered sweeps on LSEG.
    CONSOLIDATED_QUERIES = ["intern", "trainee", "graduate"]

    TENANTS = [
        {
            "company": "LSEG",
            "source": "LSEG (Workday)",
            "api_url": "https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/jobs",
            "base_url": "https://lseg.wd3.myworkdayjobs.com/Careers",
            "applied_facets": {},
            "queries": list(CONSOLIDATED_QUERIES),
            "max_pages": 2,
        },
        {
            "company": "Sysco LABS",
            "source": "Sysco LABS (Workday)",
            "api_url": "https://wd5.myworkdaysite.com/wday/cxs/sysco/syscocareers/jobs",
            "base_url": "https://wd5.myworkdaysite.com/en-US/recruiting/sysco/syscocareers",
            "applied_facets": {
                "locations": ["b014cc62fe6601b8d666502cd5287f36"]  # Sri Lanka
            },
            "queries": [""],
            "max_pages": 3,
        },
    ]

    def __init__(
        self,
        max_retries: int = 3,
        request_delay: float = 2.5,
        detail_delay: float = 1.5,
        backoff_delays: Sequence[float] = (5.0, 15.0, 30.0),
    ):
        super().__init__("Workday (LSEG & Sysco LABS)")
        self.max_retries = max_retries
        self.request_delay = request_delay
        self.detail_delay = detail_delay
        self.backoff_delays = tuple(backoff_delays)

    @staticmethod
    def _extract_workday_detail(data: Any) -> str:
        if not isinstance(data, dict) or "jobPostingInfo" not in data:
            return ""
        info = data.get("jobPostingInfo") or {}
        if not isinstance(info, dict):
            return ""
        return extract_html_detail_text(info.get("jobDescription", ""))

    def _warm_tenant_session(
        self, company_name: str, base_url: str
    ) -> Tuple[Optional[http_client.Session], Optional[int], bool]:
        """Initialize a reusable impersonated Session and warm cookies with native HTML navigation headers."""
        session = http_client.create_session(headers={})
        try:
            warm_resp = session.get(base_url, timeout=15)
            warm_status = getattr(warm_resp, "status_code", 200)
            if isinstance(warm_status, int) and warm_status in (403, 429):
                challenge_note = (
                    " (Cloudflare challenge)"
                    if self.is_cloudflare_challenge(warm_resp)
                    else ""
                )
                self.logger.warning(
                    f"Workday warm-up for {company_name} hit HTTP {warm_status}"
                    f"{challenge_note}; continuing to POST API."
                )
                return session, warm_status, False
        except http_client.RequestException as exc:
            self.logger.warning(f"Workday session warm-up failed for {company_name}: {exc}")
        return session, None, False

    def _post_with_retry(
        self,
        session: http_client.Session,
        api_url: str,
        headers: dict,
        payload: dict,
    ) -> http_client.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = session.post(api_url, headers=headers, json=payload, timeout=25)
                if response.status_code == 429:
                    self.last_diagnostic.http_status = 429
                    if self.is_cloudflare_challenge(response) or attempt >= self.max_retries:
                        response.raise_for_status()
                    resp_headers = getattr(response, "headers", None)
                    retry_after = (
                        resp_headers.get("Retry-After")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else None
                    )
                    wait_s = self.compute_backoff_delay(
                        attempt + 1,
                        base_delays=self.backoff_delays,
                        jitter_range=(0.3, 1.5),
                        retry_after=retry_after,
                    )
                    self.logger.warning(
                        f"Workday HTTP 429 for {api_url} (attempt {attempt + 1}/{self.max_retries + 1}), "
                        f"backing off {wait_s:.1f}s."
                    )
                    time.sleep(wait_s)
                    continue
                return response
            except http_client.RequestException as exc:
                last_exc = exc
                resp = getattr(exc, "response", None)
                if getattr(resp, "status_code", None) == 429 and not self.is_cloudflare_challenge(resp):
                    self.last_diagnostic.http_status = 429
                    if attempt < self.max_retries:
                        resp_headers = getattr(resp, "headers", None)
                        retry_after = (
                            resp_headers.get("Retry-After")
                            if resp_headers is not None and hasattr(resp_headers, "get")
                            else None
                        )
                        wait_s = self.compute_backoff_delay(
                            attempt + 1,
                            base_delays=self.backoff_delays,
                            jitter_range=(0.3, 1.5),
                            retry_after=retry_after,
                        )
                        time.sleep(wait_s)
                        continue
                raise
        if last_exc:
            raise last_exc
        raise http_client.RequestException(f"Workday request failed for {api_url}")

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        pending_candidates: List[Tuple[int, dict, str, str, str, str, str, str, http_client.Session]] = []
        diag = self.reset_diagnostic()
        any_success = False
        saw_rate_limit = False
        saw_blocked = False
        rate_limited_companies: List[str] = []
        blocked_companies: List[str] = []
        best_error_diag: Optional[ErrorDiagnostic] = None

        def _diag_priority(candidate: Optional[ErrorDiagnostic]) -> int:
            if candidate is None:
                return 0
            if candidate.blocker_class == BLOCKER_CLOUDFLARE_CHALLENGE:
                return 4
            if candidate.http_status == 429:
                return 3
            if candidate.http_status == 403:
                return 2
            return 1

        def _consider_diag(candidate: Optional[ErrorDiagnostic]) -> None:
            nonlocal best_error_diag
            if _diag_priority(candidate) > _diag_priority(best_error_diag):
                best_error_diag = candidate

        headers = http_client.sanitize_headers({
            **DEFAULT_HEADERS,
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

        for tenant in self.TENANTS:
            company_name = tenant["company"]
            source_name = tenant["source"]
            api_url = tenant["api_url"]
            base_url = tenant["base_url"]
            applied_facets = tenant["applied_facets"]
            queries = tenant["queries"]
            max_pages = tenant.get("max_pages", 2)
            detail_api_base = api_url[:-5] if api_url.endswith("/jobs") else api_url
            tenant_rate_limited = False

            tenant_headers = {**headers, "Referer": base_url}
            session, _, _ = self._warm_tenant_session(company_name, base_url)
            if session is None:
                continue

            for query in queries:
                if tenant_rate_limited:
                    break
                for page in range(max_pages):
                    if self.request_delay > 0 and (query != queries[0] or page > 0):
                        time.sleep(self.request_delay + random.uniform(0.0, 1.5))
                    req_start = time.monotonic()
                    response = None
                    try:
                        payload: Dict[str, Any] = {
                            "appliedFacets": applied_facets,
                            "limit": 20,
                            "offset": page * 20,
                            "searchText": query,
                        }

                        response = self._post_with_retry(session, api_url, tenant_headers, payload)
                        diag.http_status = response.status_code
                        self.raise_for_status(response, url=api_url)
                        any_success = True
                        data = response.json()

                        job_postings = data.get("jobPostings", [])
                        if not job_postings:
                            break

                        for posting in job_postings:
                            raw_title = clean_text(posting.get("title", ""))
                            external_path = posting.get("externalPath", "")
                            bullet_fields = posting.get("bulletFields", [])
                            location_str = clean_text(bullet_fields[0]) if bullet_fields else ""

                            if not raw_title or not external_path:
                                diag.record_skip("incomplete")
                                continue

                            diag.raw_count += 1
                            job_url = f"{base_url}{external_path}"
                            if job_url in seen_urls:
                                diag.record_skip("duplicate")
                                continue
                            seen_urls.add(job_url)

                            display_title = (
                                f"{raw_title} ({location_str})"
                                if location_str and location_str not in raw_title
                                else raw_title
                            )

                            if is_relevant_job(raw_title):
                                job = self.build_classified_job(
                                    title=display_title,
                                    company=company_name,
                                    url=job_url,
                                    source=source_name,
                                    match_title=raw_title,
                                ) or Job(
                                    title=display_title,
                                    company=company_name,
                                    url=job_url,
                                    source=source_name,
                                )
                                found_jobs.append(job)
                                diag.record_match(job.alert_type)
                                continue

                            if not self.needs_detail_evaluation(raw_title):
                                diag.record_skip(self.classify_skip_reason(raw_title))
                                continue

                            pending_candidates.append(
                                (
                                    self.candidate_priority(raw_title),
                                    posting,
                                    raw_title,
                                    display_title,
                                    company_name,
                                    job_url,
                                    source_name,
                                    f"{detail_api_base}{external_path}",
                                    session,
                                )
                            )

                        total_available = data.get("total", 0)
                        if len(job_postings) < 20 or (total_available and (page + 1) * 20 >= total_available):
                            break

                    except http_client.RequestException as e:
                        elapsed_ms = int((time.monotonic() - req_start) * 1000)
                        resp = getattr(e, "response", None) or response
                        status_code = getattr(resp, "status_code", None)
                        if status_code == 429:
                            saw_rate_limit = True
                            tenant_rate_limited = True
                            diag.http_status = 429
                            label = (
                                f"{company_name} (Cloudflare challenge)"
                                if self.is_cloudflare_challenge(resp)
                                else company_name
                            )
                            if label not in rate_limited_companies:
                                rate_limited_companies.append(label)
                            _consider_diag(
                                build_error_diagnostic(
                                    portal_name=self.name,
                                    error_category=STATUS_RATE_LIMITED,
                                    response=resp,
                                    exc=e,
                                    url=api_url,
                                    http_status=429,
                                    ip_family="default",
                                    elapsed_ms=elapsed_ms,
                                    partial_context=label,
                                    tenant=company_name,
                                    phase="search",
                                )
                            )
                            self.logger.warning(
                                f"Workday rate limit reached (HTTP 429) for {company_name} (query '{query}')."
                            )
                            break
                        if status_code == 403:
                            saw_blocked = True
                            tenant_rate_limited = True
                            if diag.http_status != 429:
                                diag.http_status = 403
                            label = (
                                f"{company_name} (Cloudflare challenge)"
                                if self.is_cloudflare_challenge(resp)
                                else f"{company_name} (HTTP 403)"
                            )
                            if label not in blocked_companies:
                                blocked_companies.append(label)
                            _consider_diag(
                                build_error_diagnostic(
                                    portal_name=self.name,
                                    error_category=STATUS_BLOCKED,
                                    response=resp,
                                    exc=e,
                                    url=api_url,
                                    http_status=403,
                                    ip_family="default",
                                    elapsed_ms=elapsed_ms,
                                    partial_context=label,
                                    tenant=company_name,
                                    phase="search",
                                )
                            )
                            self.logger.warning(
                                f"Workday access blocked (HTTP 403) for {company_name} (query '{query}')."
                            )
                            break
                        self.logger.error(
                            f"Workday scrape failed for {company_name} (query '{query}'): {e}"
                        )
                        err_diag = build_error_diagnostic(
                            portal_name=self.name,
                            error_category=STATUS_NETWORK_ERROR,
                            response=resp,
                            exc=e,
                            url=api_url,
                            http_status=status_code if isinstance(status_code, int) else None,
                            ip_family="default",
                            elapsed_ms=elapsed_ms,
                            tenant=company_name,
                            phase="search",
                        )
                        _consider_diag(err_diag)
                        if not any_success:
                            self.set_diagnostic_status(
                                STATUS_NETWORK_ERROR,
                                err_diag.summary,
                                http_status=err_diag.http_status,
                                error_diagnostic=err_diag,
                            )
                        break
                    except Exception as e:
                        elapsed_ms = int((time.monotonic() - req_start) * 1000)
                        self.logger.error(
                            f"Workday parsing error for {company_name} (query '{query}'): {e}"
                        )
                        err_diag = build_error_diagnostic(
                            portal_name=self.name,
                            error_category=STATUS_NETWORK_ERROR,
                            response=response,
                            exc=e,
                            url=api_url,
                            ip_family="default",
                            elapsed_ms=elapsed_ms,
                            tenant=company_name,
                            phase="parse",
                        )
                        _consider_diag(err_diag)
                        if not any_success:
                            self.set_diagnostic_status(
                                STATUS_NETWORK_ERROR,
                                err_diag.summary,
                                error_diagnostic=err_diag,
                            )
                        break

        pending_candidates.sort(key=lambda item: item[0])
        rate_limited_detail_tenants: Set[str] = set()
        detail_http_calls = 0

        for (
            _,
            posting,
            raw_title,
            display_title,
            company_name,
            job_url,
            source_name,
            detail_url,
            tenant_session,
        ) in pending_candidates:
            details = extract_dict_details(posting, ("description", "jobDescription"))
            if not details and company_name not in rate_limited_detail_tenants:
                if diag.detail_fetches_used < self.max_detail_fetches:
                    if self.detail_delay > 0 and (detail_http_calls > 0 or any_success):
                        time.sleep(self.detail_delay + random.uniform(0.0, 1.0))
                    detail_http_calls += 1
                    details = self.fetch_detail_text(
                        detail_url,
                        headers={**headers, "Referer": job_url},
                        session=tenant_session,
                        json_extractor=self._extract_workday_detail,
                        max_429_retries=2,
                        backoff_delays=(5.0, 15.0),
                    )
                    if self._last_detail_http_status == 429:
                        saw_rate_limit = True
                        rate_limited_detail_tenants.add(company_name)
                        detail_label = f"{company_name} (detail 429)"
                        if company_name not in rate_limited_companies and detail_label not in rate_limited_companies:
                            rate_limited_companies.append(detail_label)
                        detail_diag = self._last_detail_diagnostic or build_error_diagnostic(
                            portal_name=self.name,
                            error_category=STATUS_RATE_LIMITED,
                            url=detail_url,
                            http_status=429,
                            ip_family="default",
                            tenant=company_name,
                            phase="detail",
                            partial_context=detail_label,
                        )
                        detail_diag.tenant = company_name
                        detail_diag.phase = "detail"
                        detail_diag.partial_context = detail_label
                        _consider_diag(detail_diag)
                else:
                    diag.detail_fetches_skipped_cap += 1

            job = self.build_classified_job(
                title=display_title,
                company=company_name,
                url=job_url,
                source=source_name,
                details=details,
                match_title=raw_title,
            )
            if job:
                found_jobs.append(job)
                diag.record_match(job.alert_type)
            else:
                diag.record_skip(self.classify_skip_reason(raw_title, details=details))

        if saw_rate_limit:
            all_affected = list(rate_limited_companies) + list(blocked_companies)
            affected_str = ", ".join(all_affected) or "all"
            if not any_success:
                msg = f"Rate limited (HTTP 429) across queried Workday tenants: {affected_str}."
            else:
                msg = f"Partial results collected; HTTP 429 on {affected_str}."
            final_err_diag = best_error_diag or build_error_diagnostic(
                portal_name=self.name,
                error_category=STATUS_RATE_LIMITED,
                http_status=429,
                ip_family="default",
                partial_context=affected_str,
                note=msg,
            )
            final_err_diag.error_category = STATUS_RATE_LIMITED
            final_err_diag.partial_context = affected_str
            self.set_diagnostic_status(
                STATUS_RATE_LIMITED,
                msg,
                http_status=429,
                error_diagnostic=final_err_diag,
            )
        elif saw_blocked:
            blocked_str = ", ".join(blocked_companies) or "all"
            if not any_success:
                msg = f"Blocked (HTTP 403) across queried Workday tenants: {blocked_str}."
            else:
                msg = f"Partial results collected; HTTP 403 on {blocked_str}."
            final_err_diag = best_error_diag or build_error_diagnostic(
                portal_name=self.name,
                error_category=STATUS_BLOCKED,
                http_status=403,
                ip_family="default",
                partial_context=blocked_str,
                note=msg,
            )
            final_err_diag.error_category = STATUS_BLOCKED
            final_err_diag.partial_context = blocked_str
            self.set_diagnostic_status(
                STATUS_BLOCKED,
                msg,
                http_status=403,
                error_diagnostic=final_err_diag,
            )
        else:
            self.finalize_diagnostic(empty_confirmed=any_success and diag.raw_count == 0)
        return found_jobs
