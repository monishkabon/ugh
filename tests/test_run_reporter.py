from datetime import datetime, timezone
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import requests

from scrapers.base import (
    STATUS_API_ERROR,
    STATUS_BLOCKED,
    STATUS_EMPTY_CONFIRMED,
    STATUS_NETWORK_ERROR,
    STATUS_OK,
    STATUS_RATE_LIMITED,
    STATUS_SKIPPED,
    PortalDiagnostic,
    build_error_diagnostic,
)
from services.run_reporter import (
    DISCORD_COLOR_DEGRADED,
    DISCORD_COLOR_ERROR,
    DISCORD_COLOR_HEALTHY,
    DISCORD_MAX_CONTENT_LEN,
    DISCORD_MAX_DESC_LEN,
    DISCORD_MAX_EMBED_TOTAL,
    DISCORD_MAX_FIELD_VALUE_LEN,
    REPORT_MODE_ALWAYS,
    REPORT_MODE_ERRORS,
    REPORT_MODE_NEVER,
    SEVERITY_DEGRADED,
    SEVERITY_ERROR,
    SEVERITY_HEALTHY,
    RunDiagnosticReport,
    RunErrorRecord,
    build_discord_payload,
    compute_embed_total_chars,
    compute_payload_embeds_total_chars,
    encode_html_summary_attachment,
    enforce_discord_limits,
    format_html_run_summary,
    resolve_report_mode,
    send_discord_run_report,
    should_send_report,
    truncate_log_attachment,
)


def _make_report(**overrides) -> RunDiagnosticReport:
    started = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    ended = datetime(2026, 12, 23, 12, 0, 14, tzinfo=timezone.utc)
    defaults = dict(
        started_at=started,
        ended_at=ended,
        duration_seconds=14.25,
        trigger="schedule",
        mode="normal",
        total_jobs=18,
        new_jobs=3,
        history_ok=True,
        weekly_ok=True,
        trend_ok=True,
        errors=[],
        portal_diagnostics=[
            PortalDiagnostic(portal_name="WSO2", status=STATUS_OK, http_status=200, raw_count=10),
            PortalDiagnostic(portal_name="Virtusa", status=STATUS_SKIPPED, message="aggregator fallback"),
        ],
        run_log="2026-12-23 12:00:00 [INFO] main: Scraper started\n",
    )
    defaults.update(overrides)
    return RunDiagnosticReport(**defaults)


class TestRunReporter(unittest.TestCase):
    def test_severity_precedence_and_discord_colors(self):
        healthy = _make_report()
        self.assertEqual(healthy.severity, SEVERITY_HEALTHY)
        self.assertFalse(healthy.is_alertable)
        healthy_payload = build_discord_payload(healthy)
        self.assertEqual(healthy_payload["embeds"][0]["color"], DISCORD_COLOR_HEALTHY)

        degraded = _make_report(
            portal_diagnostics=[
                PortalDiagnostic(portal_name="WSO2", status=STATUS_OK, http_status=200, raw_count=5),
                PortalDiagnostic(
                    portal_name="Workday",
                    status=STATUS_RATE_LIMITED,
                    http_status=429,
                    message="HTTP 429 on search endpoint",
                ),
            ]
        )
        self.assertEqual(degraded.severity, SEVERITY_DEGRADED)
        self.assertTrue(degraded.is_alertable)
        degraded_payload = build_discord_payload(degraded)
        self.assertEqual(degraded_payload["embeds"][0]["color"], DISCORD_COLOR_DEGRADED)
        fields_by_name = {f["name"]: f["value"] for f in degraded_payload["embeds"][0]["fields"]}
        self.assertIn("Workday", fields_by_name["Degraded Portals"])
        self.assertIn("429", fields_by_name["Degraded Portals"])
        self.assertIn("HTTP 429 on search endpoint", fields_by_name["Degraded Portals"])
        degraded_diag = degraded_payload["embeds"][1]
        self.assertIn("Per-Portal Diagnostics (2)", degraded_diag["title"])
        self.assertNotIn("```", degraded_diag["description"])
        self.assertIn("**❌ Issues (1)**", degraded_diag["description"])
        self.assertIn(
            "• Workday: HTTP 429 · rate_limited — HTTP 429 on search endpoint",
            degraded_diag["description"],
        )
        self.assertIn("**➖ OK, 0 Matches (1)**\nWSO2", degraded_diag["description"])
        self.assertNotIn("**✅ Matched Jobs", degraded_diag["description"])
        self.assertNotIn("**⚪ Empty / Skipped", degraded_diag["description"])

        # Error from stage flag failure without exception
        history_failed = _make_report(history_ok=False)
        self.assertEqual(history_failed.severity, SEVERITY_ERROR)
        self.assertEqual(
            build_discord_payload(history_failed)["embeds"][0]["color"],
            DISCORD_COLOR_ERROR,
        )

        # Error strictly dominates degraded when both occur
        both = _make_report(
            portal_diagnostics=degraded.portal_diagnostics,
            errors=[RunErrorRecord(stage="TopJobs", error_type="RuntimeError", message="Parse crash")],
        )
        self.assertEqual(both.severity, SEVERITY_ERROR)
        both_embed = build_discord_payload(both)["embeds"][0]
        self.assertEqual(both_embed["color"], DISCORD_COLOR_ERROR)
        both_fields = {f["name"]: f["value"] for f in both_embed["fields"]}
        self.assertIn("TopJobs", both_fields["Errors / Exceptions"])
        self.assertIn("Workday", both_fields["Degraded Portals"])

    def test_discord_payload_enforces_character_limits_and_redacts_secrets(self):
        secret_webhook = "https://discord.com/api/webhooks/999/super-secret-token"
        many_errors = [
            RunErrorRecord(
                stage=f"Scraper{i}",
                error_type="ValueError",
                message=f"Failure referencing {secret_webhook} and " + ("X" * 350),
            )
            for i in range(15)
        ]
        many_degraded = [
            PortalDiagnostic(
                portal_name=f"Portal{i}",
                status=STATUS_API_ERROR,
                http_status=502,
                message="Upstream gateway failure " + ("Y" * 300),
            )
            for i in range(20)
        ]
        report = _make_report(errors=many_errors, portal_diagnostics=many_degraded)

        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": secret_webhook}, clear=False):
            payload = build_discord_payload(report)

        serialized = json.dumps(payload)
        self.assertNotIn(secret_webhook, serialized)
        self.assertIn("[REDACTED]", serialized)

        if "content" in payload and payload["content"] is not None:
            self.assertLessEqual(len(payload["content"]), DISCORD_MAX_CONTENT_LEN)

        for emb in payload["embeds"]:
            self.assertLessEqual(len(emb.get("description", "")), DISCORD_MAX_DESC_LEN)
            for fld in emb.get("fields", []):
                self.assertLessEqual(len(fld["value"]), DISCORD_MAX_FIELD_VALUE_LEN)
            self.assertLessEqual(compute_embed_total_chars(emb), DISCORD_MAX_EMBED_TOTAL)
        self.assertLessEqual(compute_payload_embeds_total_chars(payload), DISCORD_MAX_EMBED_TOTAL)

        # Also stress-test enforce_discord_limits with extreme content + description + 25 max-size fields
        oversized = {
            "content": "C" * 3500,
            "embeds": [
                {
                    "title": "T" * 400,
                    "description": "D" * 5000,
                    "footer": {"text": "F" * 2500},
                    "fields": [
                        {"name": f"Field {i}", "value": "V" * 1500, "inline": False}
                        for i in range(20)
                    ],
                }
            ],
        }
        bounded = enforce_discord_limits(oversized)
        self.assertLessEqual(len(bounded["content"]), DISCORD_MAX_CONTENT_LEN)
        bounded_embed = bounded["embeds"][0]
        self.assertLessEqual(len(bounded_embed["description"]), DISCORD_MAX_DESC_LEN)
        for fld in bounded_embed["fields"]:
            self.assertLessEqual(len(fld["value"]), DISCORD_MAX_FIELD_VALUE_LEN)
        self.assertLessEqual(compute_embed_total_chars(bounded_embed), DISCORD_MAX_EMBED_TOTAL)

    def test_discord_per_portal_diagnostics_grouped_sections_hiding_and_limits(self):
        timeout_ed = build_error_diagnostic(
            portal_name="TopJobs",
            error_category=STATUS_NETWORK_ERROR,
            exc=RuntimeError("curl: (28) Connection timed out after 10000 ms"),
            url="https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
            ip_family="ipv4",
            elapsed_ms=10000,
        )
        report = _make_report(
            portal_diagnostics=[
                PortalDiagnostic(
                    portal_name="TopJobs",
                    status=STATUS_NETWORK_ERROR,
                    http_status=None,
                    message=timeout_ed.summary,
                    error_diagnostic=timeout_ed,
                ),
                PortalDiagnostic(
                    portal_name="Workday",
                    status=STATUS_RATE_LIMITED,
                    http_status=429,
                    message="HTTP 429 on search endpoint",
                ),
                PortalDiagnostic(
                    portal_name="Zeta",
                    status=STATUS_OK,
                    http_status=None,
                    raw_count=3,
                    detail_fetches_used=0,
                    matched_internships=2,
                ),
                PortalDiagnostic(
                    portal_name="Alpha",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=20,
                    detail_fetches_used=4,
                    matched_internships=3,
                    matched_entry_level=2,
                ),
                PortalDiagnostic(
                    portal_name="Beta",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=7,
                    detail_fetches_used=1,
                    matched_entry_level=2,
                ),
                PortalDiagnostic(portal_name="Dialog", status=STATUS_OK, http_status=200, raw_count=12),
                PortalDiagnostic(portal_name="Ascentic", status=STATUS_OK, http_status=200, raw_count=4),
                PortalDiagnostic(portal_name="Virtusa", status=STATUS_SKIPPED, message="aggregator fallback"),
                PortalDiagnostic(portal_name="Cargills", status=STATUS_EMPTY_CONFIRMED, http_status=200),
            ]
        )

        payload = build_discord_payload(report)
        self.assertEqual(len(payload["embeds"]), 2)
        diag_embed = payload["embeds"][1]
        self.assertEqual(diag_embed["title"], "📋 Per-Portal Diagnostics (9)")
        desc = diag_embed["description"]

        self.assertNotIn("```", desc)
        for abbr in ("EMPT", "SKIP", "LAY"):
            self.assertNotIn(abbr, desc)

        issues_hdr = "**❌ Issues (2)**"
        matched_hdr = "**✅ Matched Jobs (3)**"
        ok_hdr = "**➖ OK, 0 Matches (2)**"
        empty_hdr = "**⚪ Empty / Skipped (2)**"
        for hdr in (issues_hdr, matched_hdr, ok_hdr, empty_hdr):
            self.assertIn(hdr, desc)
        self.assertLess(desc.index(issues_hdr), desc.index(matched_hdr))
        self.assertLess(desc.index(matched_hdr), desc.index(ok_hdr))
        self.assertLess(desc.index(ok_hdr), desc.index(empty_hdr))

        self.assertIn("• TopJobs: HTTP n/a · connect_timeout — ", desc)
        self.assertIn("• Workday: HTTP 429 · rate_limited — HTTP 429 on search endpoint", desc)

        alpha_line = "• Alpha: 5 matched · 4 details · 20 total · HTTP 200"
        beta_line = "• Beta: 2 matched · 1 details · 7 total · HTTP 200"
        zeta_line = "• Zeta: 2 matched · 0 details · 3 total · HTTP n/a"
        self.assertIn(alpha_line, desc)
        self.assertIn(beta_line, desc)
        self.assertIn(zeta_line, desc)
        self.assertLess(desc.index(alpha_line), desc.index(beta_line))
        self.assertLess(desc.index(beta_line), desc.index(zeta_line))

        self.assertIn(f"{ok_hdr}\nAscentic, Dialog", desc)
        self.assertIn(f"{empty_hdr}\nCargills, Virtusa", desc)

        # Hide empty groups when only one group is populated
        only_matched = _make_report(
            portal_diagnostics=[
                PortalDiagnostic(
                    portal_name="WSO2",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=8,
                    detail_fetches_used=2,
                    matched_internships=1,
                )
            ]
        )
        only_matched_desc = build_discord_payload(only_matched)["embeds"][1]["description"]
        self.assertEqual(
            only_matched_desc,
            "**✅ Matched Jobs (1)**\n• WSO2: 1 matched · 2 details · 8 total · HTTP 200",
        )
        self.assertNotIn("❌ Issues", only_matched_desc)
        self.assertNotIn("➖ OK, 0 Matches", only_matched_desc)
        self.assertNotIn("⚪ Empty / Skipped", only_matched_desc)

        only_empty = _make_report(
            portal_diagnostics=[
                PortalDiagnostic(portal_name="CodeGen", status=STATUS_EMPTY_CONFIRMED, http_status=200),
            ]
        )
        only_empty_desc = build_discord_payload(only_empty)["embeds"][1]["description"]
        self.assertEqual(only_empty_desc, "**⚪ Empty / Skipped (1)**\nCodeGen")
        self.assertNotIn("❌ Issues", only_empty_desc)
        self.assertNotIn("✅ Matched Jobs", only_empty_desc)
        self.assertNotIn("➖ OK, 0 Matches", only_empty_desc)

        # Overflow truncation stays strictly within Discord 4,096 desc & 6,000 combined embed limits
        secret_hook = "https://discord.com/api/webhooks/777/overflow-secret-token"
        overflow_diags = (
            [
                PortalDiagnostic(
                    portal_name=f"BrokenPortal{i:02d}",
                    status=STATUS_API_ERROR,
                    http_status=503,
                    message=f"Gateway failure via {secret_hook} " + ("Z" * 180),
                )
                for i in range(35)
            ]
            + [
                PortalDiagnostic(
                    portal_name=f"MatchedPortal{i:02d}",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=25,
                    detail_fetches_used=5,
                    matched_internships=i + 1,
                )
                for i in range(25)
            ]
            + [
                PortalDiagnostic(portal_name=f"ZeroPortal{i:02d}", status=STATUS_OK, http_status=200)
                for i in range(25)
            ]
            + [
                PortalDiagnostic(portal_name=f"SkippedPortal{i:02d}", status=STATUS_SKIPPED)
                for i in range(15)
            ]
        )
        overflow_report = _make_report(
            errors=[
                RunErrorRecord(
                    stage=f"Stage{i}",
                    error_type="RuntimeError",
                    message=f"Error {i} " + ("E" * 200),
                )
                for i in range(12)
            ],
            portal_diagnostics=overflow_diags,
        )
        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": secret_hook}, clear=False):
            overflow_payload = build_discord_payload(overflow_report)

        self.assertEqual(len(overflow_payload["embeds"]), 2)
        overflow_diag_embed = overflow_payload["embeds"][1]
        self.assertEqual(overflow_diag_embed["title"], "📋 Per-Portal Diagnostics (100)")
        overflow_desc = overflow_diag_embed["description"]
        self.assertLessEqual(len(overflow_desc), DISCORD_MAX_DESC_LEN)
        self.assertLessEqual(
            compute_payload_embeds_total_chars(overflow_payload),
            DISCORD_MAX_EMBED_TOTAL,
        )
        self.assertIn("… (+", overflow_desc)
        self.assertIn("more)", overflow_desc)
        self.assertNotIn("```", overflow_desc)
        self.assertNotIn(secret_hook, json.dumps(overflow_payload))

        # Verify comma-separated overflow truncation also uses deterministic "… (+N more)"
        from services.run_reporter import _format_discord_portal_diagnostics

        csv_only = [
            PortalDiagnostic(portal_name=f"HealthyPortal{i:03d}", status=STATUS_OK, http_status=200)
            for i in range(40)
        ]
        clipped_csv = _format_discord_portal_diagnostics(csv_only, max_chars=120)
        self.assertLessEqual(len(clipped_csv), 120)
        self.assertIn("**➖ OK, 0 Matches (40)**", clipped_csv)
        self.assertIn("… (+", clipped_csv)
        self.assertIn("more)", clipped_csv)

    def test_truncate_log_attachment_caps_size_preserves_tail_and_redacts(self):
        self.assertEqual(truncate_log_attachment(""), b"")
        self.assertEqual(truncate_log_attachment("   \n  "), b"")

        secret_url = "https://discord.com/api/webhooks/111/secret-xyz"
        lines = [f"line-{i:04d} 🚀 detail={secret_url}" for i in range(200)]
        raw_log = "\n".join(lines) + "\n"

        capped = truncate_log_attachment(raw_log, max_bytes=1200, extra_secrets=[secret_url])
        self.assertLessEqual(len(capped), 1200)
        decoded = capped.decode("utf-8")
        self.assertIn("truncated", decoded)
        self.assertIn("line-0199", decoded)
        self.assertNotIn("line-0000", decoded)
        self.assertNotIn(secret_url, decoded)
        self.assertIn("[REDACTED]", decoded)

    @patch("services.run_reporter.requests.post")
    def test_send_discord_run_report_attaches_redacted_html_summary(self, mock_post):
        mock_post.return_value = MagicMock(status_code=204, text="")
        webhook = "https://discord.com/api/webhooks/222/secret-abc"
        env = {
            "DISCORD_WEBHOOK_URL": webhook,
            "GMAIL_APP_PASSWORD": "app-password-secret",
            "NOTIFY_EMAIL": "subscriber@example.com",
        }
        report = _make_report(
            run_log=f"Connected with app-password-secret to subscriber@example.com and {webhook}\n"
        )

        with patch.dict(os.environ, env, clear=False):
            ok = send_discord_run_report(report)

        self.assertTrue(ok)
        mock_post.assert_called_once()
        _, kwargs = mock_post.call_args
        self.assertIn("data", kwargs)
        self.assertIn("payload_json", kwargs["data"])
        self.assertIn("files", kwargs)
        filename, file_bytes, content_type = kwargs["files"]["files[0]"]
        self.assertEqual(filename, "run-summary.html")
        self.assertIn("text/html", content_type)
        attached_html = file_bytes.decode("utf-8")
        self.assertIn("<!DOCTYPE html>", attached_html)
        self.assertIn("Full Run Log (redacted)", attached_html)
        self.assertNotIn(webhook, attached_html)
        self.assertNotIn("app-password-secret", attached_html)
        self.assertNotIn("subscriber@example.com", attached_html)
        self.assertIn("[REDACTED]", attached_html)

        # Empty run_log still attaches self-contained run-summary.html without empty log block
        mock_post.reset_mock()
        empty_log_report = _make_report(run_log="")
        with patch.dict(os.environ, env, clear=False):
            ok_empty = send_discord_run_report(empty_log_report)
        self.assertTrue(ok_empty)
        _, empty_kwargs = mock_post.call_args
        self.assertIn("files", empty_kwargs)
        e_filename, e_bytes, _ = empty_kwargs["files"]["files[0]"]
        self.assertEqual(e_filename, "run-summary.html")
        e_html = e_bytes.decode("utf-8")
        self.assertIn("<!DOCTYPE html>", e_html)
        self.assertNotIn("Full Run Log (redacted)", e_html)

    def test_html_summary_escapes_xss_redacts_secrets_and_caps_size(self):
        secret_hook = "https://discord.com/api/webhooks/444/secret-html-hook"
        report = _make_report(
            errors=[
                RunErrorRecord(
                    stage="Bad<script>alert(1)</script>",
                    error_type="RuntimeError",
                    message=f"Boom with {secret_hook}",
                )
            ],
            run_log=("log line " * 50000) + secret_hook,
        )
        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": secret_hook}, clear=False):
            html_out = format_html_run_summary(report, extra_secrets=[secret_hook])
            capped = encode_html_summary_attachment(report, max_bytes=32 * 1024, extra_secrets=[secret_hook])

        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertNotIn(secret_hook, html_out)
        self.assertIn("[REDACTED]", html_out)
        self.assertLessEqual(len(capped), 32 * 1024)

    @patch("services.run_reporter.requests.post")
    def test_send_discord_run_report_missing_url_and_http_failure_never_leak_webhook(
        self, mock_post
    ):
        report = _make_report()
        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": ""}, clear=False), patch(
            "services.run_reporter.DISCORD_WEBHOOK_URL", ""
        ):
            self.assertFalse(send_discord_run_report(report))
        mock_post.assert_not_called()

        webhook = "https://discord.com/api/webhooks/333/top-secret-hook"
        mock_post.side_effect = requests.RequestException(
            f"HTTPSConnectionPoolError on {webhook}: timed out"
        )
        with self.assertLogs("services.run_reporter", level="WARNING") as captured:
            ok = send_discord_run_report(report, webhook_url=webhook)
        self.assertFalse(ok)
        joined_logs = "\n".join(captured.output)
        self.assertNotIn(webhook, joined_logs)
        self.assertIn("[REDACTED]", joined_logs)

        # Non-2xx status handling
        mock_post.side_effect = None
        mock_post.return_value = MagicMock(status_code=500, text=f"Error for {webhook}")
        with self.assertLogs("services.run_reporter", level="WARNING") as captured_500:
            self.assertFalse(send_discord_run_report(report, webhook_url=webhook))
        self.assertNotIn(webhook, "\n".join(captured_500.output))

    def test_resolve_report_mode_and_should_send_matrix(self):
        with patch.dict(os.environ, {"DISCORD_REPORT_MODE": "errors"}, clear=False):
            self.assertEqual(
                resolve_report_mode(None, "DISCORD_REPORT_MODE", REPORT_MODE_ALWAYS),
                REPORT_MODE_ERRORS,
            )
            self.assertEqual(
                resolve_report_mode("never", "DISCORD_REPORT_MODE", REPORT_MODE_ALWAYS),
                REPORT_MODE_NEVER,
            )

        with patch.dict(os.environ, {"DISCORD_REPORT_MODE": "bogus-mode"}, clear=False):
            with self.assertLogs("services.run_reporter", level="WARNING"):
                self.assertEqual(
                    resolve_report_mode(None, "DISCORD_REPORT_MODE", REPORT_MODE_ALWAYS),
                    REPORT_MODE_ALWAYS,
                )

        healthy = _make_report()
        degraded = _make_report(
            portal_diagnostics=[
                PortalDiagnostic(portal_name="X", status=STATUS_BLOCKED, http_status=403)
            ]
        )
        errored = _make_report(
            errors=[RunErrorRecord(stage="Y", error_type="RuntimeError", message="boom")]
        )

        # Normal run
        self.assertTrue(should_send_report(REPORT_MODE_ALWAYS, False, healthy))
        self.assertFalse(should_send_report(REPORT_MODE_ERRORS, False, healthy))
        self.assertTrue(should_send_report(REPORT_MODE_ERRORS, False, degraded))
        self.assertTrue(should_send_report(REPORT_MODE_ERRORS, False, errored))
        self.assertFalse(should_send_report(REPORT_MODE_NEVER, False, errored))

        # Dry-run skips unless explicit_override=True
        self.assertFalse(should_send_report(REPORT_MODE_ALWAYS, True, errored, explicit_override=False))
        self.assertTrue(should_send_report(REPORT_MODE_ALWAYS, True, healthy, explicit_override=True))
        self.assertFalse(should_send_report(REPORT_MODE_ERRORS, True, healthy, explicit_override=True))
        self.assertTrue(should_send_report(REPORT_MODE_ERRORS, True, degraded, explicit_override=True))
        self.assertFalse(should_send_report(REPORT_MODE_NEVER, True, errored, explicit_override=True))


if __name__ == "__main__":
    unittest.main()
