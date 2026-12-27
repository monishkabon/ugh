"""Per-run diagnostic data model, report-mode policy, Discord webhook, and GitHub summary helpers."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence
import urllib.parse

import requests

from config.settings import DISCORD_WEBHOOK_URL
from scrapers.base import (
    ERROR_BODY_PREVIEW_COMPACT_LIMIT,
    ERROR_BODY_PREVIEW_FULL_LIMIT,
    ErrorDiagnostic,
    PortalDiagnostic,
    mask_ip_address,
    strip_libcurl_boilerplate,
)
from utils.logging_config import redact_text

logger = logging.getLogger(__name__)

SEVERITY_HEALTHY = "healthy"
SEVERITY_DEGRADED = "degraded"
SEVERITY_ERROR = "error"

DISCORD_COLOR_HEALTHY = 0x2ECC71   # Green
DISCORD_COLOR_DEGRADED = 0xF39C12  # Orange
DISCORD_COLOR_ERROR = 0xE74C3C     # Red

REPORT_MODE_ALWAYS = "always"
REPORT_MODE_ERRORS = "errors"
REPORT_MODE_NEVER = "never"
VALID_REPORT_MODES = (REPORT_MODE_ALWAYS, REPORT_MODE_ERRORS, REPORT_MODE_NEVER)

MAX_ATTACHMENT_BYTES = 512 * 1024  # 512 KB (safely under Discord's 10 MB upload limit)
_TRUNCATION_HEADER = (
    "[... run log truncated to fit attachment size cap; showing latest entries ...]\n"
)

DISCORD_MAX_CONTENT_LEN = 2000
DISCORD_MAX_TITLE_LEN = 256
DISCORD_MAX_DESC_LEN = 4096
DISCORD_MAX_FIELD_NAME_LEN = 256
DISCORD_MAX_FIELD_VALUE_LEN = 1024
DISCORD_MAX_FOOTER_LEN = 2048
DISCORD_MAX_EMBED_TOTAL = 6000
DISCORD_MAX_FIELDS = 25


@dataclass
class RunnerEgressSummary:
    """Run-level non-sensitive CI runner egress context with masked IP."""

    ip_masked: str = "unknown"
    country: str = "unknown"
    region: str = "unknown"
    city: str = "unknown"
    org: str = "unknown"
    available: bool = False

    def format_compact(self) -> str:
        if not self.available:
            return "local / unavailable"
        loc_parts = [p for p in (self.country, self.region) if p and p != "unknown"]
        location = "/".join(loc_parts)
        parts: List[str] = []
        if location:
            parts.append(location)
        if self.org and self.org != "unknown":
            parts.append(self.org)
        if self.ip_masked and self.ip_masked != "unknown":
            parts.append(self.ip_masked)
        return redact_text(" · ".join(parts)) if parts else "local / unavailable"


@dataclass
class TopJobsProbeResult:
    """CI IPv4 vs IPv6 connectivity probe summary for topjobs.lk."""

    v4_exit: str = "unknown"
    v4_http: str = "000"
    v4_ip: str = "unknown"
    v4_connect_s: str = "unknown"
    v6_exit: str = "unknown"
    v6_http: str = "000"
    v6_ip: str = "unknown"
    v6_connect_s: str = "unknown"
    available: bool = False


def _clean_env_field(env: Mapping[str, str], key: str, default: str = "unknown") -> str:
    raw = env.get(key, "")
    if not isinstance(raw, str):
        return default
    cleaned = redact_text(" ".join(raw.split()).strip())
    if not cleaned or cleaned.lower() == "unknown":
        return default
    return cleaned


def load_runner_egress_summary(
    env: Optional[Mapping[str, str]] = None,
) -> RunnerEgressSummary:
    """Load RUNNER_EGRESS_* env vars into a masked RunnerEgressSummary."""
    source = os.environ if env is None else env
    raw_ip = source.get("RUNNER_EGRESS_IP", "")
    ip_masked = mask_ip_address(raw_ip)
    country = _clean_env_field(source, "RUNNER_EGRESS_COUNTRY")
    region = _clean_env_field(source, "RUNNER_EGRESS_REGION")
    city = _clean_env_field(source, "RUNNER_EGRESS_CITY")
    org = _clean_env_field(source, "RUNNER_EGRESS_ORG")
    available = any(v != "unknown" for v in (ip_masked, country, region, city, org))
    return RunnerEgressSummary(
        ip_masked=ip_masked,
        country=country,
        region=region,
        city=city,
        org=org,
        available=available,
    )


def load_topjobs_probe_result(
    env: Optional[Mapping[str, str]] = None,
) -> TopJobsProbeResult:
    """Load TOPJOBS_PROBE_* env vars exported by the CI reachability probe."""
    source = os.environ if env is None else env
    v4_exit = _clean_env_field(source, "TOPJOBS_PROBE_V4_EXIT")
    v4_http = _clean_env_field(source, "TOPJOBS_PROBE_V4_HTTP", default="000")
    v4_ip = _clean_env_field(source, "TOPJOBS_PROBE_V4_IP")
    v4_connect_s = _clean_env_field(source, "TOPJOBS_PROBE_V4_CONNECT_S")
    v6_exit = _clean_env_field(source, "TOPJOBS_PROBE_V6_EXIT")
    v6_http = _clean_env_field(source, "TOPJOBS_PROBE_V6_HTTP", default="000")
    v6_ip = _clean_env_field(source, "TOPJOBS_PROBE_V6_IP")
    v6_connect_s = _clean_env_field(source, "TOPJOBS_PROBE_V6_CONNECT_S")
    available = v4_exit != "unknown" or v6_exit != "unknown"
    return TopJobsProbeResult(
        v4_exit=v4_exit,
        v4_http=v4_http,
        v4_ip=v4_ip,
        v4_connect_s=v4_connect_s,
        v6_exit=v6_exit,
        v6_http=v6_http,
        v6_ip=v6_ip,
        v6_connect_s=v6_connect_s,
        available=available,
    )


def build_ci_run_url(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Construct validated GitHub Actions workflow run URL when CI env vars are set."""
    source = os.environ if env is None else env
    server = (source.get("GITHUB_SERVER_URL", "") or "").strip().rstrip("/")
    repo = (source.get("GITHUB_REPOSITORY", "") or "").strip().strip("/")
    run_id = (source.get("GITHUB_RUN_ID", "") or "").strip()
    if not (server and repo and run_id):
        return None
    try:
        parsed = urllib.parse.urlsplit(server)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
    except Exception:
        return None
    return redact_text(f"{server}/{repo}/actions/runs/{run_id}")


@dataclass
class RunErrorRecord:
    """Concise record of a caught failure captured during a single scraper run."""

    stage: str
    error_type: str
    message: str


@dataclass
class RunDiagnosticReport:
    """Structured per-run diagnostic summary produced at the end of run_scraper()."""

    started_at: datetime
    ended_at: datetime
    duration_seconds: float
    trigger: str = "manual"
    mode: str = "normal"
    total_jobs: int = 0
    new_jobs: int = 0
    history_ok: bool = True
    weekly_ok: bool = True
    trend_ok: bool = True
    errors: List[RunErrorRecord] = field(default_factory=list)
    portal_diagnostics: List[PortalDiagnostic] = field(default_factory=list)
    run_log: str = ""
    egress_summary: Optional[RunnerEgressSummary] = None
    topjobs_probe: Optional[TopJobsProbeResult] = None
    ci_run_url: Optional[str] = None

    @property
    def degraded_portals(self) -> List[PortalDiagnostic]:
        return sorted(
            [d for d in self.portal_diagnostics if getattr(d, "is_degraded", False)],
            key=lambda d: d.portal_name.lower(),
        )

    @property
    def failed_stages(self) -> List[str]:
        failed: List[str] = []
        if not self.history_ok:
            failed.append("job_history")
        if not self.weekly_ok:
            failed.append("weekly_report")
        if not self.trend_ok:
            failed.append("trend_report")
        return failed

    @property
    def has_failure(self) -> bool:
        return bool(self.errors) or not (self.history_ok and self.weekly_ok and self.trend_ok)

    @property
    def severity(self) -> str:
        if self.has_failure:
            return SEVERITY_ERROR
        if self.degraded_portals:
            return SEVERITY_DEGRADED
        return SEVERITY_HEALTHY

    @property
    def is_alertable(self) -> bool:
        return self.severity != SEVERITY_HEALTHY

    @property
    def mode_label(self) -> str:
        return f"{self.trigger} / {self.mode}"


def detect_run_trigger(env_event_name: Optional[str] = None) -> str:
    """Resolve run trigger label from GITHUB_EVENT_NAME or default to 'manual'."""
    raw = (
        env_event_name
        if env_event_name is not None
        else os.getenv("GITHUB_EVENT_NAME", "")
    )
    cleaned = (raw or "").strip()
    return cleaned if cleaned else "manual"


def resolve_report_mode(
    explicit_value: Optional[str],
    env_var: str,
    default: str,
) -> str:
    """Resolve and validate a report mode ('always', 'errors', 'never')."""
    raw = explicit_value if explicit_value is not None else os.getenv(env_var, "")
    candidate = (raw or "").strip().lower()
    if not candidate:
        return default
    if candidate in VALID_REPORT_MODES:
        return candidate
    logger.warning(
        f"Invalid report mode '{redact_text(candidate)}' for {env_var}; falling back to '{default}'."
    )
    return default


def should_send_report(
    mode: str,
    is_dry_run: bool,
    report: RunDiagnosticReport,
    explicit_override: bool = False,
) -> bool:
    """Return True when a report channel should dispatch for this run."""
    normalized = (mode or "").strip().lower()
    if normalized == REPORT_MODE_NEVER:
        return False
    if is_dry_run and not explicit_override:
        return False
    if normalized == REPORT_MODE_ALWAYS:
        return True
    if normalized == REPORT_MODE_ERRORS:
        return report.is_alertable
    return False


def truncate_log_attachment(
    log_text: str,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    extra_secrets: Optional[Sequence[str]] = None,
) -> bytes:
    """Encode redacted run log to UTF-8 bytes capped safely below Discord's 10 MB limit."""
    if not log_text or not log_text.strip() or max_bytes <= 0:
        return b""

    redacted = redact_text(log_text, extra_secrets=extra_secrets)
    encoded = redacted.encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded

    header_bytes = _TRUNCATION_HEADER.encode("utf-8")
    if max_bytes <= len(header_bytes):
        return encoded[-max_bytes:].decode("utf-8", errors="ignore").encode("utf-8")

    budget = max_bytes - len(header_bytes)
    tail_text = encoded[-budget:].decode("utf-8", errors="ignore")
    newline_idx = tail_text.find("\n")
    if 0 <= newline_idx < len(tail_text) - 1:
        tail_text = tail_text[newline_idx + 1 :]
    return header_bytes + tail_text.encode("utf-8")


def _truncate_str(value: str, limit: int, suffix: str = "… (truncated)") -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= len(suffix):
        return value[:limit]
    return value[: limit - len(suffix)] + suffix


def compute_embed_total_chars(embed: Dict[str, Any]) -> int:
    """Compute total character count across all Discord embed text fields."""
    total = len(str(embed.get("title", "") or ""))
    total += len(str(embed.get("description", "") or ""))
    footer = embed.get("footer") or {}
    total += len(str(footer.get("text", "") or ""))
    author = embed.get("author") or {}
    total += len(str(author.get("name", "") or ""))
    for fld in embed.get("fields") or []:
        total += len(str(fld.get("name", "") or ""))
        total += len(str(fld.get("value", "") or ""))
    return total


def enforce_discord_limits(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically enforce Discord content, per-field, and 6000-char embed limits."""
    result: Dict[str, Any] = {}
    if "content" in payload and payload["content"] is not None:
        result["content"] = _truncate_str(str(payload["content"]), DISCORD_MAX_CONTENT_LEN)

    bounded_embeds: List[Dict[str, Any]] = []
    for raw_embed in payload.get("embeds") or []:
        embed: Dict[str, Any] = dict(raw_embed)
        if "title" in embed and embed["title"] is not None:
            embed["title"] = _truncate_str(str(embed["title"]), DISCORD_MAX_TITLE_LEN)
        if "description" in embed and embed["description"] is not None:
            embed["description"] = _truncate_str(str(embed["description"]), DISCORD_MAX_DESC_LEN)
        if isinstance(embed.get("footer"), dict):
            footer = dict(embed["footer"])
            if "text" in footer and footer["text"] is not None:
                footer["text"] = _truncate_str(str(footer["text"]), DISCORD_MAX_FOOTER_LEN)
            embed["footer"] = footer
        if isinstance(embed.get("author"), dict):
            author = dict(embed["author"])
            if "name" in author and author["name"] is not None:
                author["name"] = _truncate_str(str(author["name"]), DISCORD_MAX_TITLE_LEN)
            embed["author"] = author

        raw_fields = list(embed.get("fields") or [])[:DISCORD_MAX_FIELDS]
        bounded_fields: List[Dict[str, Any]] = []
        for fld in raw_fields:
            name = _truncate_str(str(fld.get("name", "") or "Field"), DISCORD_MAX_FIELD_NAME_LEN)
            val = _truncate_str(str(fld.get("value", "") or "—"), DISCORD_MAX_FIELD_VALUE_LEN)
            bounded_fields.append(
                {
                    "name": name or "Field",
                    "value": val or "—",
                    "inline": bool(fld.get("inline", False)),
                }
            )
        if bounded_fields or "fields" in embed:
            embed["fields"] = bounded_fields

        while compute_embed_total_chars(embed) > DISCORD_MAX_EMBED_TOTAL:
            excess = compute_embed_total_chars(embed) - DISCORD_MAX_EMBED_TOTAL
            desc = str(embed.get("description", "") or "")
            fields = embed.get("fields") or []
            footer_text = str((embed.get("footer") or {}).get("text", "") or "")

            if len(desc) > 128:
                target_len = max(128, len(desc) - excess - 20)
                embed["description"] = _truncate_str(desc, target_len)
                continue

            shrinkable = [f for f in fields if len(f["value"]) > 48]
            if shrinkable:
                longest = max(shrinkable, key=lambda f: len(f["value"]))
                target_len = max(48, len(longest["value"]) - excess - 20)
                longest["value"] = _truncate_str(longest["value"], target_len)
                continue

            if len(footer_text) > 48:
                target_len = max(48, len(footer_text) - excess - 20)
                embed["footer"]["text"] = _truncate_str(footer_text, target_len)
                continue

            if fields:
                fields.pop()
                continue

            if desc:
                embed["description"] = _truncate_str(desc, max(0, len(desc) - excess))
            break

        bounded_embeds.append(embed)

    result["embeds"] = bounded_embeds
    return result


def _format_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _build_error_lines(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> List[str]:
    lines: List[str] = []
    recorded_stages = set()
    for err in report.errors:
        recorded_stages.add(err.stage)
        stage = redact_text(err.stage, extra_secrets=extra_secrets)
        err_type = redact_text(err.error_type, extra_secrets=extra_secrets)
        msg = redact_text(err.message, extra_secrets=extra_secrets)
        lines.append(f"• [{stage}] {err_type}: {msg}")
    for failed_stage in report.failed_stages:
        if failed_stage not in recorded_stages:
            lines.append(f"• [{failed_stage}] Stage outcome reported failure")
    return lines


def _format_discord_degraded_line(
    diag: PortalDiagnostic,
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Render one compact, high-signal degraded portal line for Discord embeds."""
    portal = redact_text(diag.portal_name, extra_secrets=extra_secrets)
    ed: Optional[ErrorDiagnostic] = getattr(diag, "error_diagnostic", None)
    if ed is None:
        http_part = f"HTTP {diag.http_status}" if diag.http_status is not None else "HTTP n/a"
        note = redact_text(
            strip_libcurl_boilerplate(diag.message or ""),
            extra_secrets=extra_secrets,
        ).strip()
        note_part = f" — {_truncate_str(note, ERROR_BODY_PREVIEW_COMPACT_LIMIT, '…')}" if note else ""
        return f"• {portal} [{diag.status}, {http_part}]{note_part}"

    status_val = ed.http_status if ed.http_status is not None else diag.http_status
    http_part = f"HTTP {status_val}" if status_val is not None else "HTTP n/a"
    tags: List[str] = [http_part, ed.blocker_class]
    if ed.server_header and ed.server_header != "unknown":
        tags.append(f"server={ed.server_header}")
    if ed.key_headers.get("cf-mitigated"):
        tags.append(f"cf-mitigated={ed.key_headers['cf-mitigated']}")
    if ed.key_headers.get("retry-after"):
        tags.append(f"retry-after={ed.key_headers['retry-after']}")
    if ed.ip_family == "ipv4":
        tags.append("ip=ipv4")
    if ed.elapsed_ms is not None and (
        ed.blocker_class in ("connect_timeout", "read_timeout") or ed.ip_family == "ipv4"
    ):
        tags.append(f"{ed.elapsed_ms}ms")

    head = f"• {portal} [{', '.join(tags)}]"
    if ed.short_endpoint and ed.short_endpoint != "unknown":
        head += f" ({ed.short_endpoint})"
    if ed.partial_context:
        head += f" [{ed.partial_context}]"

    snippet_source = ed.compact_preview(ERROR_BODY_PREVIEW_COMPACT_LIMIT)
    if not snippet_source:
        fallback_cause = ed.summary or ed.raw_error or strip_libcurl_boilerplate(diag.message or "")
        snippet_source = _truncate_str(
            fallback_cause.strip(),
            ERROR_BODY_PREVIEW_COMPACT_LIMIT,
            "…",
        )
    snippet = redact_text(snippet_source, extra_secrets=extra_secrets).strip()
    if snippet:
        return redact_text(f"{head} — {snippet}", extra_secrets=extra_secrets)
    return redact_text(head, extra_secrets=extra_secrets)


def _join_lines_with_overflow(
    lines: Sequence[str],
    max_len: int = DISCORD_MAX_FIELD_VALUE_LEN,
) -> str:
    """Join lines within max_len using a clean '+N more' indicator on overflow."""
    if not lines:
        return "None"
    total = len(lines)
    kept: List[str] = []
    current_len = 0

    for idx, line in enumerate(lines):
        remaining_after = total - idx - 1
        sep_len = 1 if kept else 0
        overflow_reserve = len(f"\n… (+{remaining_after} more)") if remaining_after > 0 else 0
        if current_len + sep_len + len(line) <= max_len - overflow_reserve:
            kept.append(line)
            current_len += sep_len + len(line)
        else:
            omitted = total - len(kept)
            if not kept:
                suffix = f"\n… (+{omitted - 1} more)" if omitted > 1 else ""
                budget = max(1, max_len - len(suffix))
                kept.append(_truncate_str(line, budget, "…"))
                if omitted > 1:
                    kept.append(f"… (+{omitted - 1} more)")
            else:
                kept.append(f"… (+{omitted} more)")
            break

    return "\n".join(kept)


def _build_degraded_lines(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> List[str]:
    return [
        _format_discord_degraded_line(diag, extra_secrets=extra_secrets)
        for diag in report.degraded_portals
    ]


def build_discord_payload(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build a color-coded, redacted, size-bounded Discord webhook embed payload."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        color = DISCORD_COLOR_ERROR
        status_label = "Error"
        title = "🚨 Scraper Run: Error"
    elif sev == SEVERITY_DEGRADED:
        color = DISCORD_COLOR_DEGRADED
        status_label = "Degraded"
        title = f"⚠️ Scraper Run: Degraded ({len(report.degraded_portals)} portal(s))"
    else:
        color = DISCORD_COLOR_HEALTHY
        status_label = "Healthy"
        title = "✅ Scraper Run: Healthy"

    egress = (
        report.egress_summary
        if report.egress_summary is not None
        else load_runner_egress_summary()
    )
    ci_url = (
        report.ci_run_url
        if report.ci_run_url is not None
        else build_ci_run_url()
    )

    mode_label = redact_text(report.mode_label, extra_secrets=extra_secrets)
    description = (
        f"Completed `{mode_label}` run in **{report.duration_seconds:.2f}s** — "
        f"**{report.total_jobs}** matching job(s), **{report.new_jobs}** new."
    )
    safe_ci_url = redact_text(ci_url, extra_secrets=extra_secrets) if ci_url else ""
    if safe_ci_url:
        description += f"\n🔗 [View Workflow Run & Job Summary]({safe_ci_url})"

    stage_health = (
        "All OK"
        if not report.failed_stages
        else f"Failed: {', '.join(report.failed_stages)}"
    )
    error_lines = _build_error_lines(report, extra_secrets=extra_secrets)
    degraded_lines = _build_degraded_lines(report, extra_secrets=extra_secrets)

    fields: List[Dict[str, Any]] = [
        {"name": "Status", "value": status_label, "inline": True},
        {"name": "Duration", "value": f"{report.duration_seconds:.2f}s", "inline": True},
        {"name": "Trigger / Mode", "value": mode_label, "inline": True},
        {
            "name": "Jobs (Total / New)",
            "value": f"Total: {report.total_jobs} | New: {report.new_jobs}",
            "inline": True,
        },
        {"name": "Stage Health", "value": stage_health, "inline": True},
        {
            "name": "Portals Checked",
            "value": f"{len(report.portal_diagnostics)} ({len(report.degraded_portals)} degraded)",
            "inline": True,
        },
    ]

    if egress.available:
        fields.append(
            {
                "name": "Runner Egress",
                "value": redact_text(egress.format_compact(), extra_secrets=extra_secrets),
                "inline": False,
            }
        )

    fields.extend(
        [
            {
                "name": "Errors / Exceptions",
                "value": _join_lines_with_overflow(error_lines) if error_lines else "None",
                "inline": False,
            },
            {
                "name": "Degraded Portals",
                "value": _join_lines_with_overflow(degraded_lines) if degraded_lines else "None",
                "inline": False,
            },
        ]
    )

    embed: Dict[str, Any] = {
        "title": title,
        "description": description,
        "color": color,
        "fields": fields,
        "footer": {"text": f"Ended {_format_utc(report.ended_at)}"},
    }
    if safe_ci_url:
        embed["url"] = safe_ci_url

    raw_payload: Dict[str, Any] = {"embeds": [embed]}
    return enforce_discord_limits(raw_payload)


def send_discord_run_report(
    report: RunDiagnosticReport,
    webhook_url: Optional[str] = None,
    timeout: int = 15,
) -> bool:
    """Post per-run diagnostic embed and optional redacted run-report.log to Discord."""
    raw_url = (
        webhook_url
        if webhook_url is not None
        else (os.getenv("DISCORD_WEBHOOK_URL", "") or DISCORD_WEBHOOK_URL)
    )
    resolved_url = (raw_url or "").strip()
    if not resolved_url:
        logger.info("Discord run report skipped: DISCORD_WEBHOOK_URL is not configured.")
        return False

    try:
        payload = build_discord_payload(report, extra_secrets=[resolved_url])
        attachment_bytes = truncate_log_attachment(
            report.run_log,
            extra_secrets=[resolved_url],
        )

        if attachment_bytes:
            response = requests.post(
                resolved_url,
                data={"payload_json": json.dumps(payload)},
                files={
                    "files[0]": (
                        "run-report.log",
                        attachment_bytes,
                        "text/plain; charset=utf-8",
                    )
                },
                timeout=timeout,
            )
        else:
            response = requests.post(
                resolved_url,
                json=payload,
                timeout=timeout,
            )

        status_code = getattr(response, "status_code", 0)
        if isinstance(status_code, int) and 200 <= status_code < 300:
            logger.info("✅ Discord run diagnostic report sent.")
            return True

        preview = redact_text(
            str(getattr(response, "text", "") or "")[:300],
            extra_secrets=[resolved_url],
        )
        logger.warning(f"Discord run report returned HTTP {status_code}: {preview}")
        return False
    except Exception as exc:
        safe_err = redact_text(str(exc), extra_secrets=[resolved_url])
        logger.warning(f"Discord run report delivery failed: {safe_err}")
        return False


def _escape_md_cell(value: str) -> str:
    cleaned = redact_text(value or "")
    return cleaned.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _escape_details_text(value: str) -> str:
    """Prevent embedded HTML tags or triple-backtick fences from breaking <details> blocks."""
    cleaned = redact_text(value or "")
    cleaned = cleaned.replace("```", "` ` `")
    cleaned = cleaned.replace("<", "&lt;").replace(">", "&gt;")
    return cleaned.replace("\r", " ").replace("\n", " ").strip()


def _escape_json_code_block(obj: Any) -> str:
    raw = redact_text(json.dumps(obj, indent=2, ensure_ascii=True, sort_keys=True))
    return raw.replace("```", "` ` `").replace("</details>", "&lt;/details&gt;")


def format_github_step_summary(report: RunDiagnosticReport) -> str:
    """Render a comprehensive Markdown diagnostic summary for GitHub Actions Job Summary."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        heading = "## 🚨 Internship Scraper Run Summary — Error"
        status_label = "Error"
    elif sev == SEVERITY_DEGRADED:
        heading = "## ⚠️ Internship Scraper Run Summary — Degraded"
        status_label = "Degraded"
    else:
        heading = "## ✅ Internship Scraper Run Summary — Healthy"
        status_label = "Healthy"

    egress = (
        report.egress_summary
        if report.egress_summary is not None
        else load_runner_egress_summary()
    )
    probe = (
        report.topjobs_probe
        if report.topjobs_probe is not None
        else load_topjobs_probe_result()
    )
    error_lines = _build_error_lines(report)
    degraded_portals = report.degraded_portals

    lines = [
        heading,
        "",
        f"- **Status**: `{status_label}`",
        f"- **Trigger / Mode**: `{_escape_md_cell(report.mode_label)}`",
        f"- **Duration**: `{report.duration_seconds:.2f}s` ({_format_utc(report.started_at)} → {_format_utc(report.ended_at)})",
        f"- **Matching Jobs**: **{report.total_jobs}** total | **{report.new_jobs}** new",
        f"- **Portals Checked**: **{len(report.portal_diagnostics)}** ({len(degraded_portals)} degraded)",
        (
            f"- **Stage Health**: `history_ok={report.history_ok}`, "
            f"`weekly_ok={report.weekly_ok}`, `trend_ok={report.trend_ok}`"
        ),
        f"- **Runner Egress**: `{_escape_md_cell(egress.format_compact())}`",
    ]

    if probe.available:
        lines.extend(
            [
                "",
                "### TopJobs Connectivity Probe",
                "| IP Family | Exit Code | HTTP Status | Remote IP | Connect (s) |",
                "| --- | --- | --- | --- | --- |",
                f"| IPv4 | `{_escape_md_cell(probe.v4_exit)}` | `{_escape_md_cell(probe.v4_http)}` | `{_escape_md_cell(probe.v4_ip)}` | `{_escape_md_cell(probe.v4_connect_s)}` |",
                f"| IPv6 | `{_escape_md_cell(probe.v6_exit)}` | `{_escape_md_cell(probe.v6_http)}` | `{_escape_md_cell(probe.v6_ip)}` | `{_escape_md_cell(probe.v6_connect_s)}` |",
            ]
        )

    lines.extend(["", "### Errors / Exceptions"])
    if error_lines:
        lines.extend(redact_text(line).replace("\r", " ").replace("\n", " ") for line in error_lines)
    else:
        lines.append("None")

    lines.extend(["", "### Degraded Portals"])
    if not degraded_portals:
        lines.append("None")
    else:
        lines.extend(
            [
                "| Portal | Status | Blocker Class | Transport / IP | Server | Endpoint | Short Cause |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for diag in degraded_portals:
            ed: Optional[ErrorDiagnostic] = getattr(diag, "error_diagnostic", None)
            portal_val = _escape_md_cell(diag.portal_name)
            http_val = (
                ed.http_status
                if ed is not None and ed.http_status is not None
                else diag.http_status
            )
            status_cell = f"`{_escape_md_cell(diag.status)}`" + (
                f" ({http_val})" if http_val is not None else " (n/a)"
            )
            blocker_cell = f"`{_escape_md_cell(ed.blocker_class)}`" if ed is not None else "`other`"
            transport_cell = (
                f"`{_escape_md_cell(ed.transport)}/{_escape_md_cell(ed.ip_family)}`"
                if ed is not None
                else "`n/a`"
            )
            server_cell = _escape_md_cell(ed.server_header) if ed is not None else "unknown"
            endpoint_cell = (
                f"`{_escape_md_cell(ed.short_endpoint)}`"
                if ed is not None and ed.short_endpoint != "unknown"
                else "—"
            )
            cause_raw = (
                ed.summary or ed.raw_error or diag.message
                if ed is not None
                else strip_libcurl_boilerplate(diag.message)
            )
            cause_cell = _escape_md_cell(
                _truncate_str(cause_raw or "", ERROR_BODY_PREVIEW_COMPACT_LIMIT, "…")
            ) or "—"
            lines.append(
                f"| {portal_val} | {status_cell} | {blocker_cell} | {transport_cell} | "
                f"{server_cell} | {endpoint_cell} | {cause_cell} |"
            )

        lines.append("")
        for diag in degraded_portals:
            ed = getattr(diag, "error_diagnostic", None)
            http_val = (
                ed.http_status
                if ed is not None and ed.http_status is not None
                else diag.http_status
            )
            http_label = f"HTTP {http_val}" if http_val is not None else "HTTP n/a"
            blocker_label = ed.blocker_class if ed is not None else "other"
            summary_title = _escape_details_text(
                f"{diag.portal_name} — {blocker_label} ({http_label})"
            )
            lines.append("<details>")
            lines.append(f"<summary>{summary_title}</summary>")
            lines.append("")
            if ed is not None:
                lines.append(f"- **Endpoint**: `{_escape_details_text(ed.endpoint)}`")
                exc_desc = ed.exception_type or "n/a"
                raw_err = _escape_details_text(ed.raw_error or ed.summary or "—")
                lines.append(f"- **Exception**: `{_escape_details_text(exc_desc)}` — {raw_err}")
                meta_bits: List[str] = []
                if ed.tenant:
                    meta_bits.append(f"tenant={ed.tenant}")
                if ed.phase:
                    meta_bits.append(f"phase={ed.phase}")
                if ed.partial_context:
                    meta_bits.append(f"partial={ed.partial_context}")
                if ed.elapsed_ms is not None:
                    meta_bits.append(f"elapsed={ed.elapsed_ms}ms")
                if meta_bits:
                    lines.append(f"- **Context**: `{_escape_details_text(' | '.join(meta_bits))}`")
                headers_payload = {
                    "key_headers": ed.key_headers,
                    "redacted_headers": ed.redacted_headers,
                }
                lines.append("- **Headers (redacted)**:")
                lines.append("```json")
                lines.append(_escape_json_code_block(headers_payload))
                lines.append("```")
                preview = _truncate_str(
                    ed.body_preview or "", ERROR_BODY_PREVIEW_FULL_LIMIT, "…"
                )
                lines.append(
                    f"- **Body Preview**: `{_escape_details_text(preview) if preview else '<empty>'}`"
                )
            else:
                safe_note = _escape_details_text(
                    strip_libcurl_boilerplate(diag.message) or "No additional details recorded."
                )
                lines.append(f"- **Details**: {safe_note}")
            lines.append("")
            lines.append("</details>")

    lines.extend(["", "### Per-Portal Diagnostics"])
    sorted_diags = sorted(report.portal_diagnostics, key=lambda d: d.portal_name.lower())
    if not sorted_diags:
        lines.append("_No portal diagnostics recorded._")
    else:
        lines.extend(
            [
                "| Portal | Status | HTTP | Raw | Matched | Intern | Entry | Details | Note |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for diag in sorted_diags:
            http_val = str(diag.http_status) if diag.http_status is not None else "n/a"
            note_val = _escape_md_cell(diag.message) or "—"
            portal_val = _escape_md_cell(diag.portal_name)
            status_val = _escape_md_cell(diag.status)
            lines.append(
                f"| {portal_val} | `{status_val}` | {http_val} | {diag.raw_count} | "
                f"{diag.total_matched} | {diag.matched_internships} | {diag.matched_entry_level} | "
                f"{diag.detail_fetches_used} | {note_val} |"
            )

    return "\n".join(lines) + "\n"


def write_github_step_summary(
    report: RunDiagnosticReport,
    summary_path: Optional[str] = None,
) -> bool:
    """Append Markdown run summary to GITHUB_STEP_SUMMARY when configured."""
    target = (
        summary_path
        if summary_path is not None
        else os.getenv("GITHUB_STEP_SUMMARY", "")
    )
    resolved_path = (target or "").strip()
    if not resolved_path:
        return False

    try:
        markdown = format_github_step_summary(report)
        with open(resolved_path, "a", encoding="utf-8") as handle:
            handle.write(markdown)
        return True
    except OSError as exc:
        logger.warning(f"Failed to write GitHub step summary: {redact_text(str(exc))}")
        return False
