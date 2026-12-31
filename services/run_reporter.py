"""Per-run diagnostic data model, report-mode policy, Discord webhook, and self-contained HTML summary helpers."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
import logging
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import urllib.parse

import requests

from config.settings import DISCORD_WEBHOOK_URL
from scrapers import http_client
from scrapers.base import (
    ERROR_BODY_PREVIEW_COMPACT_LIMIT,
    ERROR_BODY_PREVIEW_FULL_LIMIT,
    STATUS_EMPTY_CONFIRMED,
    STATUS_OK,
    STATUS_SKIPPED,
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


@dataclass
class EgressBackendProbeResult:
    """Non-sensitive CI connectivity probe result for a configured egress backend."""

    backend: str
    target: str
    http_status: str = "000"
    elapsed_s: str = "unknown"
    server: str = "unknown"
    outcome: str = "unknown"


@dataclass
class EgressConfigSummary:
    """Non-sensitive summary of active runner mode, egress strategy, and backend labels."""

    runner_mode: str = "github_hosted"
    strategy: str = "worker_then_vps"
    active_backends: Tuple[str, ...] = (http_client.EGRESS_DIRECT,)

    @property
    def is_non_default(self) -> bool:
        return (
            self.runner_mode == "self_hosted"
            or any(b != http_client.EGRESS_DIRECT for b in self.active_backends)
        )

    def format_compact(self) -> str:
        backends_label = ", ".join(self.active_backends) if self.active_backends else http_client.EGRESS_DIRECT
        if self.runner_mode == "self_hosted":
            return redact_text(f"self_hosted · [{backends_label}]")
        return redact_text(f"{self.runner_mode} · {self.strategy} · [{backends_label}]")


def load_egress_backend_probes(
    env: Optional[Mapping[str, str]] = None,
) -> List[EgressBackendProbeResult]:
    """Load EGRESS_BACKEND_PROBES_JSON exported by the CI backend probe step."""
    source = os.environ if env is None else env
    raw = source.get("EGRESS_BACKEND_PROBES_JSON", "")
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []

    results: List[EgressBackendProbeResult] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        backend = redact_text(" ".join(str(item.get("backend", "") or "").split()).strip())
        target = redact_text(" ".join(str(item.get("target", "") or "").split()).strip())
        if not backend or not target:
            continue
        http_status = redact_text(" ".join(str(item.get("http_status", "000") or "000").split()).strip())
        elapsed_s = redact_text(" ".join(str(item.get("elapsed_s", "unknown") or "unknown").split()).strip())
        server = redact_text(" ".join(str(item.get("server", "unknown") or "unknown").split()).strip())
        outcome = redact_text(" ".join(str(item.get("outcome", "unknown") or "unknown").split()).strip())
        results.append(
            EgressBackendProbeResult(
                backend=backend,
                target=target,
                http_status=http_status or "000",
                elapsed_s=elapsed_s or "unknown",
                server=server or "unknown",
                outcome=outcome or "unknown",
            )
        )
    return results


def load_egress_config_summary(
    env: Optional[Mapping[str, str]] = None,
) -> EgressConfigSummary:
    """Resolve non-sensitive runner/egress strategy summary without exposing secrets or hosts."""
    cfg = http_client.resolve_egress_config(env=env)
    return EgressConfigSummary(
        runner_mode=cfg.runner_mode,
        strategy=cfg.strategy,
        active_backends=cfg.active_backend_labels,
    )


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
    egress_backend_probes: List[EgressBackendProbeResult] = field(default_factory=list)
    egress_config_summary: Optional[EgressConfigSummary] = None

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


def compute_payload_embeds_total_chars(payload: Dict[str, Any]) -> int:
    """Compute combined character count across all embeds in a Discord webhook payload."""
    return sum(compute_embed_total_chars(e) for e in (payload.get("embeds") or []))


def _shrink_embed_by(embed: Dict[str, Any], excess: int) -> bool:
    """Shrink one embed deterministically to reduce its character count; return True if shrunk."""
    if excess <= 0:
        return False
    desc = str(embed.get("description", "") or "")
    fields = embed.get("fields") or []
    footer_text = str((embed.get("footer") or {}).get("text", "") or "")

    if len(desc) > 128:
        target_len = max(128, len(desc) - excess - 20)
        if desc.startswith("```") and desc.endswith("```"):
            inner_budget = max(64, target_len - 16)
            body = desc[3:-3].strip("\n")
            lines = body.splitlines()
            lang = ""
            if lines and lines[0].isalpha():
                lang = lines[0]
                lines = lines[1:]
            kept: List[str] = []
            used = 0
            for idx, ln in enumerate(lines):
                rem = len(lines) - idx - 1
                reserve = len(f"\n... (+{rem} more)") if rem > 0 else 0
                sep = 1 if kept else 0
                if used + sep + len(ln) <= inner_budget - reserve:
                    kept.append(ln)
                    used += sep + len(ln)
                else:
                    omitted = len(lines) - len(kept)
                    kept.append(f"... (+{omitted} more)")
                    break
            header = f"```{lang}\n" if lang else "```\n"
            embed["description"] = header + "\n".join(kept) + "\n```"
        elif "\n" in desc:
            embed["description"] = _join_lines_with_overflow(
                desc.splitlines(), max_len=target_len
            )
        else:
            embed["description"] = _truncate_str(desc, target_len)
        return True

    shrinkable = [f for f in fields if len(f["value"]) > 48]
    if shrinkable:
        longest = max(shrinkable, key=lambda f: len(f["value"]))
        target_len = max(48, len(longest["value"]) - excess - 20)
        longest["value"] = _truncate_str(longest["value"], target_len)
        return True

    if len(footer_text) > 48:
        target_len = max(48, len(footer_text) - excess - 20)
        embed["footer"]["text"] = _truncate_str(footer_text, target_len)
        return True

    if fields:
        fields.pop()
        return True

    if desc:
        embed["description"] = _truncate_str(desc, max(0, len(desc) - excess))
        return True
    return False


def enforce_discord_limits(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically enforce Discord content, per-field, and combined 6000-char embed limits."""
    result: Dict[str, Any] = {}
    if "content" in payload and payload["content"] is not None:
        result["content"] = _truncate_str(str(payload["content"]), DISCORD_MAX_CONTENT_LEN)

    bounded_embeds: List[Dict[str, Any]] = []
    for raw_embed in (payload.get("embeds") or [])[:10]:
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
            before = compute_embed_total_chars(embed)
            if not _shrink_embed_by(embed, before - DISCORD_MAX_EMBED_TOTAL):
                break
            if compute_embed_total_chars(embed) >= before:
                break

        bounded_embeds.append(embed)

    # Enforce Discord's combined 6000-char limit across all embeds in the message.
    while sum(compute_embed_total_chars(e) for e in bounded_embeds) > DISCORD_MAX_EMBED_TOTAL:
        total_before = sum(compute_embed_total_chars(e) for e in bounded_embeds)
        excess = total_before - DISCORD_MAX_EMBED_TOTAL
        largest = max(bounded_embeds, key=compute_embed_total_chars)
        if not _shrink_embed_by(largest, excess) or (
            sum(compute_embed_total_chars(e) for e in bounded_embeds) >= total_before
        ):
            if len(bounded_embeds) > 1:
                bounded_embeds.pop()
                continue
            break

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
    egress_mode = getattr(ed, "egress_mode", None) or getattr(diag, "egress_mode", "") or http_client.EGRESS_DIRECT
    egress_trail = getattr(ed, "egress_trail", "") or getattr(diag, "egress_trail", "") or ""
    tags: List[str] = [http_part, ed.blocker_class]
    if egress_mode and egress_mode != http_client.EGRESS_DIRECT:
        tags.append(f"egress={egress_mode}")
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
    if " -> " in egress_trail:
        head += f" [trail={redact_text(egress_trail, extra_secrets=extra_secrets)}]"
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


_PORTAL_ISSUE_CAUSE_MAX_LEN = 120


def _sanitize_discord_portal_name(
    portal_name: str,
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Normalize and redact a portal name for safe single-line Discord markdown rendering."""
    cleaned = " ".join((portal_name or "").split()).replace("```", "")
    return redact_text(cleaned, extra_secrets=extra_secrets)


def _extract_concise_issue_cause(
    diag: PortalDiagnostic,
    extra_secrets: Optional[Sequence[str]] = None,
    max_len: int = _PORTAL_ISSUE_CAUSE_MAX_LEN,
) -> str:
    """Extract a concise, redacted, single-line cause for a degraded/failed portal bullet."""
    ed: Optional[ErrorDiagnostic] = getattr(diag, "error_diagnostic", None)
    parts: List[str] = []
    if ed is not None:
        if ed.partial_context:
            parts.append(
                redact_text(ed.partial_context, extra_secrets=extra_secrets).strip()
            )
        redacted_body = redact_text(
            ed.body_preview or "", extra_secrets=extra_secrets
        ).strip()
        if redacted_body:
            parts.append(redacted_body)
        else:
            status_val = ed.http_status if ed.http_status is not None else diag.http_status
            raw_err = redact_text(
                strip_libcurl_boilerplate(ed.raw_error or ""),
                extra_secrets=extra_secrets,
            ).strip()
            is_minimal_raw = not raw_err or (
                status_val is not None
                and raw_err.rstrip(": ").lower()
                in (f"http error {status_val}", f"http {status_val}", str(status_val))
            )
            fallback_src = (
                strip_libcurl_boilerplate(ed.summary or diag.message or "")
                if is_minimal_raw
                else raw_err
            )
            fallback = redact_text(fallback_src, extra_secrets=extra_secrets).strip()
            if fallback:
                parts.append(fallback)
    else:
        fallback = redact_text(
            strip_libcurl_boilerplate(diag.message or ""),
            extra_secrets=extra_secrets,
        ).strip()
        if fallback:
            parts.append(fallback)

    combined = " ".join("; ".join(p for p in parts if p).replace("```", " ").split())
    if not combined:
        return ""
    return _truncate_str(combined, max_len, "…")


def _format_discord_portal_issue_line(
    diag: PortalDiagnostic,
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Format one degraded/failed portal bullet for the Per-Portal Diagnostics embed."""
    portal = _sanitize_discord_portal_name(diag.portal_name, extra_secrets=extra_secrets)
    ed: Optional[ErrorDiagnostic] = getattr(diag, "error_diagnostic", None)
    status_val = (
        ed.http_status
        if ed is not None and ed.http_status is not None
        else diag.http_status
    )
    http_part = f"HTTP {status_val}" if status_val is not None else "HTTP n/a"
    reason = redact_text(
        ed.blocker_class if ed is not None else diag.status,
        extra_secrets=extra_secrets,
    )
    egress_mode = getattr(diag, "egress_mode", "") or http_client.EGRESS_DIRECT
    egress_suffix = (
        f" · egress={redact_text(egress_mode, extra_secrets=extra_secrets)}"
        if egress_mode != http_client.EGRESS_DIRECT
        else ""
    )
    head = f"• {portal}: {http_part} · {reason}{egress_suffix}"
    if diag.total_matched > 0:
        head += f" ({diag.total_matched} matched)"
    cause = _extract_concise_issue_cause(
        diag,
        extra_secrets=extra_secrets,
        max_len=_PORTAL_ISSUE_CAUSE_MAX_LEN,
    )
    if cause:
        return f"{head} — {cause}"
    return head


def _format_discord_portal_matched_line(
    diag: PortalDiagnostic,
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Format one matched-jobs portal bullet with all four metrics clearly labeled."""
    portal = _sanitize_discord_portal_name(diag.portal_name, extra_secrets=extra_secrets)
    http_part = str(diag.http_status) if diag.http_status is not None else "n/a"
    egress_mode = getattr(diag, "egress_mode", "") or http_client.EGRESS_DIRECT
    egress_trail = getattr(diag, "egress_trail", "") or ""
    extra = ""
    if " -> " in egress_trail:
        extra = f" · egress={redact_text(egress_trail, extra_secrets=extra_secrets)}"
    elif egress_mode != http_client.EGRESS_DIRECT:
        extra = f" · egress={redact_text(egress_mode, extra_secrets=extra_secrets)}"
    return (
        f"• {portal}: {diag.total_matched} matched · "
        f"{diag.detail_fetches_used} details · {diag.raw_count} total · HTTP {http_part}{extra}"
    )


def _format_discord_backend_probes_table(
    probes: Sequence[EgressBackendProbeResult],
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Format configured egress backend connectivity probes as a compact monospace table."""
    def _cell(val: str, width: int) -> str:
        clean = redact_text((val or "unknown").replace("```", "` ` `"), extra_secrets=extra_secrets)
        if len(clean) > width:
            return clean[: max(1, width - 1)] + "…"
        return clean.ljust(width)

    lines = [
        "Backend          Target          HTTP Time(s) Server",
        "---------------- --------------- ---- ------- ------------",
    ]
    for probe in probes[:10]:
        lines.append(
            f"{_cell(probe.backend, 16)} {_cell(probe.target, 15)} "
            f"{_cell(probe.http_status, 4)} {_cell(probe.elapsed_s, 7)} {_cell(probe.server, 12)}"
        )
    return "```text\n" + "\n".join(lines) + "\n```"


def _format_discord_probe_table(
    probe: TopJobsProbeResult,
    extra_secrets: Optional[Sequence[str]] = None,
) -> str:
    """Format TopJobs IPv4/IPv6 connectivity probe as a compact monospace table."""
    def _cell(val: str, width: int) -> str:
        clean = redact_text((val or "unknown").replace("```", "` ` `"), extra_secrets=extra_secrets)
        if len(clean) > width:
            return clean[: max(1, width - 1)] + "…"
        return clean.ljust(width)

    lines = [
        "Fam  Exit HTTP Remote IP       Conn(s)",
        "---- ---- ---- --------------- -------",
        (
            f"IPv4 {_cell(probe.v4_exit, 4)} {_cell(probe.v4_http, 4)} "
            f"{_cell(probe.v4_ip, 15)} {_cell(probe.v4_connect_s, 7)}"
        ),
        (
            f"IPv6 {_cell(probe.v6_exit, 4)} {_cell(probe.v6_http, 4)} "
            f"{_cell(probe.v6_ip, 15)} {_cell(probe.v6_connect_s, 7)}"
        ),
    ]
    return "```text\n" + "\n".join(lines) + "\n```"


def _format_discord_portal_diagnostics(
    diagnostics: Sequence[PortalDiagnostic],
    extra_secrets: Optional[Sequence[str]] = None,
    max_chars: int = DISCORD_MAX_DESC_LEN,
) -> str:
    """Format checked portals as a mobile-friendly grouped bullet list within max_chars."""
    if not diagnostics or max_chars <= 0:
        return ""

    issues: List[PortalDiagnostic] = []
    matched: List[PortalDiagnostic] = []
    ok_zero: List[PortalDiagnostic] = []
    empty_skipped: List[PortalDiagnostic] = []

    for diag in diagnostics:
        if getattr(diag, "is_degraded", False):
            issues.append(diag)
        elif diag.total_matched > 0:
            matched.append(diag)
        elif diag.status == STATUS_OK:
            ok_zero.append(diag)
        elif diag.status in (STATUS_EMPTY_CONFIRMED, STATUS_SKIPPED):
            empty_skipped.append(diag)

    issues.sort(key=lambda d: d.portal_name.lower())
    matched.sort(key=lambda d: (-d.total_matched, d.portal_name.lower()))
    ok_zero.sort(key=lambda d: d.portal_name.lower())
    empty_skipped.sort(key=lambda d: d.portal_name.lower())

    groups: List[Tuple[str, str, List[str]]] = []
    if issues:
        groups.append(
            (
                f"**❌ Issues ({len(issues)})**",
                "bullets",
                [
                    _format_discord_portal_issue_line(d, extra_secrets=extra_secrets)
                    for d in issues
                ],
            )
        )
    if matched:
        groups.append(
            (
                f"**✅ Matched Jobs ({len(matched)})**",
                "bullets",
                [
                    _format_discord_portal_matched_line(d, extra_secrets=extra_secrets)
                    for d in matched
                ],
            )
        )
    if ok_zero:
        groups.append(
            (
                f"**➖ OK, 0 Matches ({len(ok_zero)})**",
                "csv",
                [
                    _sanitize_discord_portal_name(d.portal_name, extra_secrets=extra_secrets)
                    for d in ok_zero
                ],
            )
        )
    if empty_skipped:
        groups.append(
            (
                f"**⚪ Empty / Skipped ({len(empty_skipped)})**",
                "csv",
                [
                    _sanitize_discord_portal_name(d.portal_name, extra_secrets=extra_secrets)
                    for d in empty_skipped
                ],
            )
        )

    if not groups:
        return ""

    total_items = sum(len(items) for _, _, items in groups)
    rendered_sections: List[str] = []
    rendered_items = 0
    used_chars = 0

    for header, mode, items in groups:
        section_prefix = "\n\n" if rendered_sections else ""
        header_block = f"{section_prefix}{header}\n"
        remaining_before_group = total_items - rendered_items

        if mode == "bullets":
            kept_lines: List[str] = []
            section_len = len(header_block)
            stopped = False

            for idx, line in enumerate(items):
                rem_after = remaining_before_group - idx - 1
                reserve = len(f"\n… (+{rem_after} more)") if rem_after > 0 else 0
                line_sep = "\n" if kept_lines else ""
                candidate_total = used_chars + section_len + len(line_sep) + len(line)

                if candidate_total + reserve <= max_chars:
                    kept_lines.append(line)
                    section_len += len(line_sep) + len(line)
                    rendered_items += 1
                else:
                    omitted = total_items - rendered_items
                    if kept_lines:
                        rendered_sections.append(
                            f"{header}\n"
                            + "\n".join(kept_lines)
                            + f"\n… (+{omitted} more)"
                        )
                    elif rendered_sections:
                        rendered_sections[-1] += f"\n… (+{omitted} more)"
                    else:
                        suffix = f"\n… (+{omitted - 1} more)" if omitted > 1 else ""
                        line_budget = max_chars - len(header) - 1 - len(suffix)
                        if line_budget >= 16:
                            clipped = _truncate_str(line, line_budget, "…")
                            rendered_sections.append(f"{header}\n{clipped}{suffix}")
                        else:
                            rendered_sections.append(
                                _truncate_str(f"{header}\n{line}", max_chars, "…")
                            )
                    stopped = True
                    break

            if stopped:
                break

            rendered_sections.append(f"{header}\n" + "\n".join(kept_lines))
            used_chars += section_len
        else:
            kept_names: List[str] = []
            section_len = len(header_block)
            stopped = False

            for idx, name in enumerate(items):
                rem_after = remaining_before_group - idx - 1
                reserve = len(f"\n… (+{rem_after} more)") if rem_after > 0 else 0
                name_sep = ", " if kept_names else ""
                candidate_total = used_chars + section_len + len(name_sep) + len(name)

                if candidate_total + reserve <= max_chars:
                    kept_names.append(name)
                    section_len += len(name_sep) + len(name)
                    rendered_items += 1
                else:
                    omitted = total_items - rendered_items
                    if kept_names:
                        rendered_sections.append(
                            f"{header}\n"
                            + ", ".join(kept_names)
                            + f"\n… (+{omitted} more)"
                        )
                    elif rendered_sections:
                        rendered_sections[-1] += f"\n… (+{omitted} more)"
                    else:
                        suffix = f"\n… (+{omitted - 1} more)" if omitted > 1 else ""
                        name_budget = max_chars - len(header) - 1 - len(suffix)
                        if name_budget >= 8:
                            clipped = _truncate_str(name, name_budget, "…")
                            rendered_sections.append(f"{header}\n{clipped}{suffix}")
                        else:
                            rendered_sections.append(
                                _truncate_str(f"{header}\n{name}", max_chars, "…")
                            )
                    stopped = True
                    break

            if stopped:
                break

            rendered_sections.append(f"{header}\n" + ", ".join(kept_names))
            used_chars += section_len

    result = "\n\n".join(rendered_sections)
    if len(result) > max_chars:
        result = _truncate_str(result, max_chars, "…")
    return result


def build_discord_payload(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build a color-coded, redacted, size-bounded Discord webhook embed payload with grouped portal diagnostics."""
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
    probe = (
        report.topjobs_probe
        if report.topjobs_probe is not None
        else load_topjobs_probe_result()
    )
    backend_probes = (
        report.egress_backend_probes
        if report.egress_backend_probes
        else load_egress_backend_probes()
    )
    egress_cfg = (
        report.egress_config_summary
        if report.egress_config_summary is not None
        else load_egress_config_summary()
    )

    mode_label = redact_text(report.mode_label, extra_secrets=extra_secrets)
    description = (
        f"Completed `{mode_label}` run in **{report.duration_seconds:.2f}s** — "
        f"**{report.total_jobs}** matching job(s), **{report.new_jobs}** new.\n"
        f"📄 Full interactive report attached as `run-summary.html`."
    )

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

    if egress.available or egress_cfg.is_non_default:
        egress_parts: List[str] = []
        if egress.available:
            egress_parts.append(egress.format_compact())
        if egress_cfg.is_non_default:
            egress_parts.append(egress_cfg.format_compact())
        fields.append(
            {
                "name": "Runner Egress",
                "value": redact_text(" | ".join(egress_parts), extra_secrets=extra_secrets),
                "inline": False,
            }
        )

    if probe.available:
        fields.append(
            {
                "name": "TopJobs Connectivity Probe",
                "value": _format_discord_probe_table(probe, extra_secrets=extra_secrets),
                "inline": False,
            }
        )

    if backend_probes:
        fields.append(
            {
                "name": "Egress Backend Probes",
                "value": _format_discord_backend_probes_table(
                    backend_probes, extra_secrets=extra_secrets
                ),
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

    summary_embed: Dict[str, Any] = {
        "title": title,
        "description": description,
        "color": color,
        "fields": fields,
        "footer": {"text": f"Ended {_format_utc(report.ended_at)}"},
    }

    bounded_summary = enforce_discord_limits({"embeds": [summary_embed]})["embeds"][0]
    embeds: List[Dict[str, Any]] = [bounded_summary]
    if report.portal_diagnostics:
        diag_title = f"📋 Per-Portal Diagnostics ({len(report.portal_diagnostics)})"
        remaining_budget = (
            DISCORD_MAX_EMBED_TOTAL
            - compute_embed_total_chars(bounded_summary)
            - len(diag_title)
        )
        desc_budget = min(DISCORD_MAX_DESC_LEN, max(0, remaining_budget))
        portal_block = _format_discord_portal_diagnostics(
            report.portal_diagnostics,
            extra_secrets=extra_secrets,
            max_chars=desc_budget,
        )
        if portal_block:
            embeds.append(
                {
                    "title": diag_title,
                    "description": portal_block,
                    "color": color,
                }
            )

    raw_payload: Dict[str, Any] = {"embeds": embeds}
    return enforce_discord_limits(raw_payload)


def _esc_html(value: Any, extra_secrets: Optional[Sequence[str]] = None) -> str:
    """Redact secrets and HTML-escape dynamic text for safe embedding in run-summary.html."""
    raw = "" if value is None else str(value)
    return html.escape(redact_text(raw, extra_secrets=extra_secrets), quote=True)


def format_html_run_summary(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
    max_log_bytes: int = 384 * 1024,
) -> str:
    """Render a self-contained, redacted HTML diagnostic report for Discord attachment."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        status_label = "Error"
        accent = "#dc2626"
        badge_bg = "#fee2e2"
        badge_fg = "#991b1b"
        icon = "🚨"
    elif sev == SEVERITY_DEGRADED:
        status_label = "Degraded"
        accent = "#d97706"
        badge_bg = "#fef3c7"
        badge_fg = "#92400e"
        icon = "⚠️"
    else:
        status_label = "Healthy"
        accent = "#16a34a"
        badge_bg = "#dcfce7"
        badge_fg = "#166534"
        icon = "✅"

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
    backend_probes = (
        report.egress_backend_probes
        if report.egress_backend_probes
        else load_egress_backend_probes()
    )
    egress_cfg = (
        report.egress_config_summary
        if report.egress_config_summary is not None
        else load_egress_config_summary()
    )
    degraded_portals = report.degraded_portals
    error_lines = _build_error_lines(report, extra_secrets=extra_secrets)
    sorted_diags = sorted(report.portal_diagnostics, key=lambda d: d.portal_name.lower())

    ci_link_html = ""

    probe_section = ""
    if probe.available:
        probe_section = f"""
        <section class="card">
            <h2>TopJobs Connectivity Probe</h2>
            <table>
                <thead>
                    <tr><th>IP Family</th><th>Exit Code</th><th>HTTP Status</th><th>Remote IP</th><th>Connect (s)</th></tr>
                </thead>
                <tbody>
                    <tr>
                        <td>IPv4</td>
                        <td><code>{_esc_html(probe.v4_exit, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v4_http, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v4_ip, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v4_connect_s, extra_secrets)}</code></td>
                    </tr>
                    <tr>
                        <td>IPv6</td>
                        <td><code>{_esc_html(probe.v6_exit, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v6_http, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v6_ip, extra_secrets)}</code></td>
                        <td><code>{_esc_html(probe.v6_connect_s, extra_secrets)}</code></td>
                    </tr>
                </tbody>
            </table>
        </section>"""

    backend_probe_section = ""
    if backend_probes:
        bp_rows = "".join(
            f"<tr>"
            f"<td><code>{_esc_html(bp.backend, extra_secrets)}</code></td>"
            f"<td><code>{_esc_html(bp.target, extra_secrets)}</code></td>"
            f"<td><code>{_esc_html(bp.http_status, extra_secrets)}</code></td>"
            f"<td><code>{_esc_html(bp.elapsed_s, extra_secrets)}</code></td>"
            f"<td><code>{_esc_html(bp.server, extra_secrets)}</code></td>"
            f"<td><code>{_esc_html(bp.outcome, extra_secrets)}</code></td>"
            f"</tr>"
            for bp in backend_probes
        )
        backend_probe_section = f"""
        <section class="card">
            <h2>Egress Backend Probes</h2>
            <table>
                <thead>
                    <tr><th>Backend</th><th>Target</th><th>HTTP Status</th><th>Elapsed (s)</th><th>Server</th><th>Outcome</th></tr>
                </thead>
                <tbody>{bp_rows}</tbody>
            </table>
        </section>"""

    if error_lines:
        error_items = "".join(
            f"<li>{_esc_html(line.lstrip('• ').strip(), extra_secrets)}</li>"
            for line in error_lines
        )
        errors_body = f"<ul>{error_items}</ul>"
    else:
        errors_body = '<p class="muted">None</p>'

    if not degraded_portals:
        degraded_body = '<p class="muted">None — all checked portals healthy.</p>'
    else:
        deg_rows: List[str] = []
        deg_details: List[str] = []
        for diag in degraded_portals:
            ed: Optional[ErrorDiagnostic] = getattr(diag, "error_diagnostic", None)
            http_val = (
                ed.http_status
                if ed is not None and ed.http_status is not None
                else diag.http_status
            )
            status_text = f"{diag.status} ({http_val if http_val is not None else 'n/a'})"
            blocker_text = ed.blocker_class if ed is not None else "other"
            transport_text = (
                f"{ed.transport}/{ed.ip_family}" if ed is not None else "n/a"
            )
            server_text = ed.server_header if ed is not None else "unknown"
            endpoint_short = (
                ed.short_endpoint
                if ed is not None and ed.short_endpoint != "unknown"
                else "—"
            )
            cause_raw = (
                ed.summary or ed.raw_error or diag.message
                if ed is not None
                else strip_libcurl_boilerplate(diag.message)
            )
            cause_text = _truncate_str(cause_raw or "—", ERROR_BODY_PREVIEW_COMPACT_LIMIT, "…")
            egress_mode = (
                getattr(ed, "egress_mode", None)
                or getattr(diag, "egress_mode", "")
                or http_client.EGRESS_DIRECT
            )
            egress_trail = (
                getattr(ed, "egress_trail", "")
                or getattr(diag, "egress_trail", "")
                or ""
            )
            egress_cell = f"<code>{_esc_html(egress_mode, extra_secrets)}</code>"
            if " -> " in egress_trail:
                egress_cell += f"<br/><small><code>{_esc_html(egress_trail, extra_secrets)}</code></small>"
            deg_rows.append(
                f"<tr>"
                f"<td><strong>{_esc_html(diag.portal_name, extra_secrets)}</strong></td>"
                f"<td><code>{_esc_html(status_text, extra_secrets)}</code></td>"
                f"<td><span class=\"tag\">{_esc_html(blocker_text, extra_secrets)}</span></td>"
                f"<td>{egress_cell}</td>"
                f"<td><code>{_esc_html(transport_text, extra_secrets)}</code></td>"
                f"<td><code>{_esc_html(server_text, extra_secrets)}</code></td>"
                f"<td><code>{_esc_html(endpoint_short, extra_secrets)}</code></td>"
                f"<td>{_esc_html(cause_text, extra_secrets)}</td>"
                f"</tr>"
            )

            http_label = f"HTTP {http_val}" if http_val is not None else "HTTP n/a"
            summary_label = f"{diag.portal_name} — {blocker_text} ({http_label})"
            if ed is not None:
                meta_bits: List[str] = []
                if egress_mode:
                    meta_bits.append(f"egress={egress_mode}")
                if egress_trail:
                    meta_bits.append(f"trail={egress_trail}")
                if ed.tenant:
                    meta_bits.append(f"tenant={ed.tenant}")
                if ed.phase:
                    meta_bits.append(f"phase={ed.phase}")
                if ed.partial_context:
                    meta_bits.append(f"partial={ed.partial_context}")
                if ed.elapsed_ms is not None:
                    meta_bits.append(f"elapsed={ed.elapsed_ms}ms")
                meta_li = (
                    f"<li><strong>Context:</strong> <code>{_esc_html(' | '.join(meta_bits), extra_secrets)}</code></li>"
                    if meta_bits
                    else ""
                )
                headers_json = json.dumps(
                    {
                        "key_headers": ed.key_headers,
                        "redacted_headers": ed.redacted_headers,
                    },
                    indent=2,
                    ensure_ascii=True,
                    sort_keys=True,
                )
                preview = _truncate_str(
                    ed.body_preview or "", ERROR_BODY_PREVIEW_FULL_LIMIT, "…"
                ) or "<empty>"
                deg_details.append(
                    f"<details>"
                    f"<summary>{_esc_html(summary_label, extra_secrets)}</summary>"
                    f"<ul>"
                    f"<li><strong>Endpoint:</strong> <code>{_esc_html(ed.endpoint, extra_secrets)}</code></li>"
                    f"<li><strong>Exception:</strong> <code>{_esc_html(ed.exception_type or 'n/a', extra_secrets)}</code> — "
                    f"{_esc_html(ed.raw_error or ed.summary or '—', extra_secrets)}</li>"
                    f"{meta_li}"
                    f"<li><strong>Body Preview:</strong> <code>{_esc_html(preview, extra_secrets)}</code></li>"
                    f"</ul>"
                    f"<pre>{_esc_html(headers_json, extra_secrets)}</pre>"
                    f"</details>"
                )
            else:
                deg_details.append(
                    f"<details>"
                    f"<summary>{_esc_html(summary_label, extra_secrets)}</summary>"
                    f"<p>{_esc_html(strip_libcurl_boilerplate(diag.message) or 'No additional details recorded.', extra_secrets)}</p>"
                    f"</details>"
                )

        degraded_body = (
            "<table><thead><tr>"
            "<th>Portal</th><th>Status</th><th>Blocker Class</th><th>Egress</th><th>Transport / IP</th>"
            "<th>Server</th><th>Endpoint</th><th>Short Cause</th>"
            "</tr></thead><tbody>"
            + "".join(deg_rows)
            + "</tbody></table>"
            + '<div class="details-list">'
            + "".join(deg_details)
            + "</div>"
        )

    if not sorted_diags:
        all_portals_body = '<p class="muted">No portal diagnostics recorded.</p>'
    else:
        portal_rows = []
        for diag in sorted_diags:
            http_val = str(diag.http_status) if diag.http_status is not None else "n/a"
            p_egress_mode = getattr(diag, "egress_mode", "") or http_client.EGRESS_DIRECT
            p_egress_trail = getattr(diag, "egress_trail", "") or ""
            p_egress_cell = f"<code>{_esc_html(p_egress_mode, extra_secrets)}</code>"
            if " -> " in p_egress_trail:
                p_egress_cell += f"<br/><small><code>{_esc_html(p_egress_trail, extra_secrets)}</code></small>"
            portal_rows.append(
                f"<tr>"
                f"<td>{_esc_html(diag.portal_name, extra_secrets)}</td>"
                f"<td><code>{_esc_html(diag.status, extra_secrets)}</code></td>"
                f"<td>{p_egress_cell}</td>"
                f"<td>{_esc_html(http_val, extra_secrets)}</td>"
                f"<td>{diag.raw_count}</td>"
                f"<td>{diag.total_matched}</td>"
                f"<td>{diag.matched_internships}</td>"
                f"<td>{diag.matched_entry_level}</td>"
                f"<td>{diag.detail_fetches_used}</td>"
                f"<td>{_esc_html(diag.message or '—', extra_secrets)}</td>"
                f"</tr>"
            )
        all_portals_body = (
            "<table><thead><tr>"
            "<th>Portal</th><th>Status</th><th>Egress</th><th>HTTP</th><th>Raw</th><th>Matched</th>"
            "<th>Intern</th><th>Entry</th><th>Details</th><th>Note</th>"
            "</tr></thead><tbody>"
            + "".join(portal_rows)
            + "</tbody></table>"
        )

    log_bytes = truncate_log_attachment(
        report.run_log,
        max_bytes=max_log_bytes,
        extra_secrets=extra_secrets,
    )
    log_section = ""
    if log_bytes:
        log_text = log_bytes.decode("utf-8", errors="replace")
        log_section = f"""
        <section class="card">
            <details>
                <summary><strong>Full Run Log (redacted)</strong></summary>
                <pre class="log-pre">{_esc_html(log_text, extra_secrets)}</pre>
            </details>
        </section>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Scraper Run Summary — {_esc_html(status_label, extra_secrets)}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; line-height: 1.5; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  .hero {{ background: #1e293b; border-left: 6px solid {accent}; border-radius: 10px; padding: 18px 22px; margin-bottom: 18px; }}
  .hero h1 {{ margin: 0 0 6px; font-size: 20px; }}
  .badge {{ display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; background: {badge_bg}; color: {badge_fg}; vertical-align: middle; margin-left: 8px; }}
  .sub {{ font-size: 13px; color: #94a3b8; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 18px; }}
  .metric {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 12px 14px; }}
  .metric .k {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: #94a3b8; }}
  .metric .v {{ font-size: 15px; font-weight: 600; margin-top: 4px; word-break: break-word; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 16px 18px; margin-bottom: 16px; overflow-x: auto; }}
  .card h2 {{ margin: 0 0 12px; font-size: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #334155; vertical-align: top; }}
  th {{ color: #94a3b8; font-weight: 600; white-space: nowrap; }}
  code {{ background: #0f172a; padding: 1px 5px; border-radius: 4px; font-size: 12px; word-break: break-word; }}
  .tag {{ display: inline-block; background: #334155; color: #f8fafc; padding: 2px 7px; border-radius: 5px; font-size: 12px; font-family: ui-monospace, monospace; }}
  details {{ background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 10px 12px; margin-top: 10px; }}
  summary {{ cursor: pointer; font-weight: 600; }}
  pre {{ background: #020617; color: #cbd5e1; padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 12px; margin: 8px 0 0; white-space: pre-wrap; word-break: break-word; }}
  .log-pre {{ max-height: 480px; overflow-y: auto; }}
  .muted {{ color: #94a3b8; margin: 0; font-size: 13px; }}
  ul {{ margin: 6px 0 0; padding-left: 20px; font-size: 13px; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <h1>{icon} Internship Scraper Run Summary <span class="badge">{_esc_html(status_label, extra_secrets)}</span></h1>
    <div class="sub">
      {_esc_html(_format_utc(report.started_at), extra_secrets)} → {_esc_html(_format_utc(report.ended_at), extra_secrets)}
      · Trigger/Mode: <code>{_esc_html(report.mode_label, extra_secrets)}</code>{ci_link_html}
    </div>
  </header>

  <div class="grid">
    <div class="metric"><div class="k">Duration</div><div class="v">{report.duration_seconds:.2f}s</div></div>
    <div class="metric"><div class="k">Matching Jobs</div><div class="v">{report.total_jobs} total / {report.new_jobs} new</div></div>
    <div class="metric"><div class="k">Portals Checked</div><div class="v">{len(report.portal_diagnostics)} ({len(degraded_portals)} degraded)</div></div>
    <div class="metric"><div class="k">Stage Health</div><div class="v">history={report.history_ok}, weekly={report.weekly_ok}, trend={report.trend_ok}</div></div>
    <div class="metric"><div class="k">Runner Egress</div><div class="v">{_esc_html(egress.format_compact(), extra_secrets)}</div></div>
    <div class="metric"><div class="k">Egress Routing</div><div class="v">{_esc_html(egress_cfg.format_compact(), extra_secrets)}</div></div>
  </div>
  {probe_section}
  {backend_probe_section}
  <section class="card">
    <h2>Errors / Exceptions</h2>
    {errors_body}
  </section>

  <section class="card">
    <h2>Degraded Portals</h2>
    {degraded_body}
  </section>

  <section class="card">
    <h2>Per-Portal Diagnostics</h2>
    {all_portals_body}
  </section>
  {log_section}
</div>
</body>
</html>
"""


def encode_html_summary_attachment(
    report: RunDiagnosticReport,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    extra_secrets: Optional[Sequence[str]] = None,
) -> bytes:
    """Encode redacted self-contained run-summary.html bounded safely under Discord limits."""
    log_budget = max(0, max_bytes - 128 * 1024)
    html_doc = format_html_run_summary(
        report,
        extra_secrets=extra_secrets,
        max_log_bytes=log_budget,
    )
    encoded = html_doc.encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded
    # Retry with minimal log budget if tables alone are large
    minimal_doc = format_html_run_summary(
        report,
        extra_secrets=extra_secrets,
        max_log_bytes=0,
    )
    minimal_encoded = minimal_doc.encode("utf-8")
    if len(minimal_encoded) <= max_bytes:
        return minimal_encoded
    return minimal_encoded[:max_bytes].decode("utf-8", errors="ignore").encode("utf-8")


def send_discord_run_report(
    report: RunDiagnosticReport,
    webhook_url: Optional[str] = None,
    timeout: int = 15,
) -> bool:
    """Post per-run diagnostic embed with self-contained run-summary.html attachment to Discord."""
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
        html_bytes = encode_html_summary_attachment(
            report,
            extra_secrets=[resolved_url],
        )

        response = requests.post(
            resolved_url,
            data={"payload_json": json.dumps(payload)},
            files={
                "files[0]": (
                    "run-summary.html",
                    html_bytes,
                    "text/html; charset=utf-8",
                )
            },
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
