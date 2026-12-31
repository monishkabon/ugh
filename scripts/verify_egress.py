#!/usr/bin/env python3
"""Unified pre-flight egress verification CLI for TopJobs, XpressJobs, and HNB.

Validates candidate direct (VPS), Cloudflare Worker relay, and regional VPS proxy
egress paths against www.topjobs.lk and xpress.jobs before enabling them in CI.
"""
import argparse
from dataclasses import dataclass, field
import os
import sys
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
import urllib.parse

# Allow running directly via `python scripts/verify_egress.py` from repo root or elsewhere.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from config.settings import DEFAULT_HEADERS
from scrapers import http_client
from scrapers.base import IPV4_CURL_OPTIONS, classify_blocker, mask_ip_address
from utils.logging_config import redact_text

IPINFO_URL = "https://ipinfo.io/json"

PROBE_TARGETS: Tuple[Tuple[str, str, str, bool], ...] = (
    (
        "topjobs_sdq",
        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
        "topjobs_html",
        True,
    ),
    (
        "topjobs_hns",
        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=HNS",
        "topjobs_html",
        True,
    ),
    (
        "xpress_org",
        "https://xpress.jobs/api/jobs/organizationJobs?page=1&pageSize=10&sortBy=SortedCreateDate+DESC&organizationId=1379",
        "xpress_org_json",
        False,
    ),
    (
        "xpress_search",
        "https://xpress.jobs/api/jobs/searchJobs?page=1&pageSize=10&keyword=entry+level&sortBy=SortedCreateDate+DESC",
        "xpress_search_json",
        False,
    ),
)

VALID_CLI_MODES = ("direct", "worker", "vps-proxy", "all")


@dataclass
class TargetProbeCheck:
    """Result of probing a single target URL through one egress mode."""

    mode: str
    target_label: str
    url: str
    http_status: Optional[int]
    elapsed_ms: int
    server_header: str
    marker_ok: bool
    passed: bool
    blocker_class: str = ""
    detail: str = ""


@dataclass
class ModeVerificationResult:
    """Aggregated verification result for one egress mode."""

    mode: str
    egress_info: str = "unavailable"
    checks: List[TargetProbeCheck] = field(default_factory=list)
    skipped_reason: str = ""

    @property
    def all_passed(self) -> bool:
        return bool(self.checks) and not self.skipped_reason and all(c.passed for c in self.checks)


@dataclass
class VerificationReport:
    """Complete pre-flight verification report across one or more candidate modes."""

    modes: List[ModeVerificationResult] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 0 if any(m.all_passed for m in self.modes) else 1


def _extract_server(headers: Any) -> str:
    if headers is None:
        return "unknown"
    items = []
    if isinstance(headers, dict):
        items = list(headers.items())
    elif hasattr(headers, "items"):
        try:
            items = list(headers.items())
        except Exception:
            items = []
    for k, v in items:
        if str(k).strip().lower() == "server" and v is not None and str(v).strip():
            return redact_text(" ".join(str(v).split()))
    return "unknown"


def _validate_target_marker(kind: str, response: Any) -> Tuple[bool, str]:
    if kind == "topjobs_html":
        text = getattr(response, "text", "")
        if not isinstance(text, str) or not text.strip():
            return False, "empty HTML body"
        lower = text.lower()
        if "createalert" in lower or ("<table" in lower and ("vacancy" in lower or "topjobs" in lower)):
            return True, "html markers ok"
        return False, "missing TopJobs listing HTML markers"

    if kind == "xpress_org_json":
        try:
            data = response.json()
        except Exception as exc:
            return False, f"invalid JSON: {redact_text(str(exc))}"
        if isinstance(data, dict) and isinstance(data.get("jobs"), list):
            return True, f"json dict ok ({len(data['jobs'])} jobs)"
        return False, "expected JSON dict with 'jobs' list"

    if kind == "xpress_search_json":
        try:
            data = response.json()
        except Exception as exc:
            return False, f"invalid JSON: {redact_text(str(exc))}"
        if isinstance(data, list):
            return True, f"json list ok ({len(data)} jobs)"
        return False, "expected JSON list"

    return False, "unknown validator"


def _fetch_egress_info(
    mode: str,
    proxy_url: Optional[str],
    getter: Callable[..., Any],
    mask_ip: bool,
) -> str:
    if mode == "worker":
        return "Cloudflare edge (AS13335; ipinfo not allowlisted on relay)"
    kwargs: Dict[str, Any] = {"timeout": (5, 8)}
    if mode == "vps-proxy" and proxy_url:
        kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}
    try:
        resp = getter(IPINFO_URL, headers={"Accept": "application/json"}, **kwargs)
        if getattr(resp, "status_code", 0) != 200:
            return f"ipinfo HTTP {getattr(resp, 'status_code', 'n/a')}"
        data = resp.json()
        if not isinstance(data, dict):
            return "unavailable"
        raw_ip = str(data.get("ip", "") or "").strip()
        ip_display = mask_ip_address(raw_ip) if mask_ip else (raw_ip or "unknown")
        country = str(data.get("country", "") or "").strip()
        region = str(data.get("region", "") or "").strip()
        org = str(data.get("org", "") or "").strip()
        loc = "/".join(p for p in (country, region) if p)
        parts = [p for p in (ip_display, loc, org) if p]
        return redact_text(" · ".join(parts)) if parts else "unavailable"
    except Exception as exc:
        return f"unavailable ({redact_text(type(exc).__name__)})"


def _probe_target(
    mode: str,
    backend_tag: str,
    label: str,
    url: str,
    validator_kind: str,
    use_ipv4: bool,
    worker_cfg: Optional[http_client.WorkerRelayConfig],
    proxy_cfg: Optional[http_client.VpsProxyConfig],
    getter: Callable[..., Any],
    connect_timeout: int,
    read_timeout: int,
) -> TargetProbeCheck:
    headers = dict(DEFAULT_HEADERS)
    if validator_kind.startswith("xpress_"):
        headers["Accept"] = "application/json, text/plain, */*"

    req_url = url
    kwargs: Dict[str, Any] = {"timeout": (connect_timeout, read_timeout)}
    if use_ipv4:
        kwargs["curl_options"] = IPV4_CURL_OPTIONS

    if mode == "worker" and worker_cfg is not None:
        req_url = f"{worker_cfg.url}?url={urllib.parse.quote(url, safe='')}"
        headers = http_client.sanitize_headers(headers)
        headers["X-Relay-Key"] = worker_cfg.secret
    elif mode == "vps-proxy" and proxy_cfg is not None:
        kwargs["proxies"] = {"http": proxy_cfg.url, "https": proxy_cfg.url}

    t0 = time.monotonic()
    try:
        resp = getter(req_url, headers=headers, **kwargs)
        elapsed_ms = max(0, int((time.monotonic() - t0) * 1000))
        raw_status = getattr(resp, "status_code", None)
        status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
        resp_headers = getattr(resp, "headers", None)
        server = _extract_server(resp_headers)

        if status == 200:
            marker_ok, detail = _validate_target_marker(validator_kind, resp)
            return TargetProbeCheck(
                mode=mode,
                target_label=label,
                url=url,
                http_status=200,
                elapsed_ms=elapsed_ms,
                server_header=server,
                marker_ok=marker_ok,
                passed=marker_ok,
                blocker_class="" if marker_ok else "layout_mismatch",
                detail=redact_text(detail),
            )

        blocker = classify_blocker(
            http_status=status,
            headers=resp_headers,
            egress_backend=backend_tag,
        )
        return TargetProbeCheck(
            mode=mode,
            target_label=label,
            url=url,
            http_status=status,
            elapsed_ms=elapsed_ms,
            server_header=server,
            marker_ok=False,
            passed=False,
            blocker_class=blocker,
            detail=redact_text(f"HTTP {status} ({blocker})"),
        )
    except Exception as exc:
        elapsed_ms = max(0, int((time.monotonic() - t0) * 1000))
        resp = getattr(exc, "response", None)
        raw_status = getattr(resp, "status_code", None)
        status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
        resp_headers = getattr(resp, "headers", None) if resp is not None else None
        blocker = classify_blocker(
            http_status=status,
            headers=resp_headers,
            exc=exc,
            raw_error=redact_text(str(exc)),
            egress_backend=backend_tag,
        )
        return TargetProbeCheck(
            mode=mode,
            target_label=label,
            url=url,
            http_status=status,
            elapsed_ms=elapsed_ms,
            server_header=_extract_server(resp_headers),
            marker_ok=False,
            passed=False,
            blocker_class=blocker,
            detail=redact_text(f"{type(exc).__name__}: {str(exc)[:120]}"),
        )


def run_verification(
    mode: str = "all",
    env: Optional[Mapping[str, str]] = None,
    getter: Optional[Callable[..., Any]] = None,
    mask_ip: bool = False,
    connect_timeout: int = 10,
    read_timeout: int = 20,
) -> VerificationReport:
    """Execute pre-flight egress verification across selected modes."""
    source_env = os.environ if env is None else env
    fetch_fn = http_client.get if getter is None else getter

    # Resolve Worker/Proxy independently of SCRAPER_RUNNER_MODE so operators can test any mode explicitly.
    eval_env = dict(source_env)
    eval_env["SCRAPER_RUNNER_MODE"] = "github_hosted"
    cfg = http_client.resolve_egress_config(env=eval_env)

    if mode == "all":
        selected_modes = ["direct"]
        if cfg.worker is not None:
            selected_modes.append("worker")
        if cfg.proxy is not None:
            selected_modes.append("vps-proxy")
    else:
        selected_modes = [mode]

    report = VerificationReport()
    for active_mode in selected_modes:
        if active_mode == "worker" and cfg.worker is None:
            report.modes.append(
                ModeVerificationResult(
                    mode="worker",
                    skipped_reason="EGRESS_RELAY_URL and EGRESS_RELAY_SECRET must both be valid HTTPS values.",
                )
            )
            continue
        if active_mode == "vps-proxy" and cfg.proxy is None:
            report.modes.append(
                ModeVerificationResult(
                    mode="vps-proxy",
                    skipped_reason="PORTAL_EGRESS_PROXY_URL must be a valid http://, https://, or socks5h:// URL.",
                )
            )
            continue

        backend_tag = {
            "direct": http_client.EGRESS_DIRECT,
            "worker": http_client.EGRESS_CF_WORKER,
            "vps-proxy": http_client.EGRESS_VPS_PROXY,
        }[active_mode]

        egress_info = _fetch_egress_info(
            active_mode,
            cfg.proxy.url if cfg.proxy is not None else None,
            fetch_fn,
            mask_ip=mask_ip,
        )
        checks: List[TargetProbeCheck] = []
        for label, url, validator_kind, use_ipv4 in PROBE_TARGETS:
            checks.append(
                _probe_target(
                    mode=active_mode,
                    backend_tag=backend_tag,
                    label=label,
                    url=url,
                    validator_kind=validator_kind,
                    use_ipv4=use_ipv4,
                    worker_cfg=cfg.worker,
                    proxy_cfg=cfg.proxy,
                    getter=fetch_fn,
                    connect_timeout=connect_timeout,
                    read_timeout=read_timeout,
                )
            )
        report.modes.append(
            ModeVerificationResult(mode=active_mode, egress_info=egress_info, checks=checks)
        )

    return report


def format_verification_report(report: VerificationReport) -> str:
    """Format VerificationReport into a redacted human-readable PASS/FAIL table."""
    lines: List[str] = []
    for mode_res in report.modes:
        verdict = "PASS" if mode_res.all_passed else "FAIL"
        lines.append(f"=== Mode: {mode_res.mode} | Verdict: {verdict} | Egress: {mode_res.egress_info} ===")
        if mode_res.skipped_reason:
            lines.append(f"  SKIPPED: {redact_text(mode_res.skipped_reason)}")
            continue
        lines.append("  Target         HTTP  Latency  Server               Markers  Result  Detail")
        lines.append("  -------------- ----  -------  -------------------  -------  ------  ------")
        for c in mode_res.checks:
            http_s = str(c.http_status) if c.http_status is not None else "000"
            lat_s = f"{c.elapsed_ms}ms"
            srv = (c.server_header or "unknown")[:19]
            mk = "ok" if c.marker_ok else "fail"
            res = "PASS" if c.passed else "FAIL"
            lines.append(
                f"  {c.target_label:<14} {http_s:<4}  {lat_s:<7}  {srv:<19}  {mk:<7}  {res:<6}  {c.detail}"
            )
    overall = "PASS" if report.exit_code == 0 else "FAIL"
    lines.append(f"Overall Pre-Flight Verdict: {overall} (exit={report.exit_code})")
    return redact_text("\n".join(lines))


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify TopJobs and XpressJobs reachability across direct, Cloudflare Worker, and VPS proxy egress."
    )
    parser.add_argument(
        "--mode",
        choices=VALID_CLI_MODES,
        default="all",
        help="Egress mode to test: direct, worker, vps-proxy, or all (default: all configured).",
    )
    parser.add_argument(
        "--mask-ip",
        action="store_true",
        help="Mask host portion of detected egress IP in console output.",
    )
    parser.add_argument(
        "--connect-timeout",
        type=int,
        default=10,
        help="Connect timeout in seconds (default: 10).",
    )
    parser.add_argument(
        "--read-timeout",
        type=int,
        default=20,
        help="Read timeout in seconds (default: 20).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    report = run_verification(
        mode=args.mode,
        mask_ip=args.mask_ip,
        connect_timeout=max(1, args.connect_timeout),
        read_timeout=max(1, args.read_timeout),
    )
    print(format_verification_report(report))
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
