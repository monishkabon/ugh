import json
import logging
import os
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

from scrapers import http_client
from scrapers.base import (
    HTTP_403_BODY_PREVIEW_LIMIT,
    RUNNER_EGRESS_ENV_VARS,
    STATUS_NETWORK_ERROR,
    BaseScraper,
    classify_403_server,
    log_http_403_diagnostic,
)
from scrapers.hnb import HnbScraper
from scrapers.xpressjobs import XpressJobsScraper

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "scrape.yml"


class _DummyScraper(BaseScraper):
    def scrape(self):
        return []


class _FakeResponse:
    """Minimal offline HTTP response double supporting custom headers, text, content, and raise_for_status."""

    def __init__(
        self,
        status_code: int = 200,
        headers=None,
        text: Optional[str] = "",
        content: Optional[bytes] = None,
        url: str = "https://xpress.jobs/api/jobs/searchJobs?page=1",
        raise_on_text: Optional[Exception] = None,
        on_raise=None,
    ):
        self.status_code = status_code
        self.headers = headers
        self._text = text
        self.content = content
        self.url = url
        self._raise_on_text = raise_on_text
        self._on_raise = on_raise

    @property
    def text(self):
        if self._raise_on_text is not None:
            raise self._raise_on_text
        return self._text

    def raise_for_status(self):
        if self._on_raise is not None:
            self._on_raise()
        if isinstance(self.status_code, int) and self.status_code >= 400:
            raise http_client.HTTPError(
                f"HTTP Error {self.status_code}",
                response=self,
            )


def _extract_workflow_steps(workflow_text: str) -> List[Dict[str, str]]:
    """Stdlib parser extracting step blocks under `steps:` from scrape.yml."""
    lines = workflow_text.splitlines()
    steps: List[Dict[str, str]] = []
    in_steps = False
    current_lines: List[str] = []

    for line in lines:
        if re.match(r"^\s{4}steps:\s*$", line):
            in_steps = True
            continue
        if not in_steps:
            continue
        if re.match(r"^\s{6}- name:\s*", line):
            if current_lines:
                steps.append(_parse_step_block(current_lines))
            current_lines = [line]
        elif current_lines:
            current_lines.append(line)

    if current_lines:
        steps.append(_parse_step_block(current_lines))
    return steps


def _parse_step_block(block_lines: List[str]) -> Dict[str, str]:
    name_match = re.match(r"^\s{6}- name:\s*(.+?)\s*$", block_lines[0])
    step: Dict[str, str] = {
        "name": name_match.group(1) if name_match else "",
        "raw": "\n".join(block_lines),
        "if": "",
        "run": "",
    }
    idx = 1
    while idx < len(block_lines):
        line = block_lines[idx]
        if_match = re.match(r"^\s{8}if:\s*(.+)$", line)
        if if_match:
            step["if"] = if_match.group(1).strip()
            idx += 1
            continue
        if re.match(r"^\s{8}run:\s*\|\s*$", line):
            run_lines: List[str] = []
            idx += 1
            while idx < len(block_lines):
                sub = block_lines[idx]
                if sub == "" or sub.startswith(" " * 10):
                    run_lines.append(sub[10:] if sub.startswith(" " * 10) else "")
                    idx += 1
                else:
                    break
            step["run"] = "\n".join(run_lines) + "\n"
            continue
        single_run = re.match(r"^\s{8}run:\s*(.+)$", line)
        if single_run:
            step["run"] = single_run.group(1).strip()
        idx += 1
    return step


def _run_egress_script_with_stub_curl(
    script: str,
    curl_body: str = "",
    curl_exit_code: int = 0,
) -> Tuple[subprocess.CompletedProcess, Dict[str, str], List[str]]:
    """Execute the extracted workflow shell script offline with a stubbed curl binary."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        stub_curl = tmp / "curl"
        payload_file = tmp / "curl_payload.txt"
        payload_file.write_text(curl_body, encoding="utf-8")

        stub_curl.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env bash
                cat "{payload_file}"
                exit {curl_exit_code}
                """
            ),
            encoding="utf-8",
        )
        stub_curl.chmod(stub_curl.stat().st_mode | stat.S_IXUSR)

        github_env_file = tmp / "github_env.txt"
        github_env_file.touch()

        env = os.environ.copy()
        env["PATH"] = f"{tmp}{os.pathsep}{env.get('PATH', '')}"
        env["GITHUB_ENV"] = str(github_env_file)

        proc = subprocess.run(
            ["bash", "-e"],
            input=script,
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        env_lines = github_env_file.read_text(encoding="utf-8").splitlines()
        exported: Dict[str, str] = {}
        for line in env_lines:
            if "=" in line:
                k, v = line.split("=", 1)
                exported[k] = v
        return proc, exported, env_lines


def _clear_egress_env() -> Dict[str, str]:
    return {env_key: "" for _, env_key in RUNNER_EGRESS_ENV_VARS}


class TestCiEgressWorkflow(unittest.TestCase):
    """Offline validation of the CI runner egress telemetry step in .github/workflows/scrape.yml."""

    def setUp(self):
        self.workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.steps = _extract_workflow_steps(self.workflow_text)

    def _find_step(self, name: str) -> Tuple[int, Dict[str, str]]:
        for idx, step in enumerate(self.steps):
            if step["name"] == name:
                return idx, step
        self.fail(f"Workflow step {name!r} not found in {WORKFLOW_PATH}")

    def test_egress_step_precedes_run_scraper_with_timeouts_and_no_secrets(self):
        egress_idx, egress_step = self._find_step("Log runner egress telemetry")
        run_idx, run_step = self._find_step("Run scraper")

        self.assertEqual(egress_idx + 1, run_idx)
        self.assertIn("python main.py", run_step["run"])
        self.assertEqual(egress_step["if"], "")
        self.assertIn("https://ipinfo.io/json", egress_step["run"])
        self.assertIn("--connect-timeout", egress_step["run"])
        self.assertIn("--max-time", egress_step["run"])
        self.assertNotIn("secrets.", egress_step["raw"])
        for _, env_key in RUNNER_EGRESS_ENV_VARS:
            self.assertIn(env_key, egress_step["run"])

    def test_egress_script_success_exports_allowlisted_fields(self):
        _, egress_step = self._find_step("Log runner egress telemetry")
        payload = json.dumps({
            "ip": "20.115.10.42",
            "city": "Boydton",
            "region": "Virginia",
            "country": "US",
            "org": "AS8075 Microsoft Corporation",
            "readme": "https://ipinfo.io/missingauth",
            "loc": "36.6676,-78.3875",
        })

        proc, exported, env_lines = _run_egress_script_with_stub_curl(
            egress_step["run"], curl_body=payload, curl_exit_code=0
        )

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertNotIn("::warning::", proc.stdout)
        self.assertIn(
            "CI Runner Egress: ip=20.115.10.42 city=Boydton region=Virginia "
            "country=US org=AS8075 Microsoft Corporation",
            proc.stdout,
        )
        self.assertEqual(len(env_lines), 5)
        self.assertEqual(
            exported,
            {
                "RUNNER_EGRESS_IP": "20.115.10.42",
                "RUNNER_EGRESS_CITY": "Boydton",
                "RUNNER_EGRESS_REGION": "Virginia",
                "RUNNER_EGRESS_COUNTRY": "US",
                "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
            },
        )
        self.assertNotIn("readme", proc.stdout)

    def test_egress_script_partial_json_and_newline_sanitization(self):
        _, egress_step = self._find_step("Log runner egress telemetry")
        payload = json.dumps({
            "ip": "52.230.1.9",
            "country": "SG",
            "org": "AS8075 Microsoft\nINJECTED_VAR=evil",
        })

        proc, exported, env_lines = _run_egress_script_with_stub_curl(
            egress_step["run"], curl_body=payload, curl_exit_code=0
        )

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertNotIn("::warning::", proc.stdout)
        self.assertEqual(len(env_lines), 5)
        self.assertNotIn("INJECTED_VAR", exported)
        self.assertEqual(exported["RUNNER_EGRESS_IP"], "52.230.1.9")
        self.assertEqual(exported["RUNNER_EGRESS_COUNTRY"], "SG")
        self.assertEqual(exported["RUNNER_EGRESS_CITY"], "unknown")
        self.assertEqual(exported["RUNNER_EGRESS_REGION"], "unknown")
        self.assertEqual(exported["RUNNER_EGRESS_ORG"], "AS8075 Microsoft INJECTED_VAR=evil")

    def test_egress_script_fails_open_on_timeout_http_error_and_malformed_payloads(self):
        _, egress_step = self._find_step("Log runner egress telemetry")
        cases = [
            ("curl_timeout", "", 28),
            ("curl_http_429", "Too Many Requests", 22),
            ("malformed_html", "<html><body>502 Bad Gateway</body></html>", 0),
            ("non_dict_json", '["not", "an", "object"]', 0),
            ("empty_json_dict", "{}", 0),
        ]
        expected_unknown = {env_key: "unknown" for _, env_key in RUNNER_EGRESS_ENV_VARS}

        for label, body, code in cases:
            with self.subTest(case=label):
                proc, exported, env_lines = _run_egress_script_with_stub_curl(
                    egress_step["run"], curl_body=body, curl_exit_code=code
                )
                self.assertEqual(proc.returncode, 0, msg=f"{label}: {proc.stderr}")
                self.assertIn("::warning::", proc.stdout)
                self.assertIn(
                    "CI Runner Egress: ip=unknown city=unknown region=unknown country=unknown org=unknown",
                    proc.stdout,
                )
                self.assertEqual(len(env_lines), 5)
                self.assertEqual(exported, expected_unknown)


class TestHttp403Diagnostics(unittest.TestCase):
    """Offline unit tests for HTTP 403 diagnostic logging in scrapers/base.py."""

    def test_classify_403_server_variants(self):
        self.assertEqual(classify_403_server("awselb/2.0"), "aws_elb_waf")
        self.assertEqual(classify_403_server("AWSELB/2.0"), "aws_elb_waf")
        self.assertEqual(classify_403_server("nginx/1.18.0 (Ubuntu)"), "origin_nginx")
        self.assertEqual(classify_403_server("NGINX"), "origin_nginx")
        self.assertEqual(classify_403_server("cloudflare"), "other")
        self.assertEqual(classify_403_server("missing"), "other")
        self.assertEqual(classify_403_server(""), "other")
        self.assertEqual(classify_403_server(None), "other")
        self.assertEqual(classify_403_server(403), "other")

    def test_awselb_403_logs_before_raising_http_error(self):
        scraper = _DummyScraper("XpressJobs")
        logged_count_at_raise: List[int] = []

        with patch.dict(os.environ, _clear_egress_env(), clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                resp = _FakeResponse(
                    status_code=403,
                    headers={
                        "Server": "awselb/2.0",
                        "Content-Type": "text/html",
                        "X-Amzn-Requestid": "req-abc-123",
                    },
                    text="<html>\n<head><title>403 Forbidden</title></head>\n<body><h1>403 Forbidden</h1></body>\n</html>",
                    on_raise=lambda: logged_count_at_raise.append(len(cm.output)),
                )
                with self.assertRaises(http_client.HTTPError):
                    scraper.raise_for_status(
                        resp,
                        url="https://xpress.jobs/api/jobs/searchJobs?page=1&keyword=intern",
                    )

        self.assertEqual(logged_count_at_raise, [1])
        self.assertEqual(len(cm.output), 1)
        line = cm.output[0]
        self.assertIn("source=XpressJobs", line)
        self.assertIn("class=aws_elb_waf", line)
        self.assertIn("server=awselb/2.0", line)
        self.assertIn("url=https://xpress.jobs/api/jobs/searchJobs?page=1&keyword=intern", line)
        self.assertIn("egress=unknown", line)
        self.assertIn('"Server": "awselb/2.0"', line)
        self.assertIn('"X-Amzn-Requestid": "req-abc-123"', line)
        self.assertIn("body_truncated=false", line)
        self.assertIn("403 Forbidden", line)
        self.assertNotIn("\n", line)

    def test_curl_cffi_headers_object_serialized_cleanly(self):
        from curl_cffi.requests import Headers as CffiHeaders

        scraper = _DummyScraper("XpressJobs")
        headers = CffiHeaders([
            ("Server", "awselb/2.0"),
            ("Set-Cookie", "sid=secret1"),
            ("Content-Type", "text/html"),
        ])
        resp = _FakeResponse(status_code=403, headers=headers, text="<h1>403 Forbidden</h1>")
        with patch.dict(os.environ, _clear_egress_env(), clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                with self.assertRaises(http_client.HTTPError):
                    scraper.raise_for_status(resp, url="https://xpress.jobs/api/jobs/searchJobs")

        line = cm.output[0]
        self.assertIn("class=aws_elb_waf", line)
        self.assertIn("server=awselb/2.0", line)
        self.assertIn("[REDACTED]", line)
        self.assertNotIn("secret1", line)

    def test_nginx_403_logs_origin_classification_and_raises(self):
        scraper = _DummyScraper("HNB")
        resp = _FakeResponse(
            status_code=403,
            headers={"server": "nginx/1.18.0 (Ubuntu)", "Content-Type": "text/html"},
            text="<html><body><center><h1>403 Forbidden</h1></center><hr><center>nginx/1.18.0 (Ubuntu)</center></body></html>",
        )
        egress_env = {
            "RUNNER_EGRESS_IP": "20.1.2.3",
            "RUNNER_EGRESS_COUNTRY": "US",
            "RUNNER_EGRESS_REGION": "Virginia",
            "RUNNER_EGRESS_CITY": "Boydton",
            "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
        }
        with patch.dict(os.environ, egress_env, clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                with self.assertRaises(http_client.HTTPError):
                    scraper.raise_for_status(
                        resp,
                        url="https://xpress.jobs/api/jobs/organizationJobs?page=1&organizationId=1379",
                    )

        line = cm.output[0]
        self.assertIn("source=HNB", line)
        self.assertIn("class=origin_nginx", line)
        self.assertIn("server=nginx/1.18.0 (Ubuntu)", line)
        self.assertIn(
            "egress=ip=20.1.2.3 country=US region=Virginia city=Boydton org=AS8075 Microsoft Corporation",
            line,
        )
        self.assertIn('"server": "nginx/1.18.0 (Ubuntu)"', line)
        self.assertIn("body_preview=<html><body><center><h1>403 Forbidden</h1>", line)

    def test_missing_server_and_oversized_body_truncates_strictly_at_300_chars(self):
        scraper = _DummyScraper("XpressJobs")
        large_html = "<html><body>\n" + ("AccessDeniedBlock " * 200) + "\n</body></html>"
        self.assertGreater(len(large_html), 2048)

        resp = _FakeResponse(
            status_code=403,
            headers={"Content-Type": "text/html"},
            text=large_html,
        )
        with patch.dict(os.environ, _clear_egress_env(), clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                with self.assertRaises(http_client.HTTPError):
                    scraper.raise_for_status(resp, url="https://xpress.jobs/api/jobs/searchJobs")

        line = cm.output[0]
        self.assertIn("class=other", line)
        self.assertIn("server=missing", line)
        self.assertIn("body_truncated=true", line)
        self.assertNotIn("\n", line)

        preview = line.split("body_preview=", 1)[1]
        self.assertEqual(len(preview), HTTP_403_BODY_PREVIEW_LIMIT)
        self.assertLessEqual(len(preview), 300)

    def test_resilient_handling_of_empty_binary_and_malformed_responses(self):
        scraper = _DummyScraper("ResilienceTest")

        # 1. Empty string body
        empty_resp = _FakeResponse(status_code=403, headers={}, text="")
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            msg = log_http_403_diagnostic("ResilienceTest", empty_resp, url="https://example.com", target_logger=scraper.logger)
        self.assertIsNotNone(msg)
        self.assertIn("body_len=0 | body_truncated=false | body_preview=<empty>", cm.output[0])

        # 2. MagicMock with unset text/content must not leak repr(MagicMock)
        mock_resp = MagicMock(status_code=403, headers={"Server": "awselb/2.0"})
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            log_http_403_diagnostic("ResilienceTest", mock_resp, url="https://example.com", target_logger=scraper.logger)
        self.assertIn("body_preview=<empty>", cm.output[0])
        self.assertNotIn("MagicMock", cm.output[0])

        # 3. Binary / invalid UTF-8 bytes when .text raises UnicodeDecodeError
        bin_resp = _FakeResponse(
            status_code=403,
            headers={"Server": "   "},
            content=b"\xff\xfe\x00\x01Forbidden\x07Payload",
            raise_on_text=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        )
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            log_http_403_diagnostic("ResilienceTest", bin_resp, url="https://example.com", target_logger=scraper.logger)
        self.assertIn("server=missing", cm.output[0])
        self.assertIn("class=other", cm.output[0])
        self.assertIn("\\x00\\x01Forbidden\\x07Payload", cm.output[0])

        # 4. Malformed / unexpected header types and broken items()
        class _BrokenHeaders:
            def items(self):
                raise RuntimeError("boom")

        for bad_headers in (None, 12345, "not-a-mapping", _BrokenHeaders()):
            with self.subTest(bad_headers=type(bad_headers).__name__):
                bad_resp = _FakeResponse(status_code=403, headers=bad_headers, text="denied")
                with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                    with self.assertRaises(http_client.HTTPError):
                        scraper.raise_for_status(bad_resp, url="https://example.com")
                self.assertIn("server=missing", cm.output[0])
                self.assertIn("body_preview=denied", cm.output[0])

    def test_redacts_sensitive_headers_query_params_userinfo_and_env_secrets(self):
        scraper = _DummyScraper("SecurityTest")
        straddling_secret = "ULTRA_SECRET_TOKEN_987654321"
        body_with_boundary_secret = ("A" * 290) + straddling_secret + ("B" * 100)

        headers_with_dups = [
            ("Server", "awselb/2.0"),
            ("Authorization", "Bearer top-secret-jwt"),
            ("Proxy-Authorization", "Basic dXNlcjpwYXNz"),
            ("Cookie", "sid=abc123"),
            ("Set-Cookie", "session=s1; HttpOnly"),
            ("Set-Cookie", "csrf=c2; Secure"),
            ("X-Api-Key", "api-key-val"),
            ("X-Auth-Token", "auth-tok-val"),
            ("X-Amz-Security-Token", "amz-sec-tok"),
            ("X-Custom", "v1"),
            ("X-Custom", "v2"),
        ]
        resp = _FakeResponse(
            status_code=403,
            headers=headers_with_dups,
            text=body_with_boundary_secret,
        )
        dirty_url = (
            "https://proxyuser:proxypass@xpress.jobs/api/jobs/searchJobs"
            "?page=1&keyword=intern&token=secret-tok&api_key=mykey123&password=pw1&email=u@example.com&organizationId=1379"
        )

        with patch.dict(
            os.environ,
            {
                **_clear_egress_env(),
                "GMAIL_APP_PASSWORD": straddling_secret,
            },
            clear=False,
        ):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                log_http_403_diagnostic("SecurityTest", resp, url=dirty_url, target_logger=scraper.logger)

        line = cm.output[0]
        # Sensitive values must never appear
        for leaked in (
            "proxyuser",
            "proxypass",
            "secret-tok",
            "mykey123",
            "pw1",
            "u@example.com",
            "top-secret-jwt",
            "dXNlcjpwYXNz",
            "sid=abc123",
            "session=s1",
            "csrf=c2",
            "api-key-val",
            "auth-tok-val",
            "amz-sec-tok",
            "ULTRA_SECRET",
            straddling_secret,
        ):
            self.assertNotIn(leaked, line)

        # Benign debugging parameters & headers stay visible
        self.assertIn("page=1", line)
        self.assertIn("keyword=intern", line)
        self.assertIn("organizationId=1379", line)
        self.assertIn("token=[REDACTED]", line)
        self.assertIn("api_key=[REDACTED]", line)
        self.assertIn("[REDACTED]@xpress.jobs", line)
        self.assertIn('"Set-Cookie": ["[REDACTED]", "[REDACTED]"]', line)
        self.assertIn('"X-Custom": ["v1", "v2"]', line)

        preview = line.split("body_preview=", 1)[1]
        self.assertLessEqual(len(preview), HTTP_403_BODY_PREVIEW_LIMIT)
        self.assertIn("[REDACTED]", preview)

    def test_non_403_statuses_do_not_emit_403_diagnostic_log(self):
        scraper = _DummyScraper("QuietTest")

        for status in (200, 404, 500):
            with self.subTest(status=status):
                resp = _FakeResponse(
                    status_code=status,
                    headers={"Server": "awselb/2.0"},
                    text="status body",
                )
                with self.assertNoLogs(scraper.logger.name, level="WARNING"):
                    result = log_http_403_diagnostic(
                        "QuietTest", resp, url="https://xpress.jobs/api", target_logger=scraper.logger
                    )
                    self.assertIsNone(result)
                    if status >= 400:
                        with self.assertRaises(http_client.HTTPError):
                            scraper.raise_for_status(resp, url="https://xpress.jobs/api")
                    else:
                        scraper.raise_for_status(resp, url="https://xpress.jobs/api")


class TestScraper403Integration(unittest.TestCase):
    """Offline integration tests verifying XpressJobsScraper and HnbScraper trigger 403 diagnostics."""

    @patch("scrapers.http_client.get")
    def test_xpressjobs_primary_api_403_logs_diagnostic_and_preserves_error_semantics(self, mock_get):
        resp_403 = _FakeResponse(
            status_code=403,
            headers={"Server": "awselb/2.0", "Content-Type": "text/html"},
            text="<html><head><title>403 Forbidden</title></head><body><h1>403 Forbidden</h1></body></html>",
        )
        mock_get.return_value = resp_403

        scraper = XpressJobsScraper(max_recent_pages=1)
        with patch.dict(os.environ, {"RUNNER_EGRESS_COUNTRY": "US", "RUNNER_EGRESS_IP": "20.1.1.1"}, clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, STATUS_NETWORK_ERROR)
        self.assertEqual(scraper.last_diagnostic.http_status, 403)
        diag_lines = [m for m in cm.output if "HTTP 403 diagnostic" in m]
        self.assertGreaterEqual(len(diag_lines), 1)
        self.assertIn("source=XpressJobs", diag_lines[0])
        self.assertIn("class=aws_elb_waf", diag_lines[0])
        self.assertIn("server=awselb/2.0", diag_lines[0])
        self.assertIn("country=US", diag_lines[0])

    @patch("scrapers.http_client.get")
    def test_xpressjobs_detail_fetch_403_logs_diagnostic_and_returns_empty_without_raising(self, mock_get):
        search_resp = MagicMock(status_code=200)
        search_resp.json.return_value = [
            {
                "jobId": 777,
                "jobTitle": "Associate Software Engineer",
                "organizationName": "CloudCo",
            }
        ]
        empty_search = MagicMock(status_code=200)
        empty_search.json.return_value = []
        detail_403 = _FakeResponse(
            status_code=403,
            headers={"Server": "nginx/1.18.0 (Ubuntu)", "Content-Type": "text/html"},
            text="<html><body>403 Forbidden by nginx</body></html>",
        )

        def fake_get(url, *args, **kwargs):
            if "jobs/view/777" in url:
                return detail_403
            if "page=1&pageSize=100&sortBy" in url:
                return search_resp
            return empty_search

        mock_get.side_effect = fake_get
        scraper = XpressJobsScraper(max_recent_pages=1)
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            jobs = scraper.scrape()

        # Detail fetch returned "" on 403 without raising; title-level early-career fallback stays intact
        self.assertEqual(len(jobs), 1)
        self.assertEqual(scraper._last_detail_http_status, 403)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_used, 1)
        diag_lines = [m for m in cm.output if "HTTP 403 diagnostic" in m]
        self.assertEqual(len(diag_lines), 1)
        self.assertIn("source=XpressJobs", diag_lines[0])
        self.assertIn("class=origin_nginx", diag_lines[0])
        self.assertIn("server=nginx/1.18.0 (Ubuntu)", diag_lines[0])
        self.assertIn("jobs/view/777", diag_lines[0])

    @patch("scrapers.http_client.get")
    def test_hnb_primary_api_403_logs_diagnostic_and_preserves_error_semantics(self, mock_get):
        resp_403 = _FakeResponse(
            status_code=403,
            headers={"Server": "awselb/2.0", "Content-Type": "text/html"},
            text="<html><body>403 Forbidden</body></html>",
        )
        mock_get.return_value = resp_403

        scraper = HnbScraper(max_pages=2)
        with patch.dict(os.environ, {"RUNNER_EGRESS_COUNTRY": "IE", "RUNNER_EGRESS_IP": "52.1.2.3"}, clear=False):
            with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
                jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        self.assertEqual(scraper.last_diagnostic.status, STATUS_NETWORK_ERROR)
        self.assertEqual(scraper.last_diagnostic.http_status, 403)
        diag_lines = [m for m in cm.output if "HTTP 403 diagnostic" in m]
        self.assertEqual(len(diag_lines), 1)
        self.assertIn("source=HNB", diag_lines[0])
        self.assertIn("class=aws_elb_waf", diag_lines[0])
        self.assertIn("server=awselb/2.0", diag_lines[0])
        self.assertIn("country=IE", diag_lines[0])

    @patch("scrapers.http_client.get")
    def test_hnb_detail_fetch_403_direct_and_exception_paths_log_once(self, mock_get):
        org_resp = MagicMock(status_code=200)
        org_resp.json.return_value = {
            "jobs": [
                {
                    "jobId": 9001,
                    "jobTitle": "Junior Software Engineer",
                    "organizationName": "Hatton National Bank PLC",
                    "overview": "Please refer to the job advert for further information.",
                },
                {
                    "jobId": 9002,
                    "jobTitle": "Associate QA Engineer",
                    "organizationName": "Hatton National Bank PLC",
                    "overview": "Please refer to the job advert for further information.",
                },
            ]
        }
        detail_direct_403 = _FakeResponse(
            status_code=403,
            headers={"Server": "nginx/1.18.0 (Ubuntu)"},
            text="direct 403 body",
        )
        detail_exc_resp = _FakeResponse(
            status_code=403,
            headers={"Server": "awselb/2.0"},
            text="exception 403 body",
        )

        def fake_get(url, *args, **kwargs):
            if "organizationJobs" in url:
                return org_resp
            if "9001" in url:
                return detail_direct_403
            raise http_client.HTTPError("403 Forbidden", response=detail_exc_resp)

        mock_get.side_effect = fake_get
        scraper = HnbScraper(max_pages=1)
        with self.assertLogs(scraper.logger.name, level="WARNING") as cm:
            jobs = scraper.scrape()

        # Both detail fetches returned "" without crashing HnbScraper; each logged HTTP 403 diagnostic once
        self.assertEqual(len(jobs), 2)
        self.assertEqual(scraper.last_diagnostic.detail_fetches_used, 2)
        diag_lines = [m for m in cm.output if "HTTP 403 diagnostic" in m]
        self.assertEqual(len(diag_lines), 2)
        self.assertIn("class=origin_nginx", diag_lines[0])
        self.assertIn("direct 403 body", diag_lines[0])
        self.assertIn("class=aws_elb_waf", diag_lines[1])
        self.assertIn("exception 403 body", diag_lines[1])

    @patch("scrapers.http_client.get")
    def test_xpressjobs_and_hnb_200_responses_emit_no_403_diagnostics(self, mock_get):
        xp_resp = MagicMock(status_code=200)
        xp_resp.json.return_value = []
        mock_get.return_value = xp_resp
        xp = XpressJobsScraper(max_recent_pages=1)
        with self.assertNoLogs(xp.logger.name, level="WARNING"):
            xp.scrape()

        hnb_resp = MagicMock(status_code=200)
        hnb_resp.json.return_value = {"jobs": []}
        mock_get.return_value = hnb_resp
        hnb = HnbScraper(max_pages=1)
        with self.assertNoLogs(hnb.logger.name, level="WARNING"):
            hnb.scrape()


class TestTriageCorrelation(unittest.TestCase):
    """Verify emitted log format cleanly separates AWS WAF/ELB, origin Nginx, and geo-blocking causes."""

    CONTRACT_RE = re.compile(
        r"^HTTP 403 diagnostic \| source=.+ \| class=(aws_elb_waf|origin_nginx|other) \| "
        r"server=.+ \| url=.+ \| egress=.+ \| headers=.+ \| body_len=\d+ \| "
        r"body_truncated=(true|false) \| body_preview=.+$"
    )

    def test_three_root_cause_signatures_are_unambiguously_distinguishable(self):
        test_logger = logging.getLogger("tests.triage")

        # Path 1: AWS WAF / ELB
        aws_resp = _FakeResponse(
            status_code=403,
            headers={"Server": "awselb/2.0", "Content-Type": "text/html"},
            text="<html><head><title>403 Forbidden</title></head><body><h1>403 Forbidden</h1></body></html>",
        )
        with patch.dict(
            os.environ,
            {
                "RUNNER_EGRESS_IP": "20.10.0.1",
                "RUNNER_EGRESS_COUNTRY": "US",
                "RUNNER_EGRESS_REGION": "Virginia",
                "RUNNER_EGRESS_CITY": "Boydton",
                "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
            },
            clear=False,
        ):
            with self.assertLogs(test_logger.name, level="WARNING"):
                aws_msg = log_http_403_diagnostic(
                    "XpressJobs", aws_resp, url="https://xpress.jobs/api/jobs/searchJobs", target_logger=test_logger
                )

        # Path 2: Origin Nginx
        nginx_resp = _FakeResponse(
            status_code=403,
            headers={"Server": "nginx/1.18.0 (Ubuntu)", "Content-Type": "text/html"},
            text="<html><body><h1>403 Forbidden</h1><hr>nginx/1.18.0 (Ubuntu)</body></html>",
        )
        with patch.dict(
            os.environ,
            {
                "RUNNER_EGRESS_IP": "20.10.0.1",
                "RUNNER_EGRESS_COUNTRY": "US",
                "RUNNER_EGRESS_REGION": "Virginia",
                "RUNNER_EGRESS_CITY": "Boydton",
                "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
            },
            clear=False,
        ):
            with self.assertLogs(test_logger.name, level="WARNING"):
                nginx_msg = log_http_403_diagnostic(
                    "HNB", nginx_resp, url="https://xpress.jobs/api/jobs/organizationJobs", target_logger=test_logger
                )

        # Path 3: Geo-block comparison across two runner egress regions
        geo_resp = _FakeResponse(
            status_code=403,
            headers={"Server": "nginx/1.18.0 (Ubuntu)"},
            text="Region restricted",
        )
        with patch.dict(
            os.environ,
            {
                "RUNNER_EGRESS_IP": "40.74.1.2",
                "RUNNER_EGRESS_COUNTRY": "NL",
                "RUNNER_EGRESS_REGION": "North Holland",
                "RUNNER_EGRESS_CITY": "Amsterdam",
                "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
            },
            clear=False,
        ):
            with self.assertLogs(test_logger.name, level="WARNING"):
                geo_nl_msg = log_http_403_diagnostic(
                    "XpressJobs", geo_resp, url="https://xpress.jobs/api/jobs/searchJobs", target_logger=test_logger
                )

        for msg in (aws_msg, nginx_msg, geo_nl_msg):
            self.assertIsNotNone(msg)
            self.assertNotIn("\n", msg)
            self.assertRegex(msg, self.CONTRACT_RE)

        self.assertIn("class=aws_elb_waf | server=awselb/2.0", aws_msg)
        self.assertIn("class=origin_nginx | server=nginx/1.18.0 (Ubuntu)", nginx_msg)
        self.assertIn("egress=ip=20.10.0.1 country=US region=Virginia city=Boydton", nginx_msg)
        self.assertIn("egress=ip=40.74.1.2 country=NL region=North Holland city=Amsterdam", geo_nl_msg)


if __name__ == "__main__":
    unittest.main()
