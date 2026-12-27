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
    STATUS_OK,
    STATUS_RATE_LIMITED,
    STATUS_SKIPPED,
    PortalDiagnostic,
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
    encode_html_summary_attachment,
    enforce_discord_limits,
    format_github_step_summary,
    format_html_run_summary,
    resolve_report_mode,
    send_discord_run_report,
    should_send_report,
    truncate_log_attachment,
    write_github_step_summary,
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

        embed = payload["embeds"][0]
        self.assertLessEqual(len(embed.get("description", "")), DISCORD_MAX_DESC_LEN)
        for fld in embed.get("fields", []):
            self.assertLessEqual(len(fld["value"]), DISCORD_MAX_FIELD_VALUE_LEN)
        self.assertLessEqual(compute_embed_total_chars(embed), DISCORD_MAX_EMBED_TOTAL)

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

    def test_github_step_summary_formatting_escaping_and_file_writing(self):
        secret_hook = "https://discord.com/api/webhooks/444/secret-summary-hook"
        report = _make_report(
            trigger="workflow_dispatch",
            mode="normal",
            weekly_ok=False,
            errors=[
                RunErrorRecord(
                    stage="MasScraper",
                    error_type="RuntimeError",
                    message=f"Bad pipe | newline\nand hook {secret_hook}",
                )
            ],
            portal_diagnostics=[
                PortalDiagnostic(
                    portal_name="WSO2",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=8,
                ),
                PortalDiagnostic(
                    portal_name="Virtusa",
                    status=STATUS_BLOCKED,
                    http_status=403,
                    message="Akamai | WAF\nblocked",
                ),
            ],
        )

        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": secret_hook}, clear=False):
            md = format_github_step_summary(report)

        self.assertIn("Error", md)
        self.assertIn("workflow_dispatch / normal", md)
        self.assertIn("14.25s", md)
        self.assertIn("18", md)
        self.assertIn("MasScraper", md)
        self.assertIn("Virtusa", md)
        self.assertIn("| Portal |", md)
        self.assertIn("Akamai \\| WAF blocked", md)
        self.assertNotIn(secret_hook, md)
        self.assertIn("[REDACTED]", md)

        # Unset GITHUB_STEP_SUMMARY skips cleanly
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}, clear=False):
            self.assertFalse(write_github_step_summary(report))

        # Valid file path appends summary
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_file = os.path.join(tmpdir, "step_summary.md")
            with patch.dict(
                os.environ,
                {"GITHUB_STEP_SUMMARY": summary_file, "DISCORD_WEBHOOK_URL": secret_hook},
                clear=False,
            ):
                self.assertTrue(write_github_step_summary(report))
            with open(summary_file, "r", encoding="utf-8") as fh:
                written = fh.read()
            self.assertIn("| Portal |", written)
            self.assertNotIn(secret_hook, written)

            # Directory path triggers OSError -> returns False without raising
            self.assertFalse(write_github_step_summary(report, summary_path=tmpdir))


if __name__ == "__main__":
    unittest.main()
