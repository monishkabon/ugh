"""Comprehensive offline unit tests for TopJobs mitigation, unified diagnostics, and multi-channel reporting."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import textwrap
from typing import Dict, List, Optional, Tuple
import unittest
from unittest.mock import MagicMock, patch

from curl_cffi.const import CurlIpResolve, CurlOpt

from scrapers import http_client
from scrapers.base import (
    ALL_BLOCKER_CLASSES,
    BLOCKER_AWS_ELB_WAF,
    BLOCKER_CLOUDFLARE_CHALLENGE,
    BLOCKER_CLOUDFLARE_WAF,
    BLOCKER_CONNECT_TIMEOUT,
    BLOCKER_CONNECTION_ERROR,
    BLOCKER_DNS_ERROR,
    BLOCKER_HTTP_4XX,
    BLOCKER_HTTP_5XX,
    BLOCKER_ORIGIN_NGINX,
    BLOCKER_OTHER,
    BLOCKER_RATE_LIMIT,
    BLOCKER_READ_TIMEOUT,
    BLOCKER_TLS_ERROR,
    IPV4_CURL_OPTIONS,
    STATUS_BLOCKED,
    STATUS_EMPTY_CONFIRMED,
    STATUS_NETWORK_ERROR,
    STATUS_OK,
    STATUS_RATE_LIMITED,
    STATUS_SKIPPED,
    ErrorDiagnostic,
    PortalDiagnostic,
    build_error_diagnostic,
    classify_blocker,
    mask_ip_address,
    strip_libcurl_boilerplate,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "scrape.yml"


class FakeHttpResponse:
    """Offline HTTP response double supporting headers, text, raw bytes, JSON, and raise_for_status."""

    def __init__(
        self,
        status_code: int = 200,
        headers=None,
        text: Optional[str] = "",
        content: Optional[bytes] = None,
        url: str = "https://example.com/api",
        json_data=None,
        raise_on_text: Optional[Exception] = None,
        http_error_message: Optional[str] = None,
    ):
        self.status_code = status_code
        self.headers = headers if headers is not None else {}
        self._text = text
        self.content = content
        self.url = url
        self._json_data = json_data
        self._raise_on_text = raise_on_text
        self._http_error_message = http_error_message

    @property
    def text(self):
        if self._raise_on_text is not None:
            raise self._raise_on_text
        return self._text

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self._text or "{}")

    def raise_for_status(self):
        if isinstance(self.status_code, int) and self.status_code >= 400:
            msg = (
                self._http_error_message
                if self._http_error_message is not None
                else f"HTTP Error {self.status_code}:"
            )
            raise http_client.HTTPError(msg, response=self)


def extract_workflow_steps(workflow_text: str) -> List[Dict[str, str]]:
    """Stdlib parser extracting step blocks under `steps:` from scrape.yml."""
    lines = workflow_text.splitlines()
    steps: List[Dict[str, str]] = []
    in_steps = False
    current_lines: List[str] = []

    def _parse(block_lines: List[str]) -> Dict[str, str]:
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

    for line in lines:
        if re.match(r"^\s{4}steps:\s*$", line):
            in_steps = True
            continue
        if not in_steps:
            continue
        if re.match(r"^\s{6}- name:\s*", line):
            if current_lines:
                steps.append(_parse(current_lines))
            current_lines = [line]
        elif current_lines:
            current_lines.append(line)

    if current_lines:
        steps.append(_parse(current_lines))
    return steps


def run_probe_script_with_stub_curl(
    script: str,
    v4_out: str,
    v4_exit: int,
    v6_out: str,
    v6_exit: int,
) -> Tuple[subprocess.CompletedProcess, Dict[str, str]]:
    """Execute the TopJobs connectivity probe shell step offline with a stubbed curl."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        stub_curl = tmp / "curl"
        stub_curl.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env bash
                for arg in "$@"; do
                  if [ "$arg" = "-4" ]; then
                    printf '%s' "{v4_out}"
                    exit {v4_exit}
                  fi
                  if [ "$arg" = "-6" ]; then
                    printf '%s' "{v6_out}"
                    exit {v6_exit}
                  fi
                done
                exit 2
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
        exported: Dict[str, str] = {}
        for line in github_env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                exported[k] = v
        return proc, exported


class TestTopJobsMitigationAndProbe(unittest.TestCase):
    """US1: Verify TopJobs IPv4 enforcement, split timeouts, connect-timeout diagnostics, and CI probe."""

    @patch("scrapers.http_client.get")
    def test_topjobs_listing_and_detail_enforce_ipv4_and_split_timeouts(self, mock_get):
        from scrapers.topjobs import TopJobsScraper

        listing_html = (
            "<html><body><table>"
            "<tr onclick=\"createAlert('1','AC1','JC1','EC1','x')\">"
            "<td><h1>TechCo</h1><h2>Associate Software Engineer</h2></td></tr>"
            "</table></body></html>"
        )
        detail_html = "<html><body><main><p>0-1 years experience required.</p></main></body></html>"

        def fake_get(url, *args, **kwargs):
            if "FA=SDQ" in url:
                return FakeHttpResponse(status_code=200, text=listing_html, url=url)
            if "FA=HNS" in url:
                return FakeHttpResponse(status_code=200, text="<table></table>", url=url)
            return FakeHttpResponse(status_code=200, text=detail_html, url=url)

        mock_get.side_effect = fake_get
        scraper = TopJobsScraper(enable_itt=False, connect_timeout=8, read_timeout=18)
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 1)
        self.assertEqual(mock_get.call_count, 3)

        listing_calls = [c for c in mock_get.call_args_list if "FA=" in c.args[0]]
        detail_calls = [c for c in mock_get.call_args_list if "JobAdvertismentServlet" in c.args[0]]
        self.assertEqual(len(listing_calls), 2)
        self.assertEqual(len(detail_calls), 1)

        for call in listing_calls:
            self.assertEqual(call.kwargs["curl_options"], {CurlOpt.IPRESOLVE: int(CurlIpResolve.V4)})
            self.assertEqual(call.kwargs["timeout"], (8, 18))

        self.assertEqual(detail_calls[0].kwargs["curl_options"], IPV4_CURL_OPTIONS)
        self.assertEqual(detail_calls[0].kwargs["timeout"], (8, 15))

    @patch("scrapers.http_client.get")
    def test_topjobs_connect_timeout_classifies_accurately_and_strips_help_url(self, mock_get):
        from scrapers.topjobs import TopJobsScraper

        mock_get.side_effect = http_client.ConnectTimeout(
            "Failed to perform, curl: (28) Connection timed out after 10002 milliseconds. "
            "See https://curl.se/libcurl/c/libcurl-errors.html first for more details."
        )

        scraper = TopJobsScraper(enable_itt=False)
        jobs = scraper.scrape()

        self.assertEqual(jobs, [])
        diag = scraper.last_diagnostic
        self.assertEqual(diag.status, STATUS_NETWORK_ERROR)
        self.assertIsNotNone(diag.error_diagnostic)
        ed = diag.error_diagnostic
        self.assertEqual(ed.blocker_class, BLOCKER_CONNECT_TIMEOUT)
        self.assertEqual(ed.ip_family, "ipv4")
        self.assertEqual(ed.transport, "curl_cffi")
        self.assertIsNotNone(ed.elapsed_ms)
        self.assertGreaterEqual(ed.elapsed_ms, 0)
        self.assertIn("www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp", ed.endpoint)
        self.assertNotIn("curl.se/libcurl", ed.raw_error)
        self.assertNotIn("curl.se/libcurl", ed.summary)
        self.assertNotIn("curl.se/libcurl", diag.message)
        self.assertIn("blocker=connect_timeout", diag.format_line())
        self.assertIn("ip_family=ipv4", diag.format_line())

    def test_ci_topjobs_probe_step_placement_and_stubbed_outcomes(self):
        steps = extract_workflow_steps(WORKFLOW_PATH.read_text(encoding="utf-8"))
        names = [s["name"] for s in steps]
        probe_idx = names.index("Probe TopJobs IPv4/IPv6 connectivity")
        egress_idx = names.index("Log runner egress telemetry")
        run_idx = names.index("Run scraper")

        self.assertLess(probe_idx, egress_idx)
        self.assertEqual(egress_idx + 1, run_idx)
        probe_step = steps[probe_idx]
        self.assertEqual(probe_step["if"], "")
        self.assertNotIn("secrets.", probe_step["raw"])
        self.assertIn("curl -4", probe_step["run"])
        self.assertIn("curl -6", probe_step["run"])
        self.assertIn("--connect-timeout", probe_step["run"])
        self.assertIn("--max-time", probe_step["run"])

        cases = [
            (
                "both_ok",
                ("200|122.255.1.10|0.180", 0, "200|2400:1a::1|0.220", 0),
                {
                    "TOPJOBS_PROBE_V4_EXIT": "0",
                    "TOPJOBS_PROBE_V4_HTTP": "200",
                    "TOPJOBS_PROBE_V4_IP": "122.255.1.10",
                    "TOPJOBS_PROBE_V4_CONNECT_S": "0.180",
                    "TOPJOBS_PROBE_V6_EXIT": "0",
                    "TOPJOBS_PROBE_V6_HTTP": "200",
                    "TOPJOBS_PROBE_V6_IP": "2400:1a::1",
                    "TOPJOBS_PROBE_V6_CONNECT_S": "0.220",
                },
            ),
            (
                "ipv4_ok_ipv6_timeout",
                ("200|122.255.1.10|0.210", 0, "000||6.001", 28),
                {
                    "TOPJOBS_PROBE_V4_EXIT": "0",
                    "TOPJOBS_PROBE_V4_HTTP": "200",
                    "TOPJOBS_PROBE_V4_IP": "122.255.1.10",
                    "TOPJOBS_PROBE_V4_CONNECT_S": "0.210",
                    "TOPJOBS_PROBE_V6_EXIT": "28",
                    "TOPJOBS_PROBE_V6_HTTP": "000",
                    "TOPJOBS_PROBE_V6_IP": "unknown",
                    "TOPJOBS_PROBE_V6_CONNECT_S": "6.001",
                },
            ),
            (
                "both_fail",
                ("000||6.002", 28, "", 7),
                {
                    "TOPJOBS_PROBE_V4_EXIT": "28",
                    "TOPJOBS_PROBE_V4_HTTP": "000",
                    "TOPJOBS_PROBE_V4_IP": "unknown",
                    "TOPJOBS_PROBE_V4_CONNECT_S": "6.002",
                    "TOPJOBS_PROBE_V6_EXIT": "7",
                    "TOPJOBS_PROBE_V6_HTTP": "000",
                    "TOPJOBS_PROBE_V6_IP": "unknown",
                    "TOPJOBS_PROBE_V6_CONNECT_S": "unknown",
                },
            ),
        ]

        for label, args, expected in cases:
            with self.subTest(case=label):
                proc, exported = run_probe_script_with_stub_curl(probe_step["run"], *args)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertIn("TopJobs Probe IPv4:", proc.stdout)
                self.assertIn("TopJobs Probe IPv6:", proc.stdout)
                self.assertEqual(exported, expected)


class TestUnifiedErrorDiagnostics(unittest.TestCase):
    """US2: Verify deterministic 13-tag classification, blank error reconstruction, redaction, and scraper wiring."""

    def test_all_13_blocker_classes_classified_deterministically(self):
        seen = set()

        # 1. cloudflare_challenge (header)
        c1 = classify_blocker(
            http_status=429,
            headers={"Server": "cloudflare", "Cf-Mitigated": "challenge", "CF-RAY": "abc-SIN"},
            body_text="<html><body>Challenge</body></html>",
        )
        self.assertEqual(c1, BLOCKER_CLOUDFLARE_CHALLENGE)
        seen.add(c1)

        # 1b. cloudflare_challenge (interstitial body on 403 without cf-mitigated header)
        c1b = classify_blocker(
            http_status=403,
            headers={"Server": "cloudflare"},
            body_text="<html><head><title>Just a moment...</title></head><body>Checking your browser before accessing</body></html>",
        )
        self.assertEqual(c1b, BLOCKER_CLOUDFLARE_CHALLENGE)

        # 2. cloudflare_waf (403 with cloudflare server, no challenge markers)
        c2 = classify_blocker(
            http_status=403,
            headers={"Server": "cloudflare", "CF-RAY": "999-SIN"},
            body_text="<html><body><h1>Sorry, you have been blocked</h1><p>Cloudflare Ray ID: 999</p></body></html>",
        )
        self.assertEqual(c2, BLOCKER_CLOUDFLARE_WAF)
        seen.add(c2)

        # 3. aws_elb_waf (server awselb AND x-amzn-errortype)
        c3 = classify_blocker(http_status=403, headers={"Server": "awselb/2.0"})
        c3b = classify_blocker(http_status=403, headers={"x-amzn-errortype": "AccessDeniedException"})
        self.assertEqual(c3, BLOCKER_AWS_ELB_WAF)
        self.assertEqual(c3b, BLOCKER_AWS_ELB_WAF)
        seen.add(c3)

        # 4. origin_nginx
        c4 = classify_blocker(http_status=403, headers={"Server": "nginx/1.18.0 (Ubuntu)"})
        self.assertEqual(c4, BLOCKER_ORIGIN_NGINX)
        seen.add(c4)

        # 5. rate_limit (plain 429 with Retry-After)
        c5 = classify_blocker(http_status=429, headers={"Retry-After": "60", "Server": "envoy"})
        self.assertEqual(c5, BLOCKER_RATE_LIMIT)
        seen.add(c5)

        # 6. http_4xx
        c6 = classify_blocker(http_status=404, headers={"Server": "nginx"})
        self.assertEqual(c6, BLOCKER_HTTP_4XX)
        seen.add(c6)

        # 7. http_5xx
        c7 = classify_blocker(http_status=503, headers={"Server": "nginx"})
        self.assertEqual(c7, BLOCKER_HTTP_5XX)
        seen.add(c7)

        # 8. connect_timeout
        c8 = classify_blocker(
            exc=http_client.ConnectTimeout("curl: (28) Connection timed out after 10000 ms")
        )
        self.assertEqual(c8, BLOCKER_CONNECT_TIMEOUT)
        seen.add(c8)

        # 9. read_timeout
        c9 = classify_blocker(
            exc=http_client.RequestException("curl: (28) Operation timed out after 20000 milliseconds")
        )
        self.assertEqual(c9, BLOCKER_READ_TIMEOUT)
        seen.add(c9)

        # 10. dns_error
        c10 = classify_blocker(
            exc=http_client.RequestException("curl: (6) Could not resolve host: invalid.example")
        )
        self.assertEqual(c10, BLOCKER_DNS_ERROR)
        seen.add(c10)

        # 11. tls_error
        c11 = classify_blocker(
            exc=http_client.RequestException("curl: (35) SSL connect error: TLS handshake failed")
        )
        self.assertEqual(c11, BLOCKER_TLS_ERROR)
        seen.add(c11)

        # 12. connection_error
        c12 = classify_blocker(
            exc=http_client.RequestException("curl: (7) Failed to connect to host port 443: Connection refused")
        )
        self.assertEqual(c12, BLOCKER_CONNECTION_ERROR)
        seen.add(c12)

        # 13. other
        c13 = classify_blocker(exc=ValueError("Unexpected JSON schema"))
        self.assertEqual(c13, BLOCKER_OTHER)
        seen.add(c13)

        from scrapers.base import EGRESS_BLOCKER_CLASSES

        self.assertEqual(seen, ALL_BLOCKER_CLASSES - EGRESS_BLOCKER_CLASSES)

    def test_blank_curl_cffi_403_reconstructs_summary_and_strips_html_scripts(self):
        resp = FakeHttpResponse(
            status_code=403,
            headers={
                "Server": "awselb/2.0",
                "Content-Type": "text/html",
                "X-Cache": "Error from cloudfront",
                "Set-Cookie": "session=secret-cookie-val",
                "Authorization": "Bearer secret-jwt",
                "Location": "https://xpress.jobs/login?token=locsecret&next=home",
            },
            text=(
                "<html><head><style>body{color:red;}</style>"
                "<script>var secret='ignore-me'; console.log(1);</script>"
                "<title>403 Forbidden</title></head>"
                "<body><h1>403 Forbidden</h1><p>Request blocked by ALB WAF.</p></body></html>"
            ),
            url="https://user:pw@xpress.jobs/api/jobs/organizationJobs?page=1&token=abc123&api_key=k999",
            http_error_message="HTTP Error 403:",
        )
        exc = http_client.HTTPError("HTTP Error 403:", response=resp)

        diag = build_error_diagnostic(
            portal_name="HNB",
            error_category=STATUS_NETWORK_ERROR,
            response=resp,
            exc=exc,
            url=resp.url,
            ip_family="default",
            elapsed_ms=245,
        )

        self.assertEqual(diag.blocker_class, BLOCKER_AWS_ELB_WAF)
        self.assertEqual(diag.http_status, 403)
        self.assertEqual(diag.server_header, "awselb/2.0")
        self.assertEqual(diag.key_headers.get("server"), "awselb/2.0")
        self.assertEqual(diag.key_headers.get("x-cache"), "Error from cloudfront")
        self.assertIn("token=[REDACTED]", diag.key_headers.get("location", ""))
        self.assertNotIn("locsecret", diag.key_headers.get("location", ""))
        self.assertEqual(diag.redacted_headers.get("Set-Cookie"), "[REDACTED]")
        self.assertEqual(diag.redacted_headers.get("Authorization"), "[REDACTED]")
        self.assertNotIn("secret-cookie-val", json.dumps(diag.redacted_headers))
        self.assertNotIn("secret-jwt", json.dumps(diag.redacted_headers))
        self.assertNotIn("abc123", diag.endpoint)
        self.assertNotIn("k999", diag.endpoint)
        self.assertNotIn("user:pw", diag.endpoint)
        self.assertIn("page=1", diag.endpoint)
        self.assertIn("403 Forbidden", diag.body_preview)
        self.assertNotIn("ignore-me", diag.body_preview)
        self.assertNotIn("body{color:red", diag.body_preview)
        self.assertIn("aws_elb_waf", diag.summary)
        self.assertIn("awselb/2.0", diag.summary)
        self.assertFalse(diag.summary.endswith("403:"))

    def test_response_none_binary_body_malformed_headers_and_ip_masking(self):
        # response is None -> no AttributeError
        no_resp = build_error_diagnostic(
            portal_name="TestPortal",
            error_category=STATUS_NETWORK_ERROR,
            response=None,
            exc=http_client.RequestException(
                "curl: (28) Operation timed out. See https://curl.se/libcurl/c/libcurl-errors.html first for more details."
            ),
            url="https://example.com/jobs?password=secret123&page=2",
        )
        self.assertIsNone(no_resp.http_status)
        self.assertEqual(no_resp.server_header, "unknown")
        self.assertEqual(no_resp.blocker_class, BLOCKER_READ_TIMEOUT)
        self.assertEqual(no_resp.key_headers, {})
        self.assertEqual(no_resp.redacted_headers, {})
        self.assertNotIn("secret123", no_resp.endpoint)
        self.assertNotIn("curl.se/libcurl", no_resp.raw_error)

        # Binary body + broken headers
        class _BrokenHeaders:
            def items(self):
                raise RuntimeError("bad headers")

        bin_resp = FakeHttpResponse(
            status_code=500,
            headers=_BrokenHeaders(),
            content=b"\xff\xfe\x00Internal Server Error " + (b"X" * 500),
            raise_on_text=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
        )
        bin_diag = build_error_diagnostic(
            portal_name="BinPortal",
            error_category=STATUS_NETWORK_ERROR,
            response=bin_resp,
        )
        self.assertEqual(bin_diag.blocker_class, BLOCKER_HTTP_5XX)
        self.assertEqual(bin_diag.server_header, "unknown")
        self.assertLessEqual(len(bin_diag.body_preview), 300)
        self.assertLessEqual(len(bin_diag.compact_preview(200)), 200)
        self.assertTrue(bin_diag.body_truncated)

        # IP masking
        self.assertEqual(mask_ip_address("20.115.10.42"), "20.115.10.x")
        self.assertEqual(mask_ip_address("2001:db8:85a3::8a2e:370:7334"), "2001:db8:85a3::xxxx")
        self.assertEqual(mask_ip_address("unknown"), "unknown")
        self.assertEqual(mask_ip_address(""), "unknown")
        self.assertEqual(mask_ip_address("not-an-ip"), "unknown")

        # Libcurl boilerplate stripping
        stripped = strip_libcurl_boilerplate(
            "Failed to perform, curl: (28) Connection timed out. "
            "See https://curl.se/libcurl/c/libcurl-errors.html first for more details."
        )
        self.assertEqual(stripped, "Failed to perform, curl: (28) Connection timed out.")

    @patch("scrapers.http_client.get")
    def test_hnb_xpressjobs_and_softsora_attach_structured_diagnostics(self, mock_get):
        from scrapers.hnb import HnbScraper
        from scrapers.softsora import SoftSoraScraper
        from scrapers.xpressjobs import XpressJobsScraper

        # HNB AWS ALB 403 on curl_cffi
        mock_get.return_value = FakeHttpResponse(
            status_code=403,
            headers={"Server": "awselb/2.0", "Content-Type": "text/html"},
            text="<html><body><h1>403 Forbidden</h1></body></html>",
            url="https://xpress.jobs/api/jobs/organizationJobs?page=1&organizationId=1379",
            http_error_message="HTTP Error 403:",
        )
        hnb = HnbScraper(max_pages=1)
        self.assertEqual(hnb.scrape(), [])
        self.assertEqual(hnb.last_diagnostic.status, STATUS_NETWORK_ERROR)
        self.assertEqual(hnb.last_diagnostic.http_status, 403)
        self.assertIsNotNone(hnb.last_diagnostic.error_diagnostic)
        self.assertEqual(hnb.last_diagnostic.error_diagnostic.blocker_class, BLOCKER_AWS_ELB_WAF)
        self.assertEqual(hnb.last_diagnostic.error_diagnostic.server_header, "awselb/2.0")
        self.assertEqual(hnb.last_diagnostic.error_diagnostic.transport, "curl_cffi")

        # XpressJobs origin Nginx 403 on curl_cffi
        mock_get.return_value = FakeHttpResponse(
            status_code=403,
            headers={"Server": "nginx/1.18.0 (Ubuntu)", "Content-Type": "text/html"},
            text="<html><body><h1>403 Forbidden</h1><hr>nginx</body></html>",
            url="https://xpress.jobs/api/jobs/searchJobs?page=1",
            http_error_message="HTTP Error 403:",
        )
        xp = XpressJobsScraper(max_recent_pages=1)
        self.assertEqual(xp.scrape(), [])
        self.assertEqual(xp.last_diagnostic.status, STATUS_NETWORK_ERROR)
        self.assertEqual(xp.last_diagnostic.error_diagnostic.blocker_class, BLOCKER_ORIGIN_NGINX)
        self.assertEqual(xp.last_diagnostic.error_diagnostic.server_header, "nginx/1.18.0 (Ubuntu)")

        # SoftSora exhausted 429 with Retry-After on IPv4
        mock_get.return_value = FakeHttpResponse(
            status_code=429,
            headers={"Retry-After": "30", "Server": "cloudflare"},
            text="Rate limit exceeded",
            url="https://softsora.com/careers",
        )
        with patch("scrapers.softsora.time.sleep"):
            ss = SoftSoraScraper(max_retries=1)
            self.assertEqual(ss.scrape(), [])
        self.assertEqual(ss.last_diagnostic.status, STATUS_RATE_LIMITED)
        self.assertEqual(ss.last_diagnostic.error_diagnostic.blocker_class, BLOCKER_CLOUDFLARE_WAF)
        self.assertEqual(ss.last_diagnostic.error_diagnostic.ip_family, "ipv4")
        self.assertEqual(ss.last_diagnostic.error_diagnostic.key_headers.get("retry-after"), "30")


class TestMultiChannelReporting(unittest.TestCase):
    """US3: Verify Discord rich diagnostics, limits, Runner Egress, CI link, and run-summary.html."""

    def _base_report(self, **overrides):
        from services.run_reporter import RunDiagnosticReport

        started = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)
        ended = datetime(2026, 12, 27, 10, 0, 18, tzinfo=timezone.utc)
        defaults = dict(
            started_at=started,
            ended_at=ended,
            duration_seconds=18.4,
            trigger="schedule",
            mode="normal",
            total_jobs=12,
            new_jobs=2,
            portal_diagnostics=[
                PortalDiagnostic(portal_name="WSO2", status="ok", http_status=200, raw_count=6)
            ],
        )
        defaults.update(overrides)
        return RunDiagnosticReport(**defaults)

    def test_discord_and_html_summary_render_rich_diagnostics_egress_probe_and_ci_link(self):
        from services.run_reporter import (
            build_discord_payload,
            format_html_run_summary,
            send_discord_run_report,
        )

        alb_ed = build_error_diagnostic(
            portal_name="HNB",
            error_category=STATUS_NETWORK_ERROR,
            response=FakeHttpResponse(
                status_code=403,
                headers={"Server": "awselb/2.0", "Content-Type": "text/html", "Cookie": "sid=secret-c"},
                text="<html><body><h1>403 Forbidden</h1></body></html>",
                url="https://xpress.jobs/api/jobs/organizationJobs?page=1&token=secret-tok",
                http_error_message="HTTP Error 403:",
            ),
            exc=http_client.HTTPError("HTTP Error 403:"),
            ip_family="default",
            elapsed_ms=310,
        )
        rl_ed = build_error_diagnostic(
            portal_name="LinkedIn",
            error_category=STATUS_RATE_LIMITED,
            response=FakeHttpResponse(
                status_code=429,
                headers={"Retry-After": "60", "Server": "envoy"},
                text="Too many requests",
                url="https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
            ),
            ip_family="default",
            partial_context="1/3 search, 0 detail",
        )
        timeout_ed = build_error_diagnostic(
            portal_name="TopJobs",
            error_category=STATUS_NETWORK_ERROR,
            exc=http_client.ConnectTimeout(
                "curl: (28) Connection timed out after 10001 ms. "
                "See https://curl.se/libcurl/c/libcurl-errors.html first for more details."
            ),
            url="https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
            ip_family="ipv4",
            elapsed_ms=10001,
        )

        report = self._base_report(
            portal_diagnostics=[
                PortalDiagnostic(
                    portal_name="Rooster",
                    status=STATUS_OK,
                    http_status=200,
                    raw_count=9,
                    detail_fetches_used=3,
                    matched_internships=2,
                    matched_entry_level=1,
                ),
                PortalDiagnostic(portal_name="WSO2", status=STATUS_OK, http_status=200, raw_count=6),
                PortalDiagnostic(portal_name="CodeGen", status=STATUS_EMPTY_CONFIRMED, http_status=200),
                PortalDiagnostic(portal_name="Virtusa", status=STATUS_SKIPPED, message="aggregator fallback"),
                PortalDiagnostic(
                    portal_name="HNB",
                    status=STATUS_NETWORK_ERROR,
                    http_status=403,
                    message=alb_ed.summary,
                    error_diagnostic=alb_ed,
                ),
                PortalDiagnostic(
                    portal_name="LinkedIn",
                    status=STATUS_RATE_LIMITED,
                    http_status=429,
                    message=rl_ed.summary,
                    error_diagnostic=rl_ed,
                ),
                PortalDiagnostic(
                    portal_name="TopJobs",
                    status=STATUS_NETWORK_ERROR,
                    http_status=None,
                    message=timeout_ed.summary,
                    error_diagnostic=timeout_ed,
                ),
            ]
        )

        ci_env = {
            "RUNNER_EGRESS_IP": "20.115.10.42",
            "RUNNER_EGRESS_COUNTRY": "US",
            "RUNNER_EGRESS_REGION": "Virginia",
            "RUNNER_EGRESS_CITY": "Boydton",
            "RUNNER_EGRESS_ORG": "AS8075 Microsoft Corporation",
            "TOPJOBS_PROBE_V4_EXIT": "0",
            "TOPJOBS_PROBE_V4_HTTP": "200",
            "TOPJOBS_PROBE_V4_IP": "122.255.1.10",
            "TOPJOBS_PROBE_V4_CONNECT_S": "0.190",
            "TOPJOBS_PROBE_V6_EXIT": "28",
            "TOPJOBS_PROBE_V6_HTTP": "000",
            "TOPJOBS_PROBE_V6_IP": "unknown",
            "TOPJOBS_PROBE_V6_CONNECT_S": "6.001",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "owner/job-scraper",
            "GITHUB_RUN_ID": "987654321",
        }

        with patch.dict(os.environ, ci_env, clear=False):
            payload = build_discord_payload(report)
            html_report = format_html_run_summary(report)

        self.assertIn("run-summary.html", payload["embeds"][0]["description"])
        self.assertIn("<!DOCTYPE html>", html_report)
        self.assertIn("20.115.10.x", html_report)
        self.assertNotIn("20.115.10.42", html_report)
        self.assertIn("TopJobs Connectivity Probe", html_report)
        self.assertIn("122.255.1.10", html_report)
        self.assertIn("aws_elb_waf", html_report)
        self.assertIn("awselb/2.0", html_report)
        self.assertIn("connect_timeout", html_report)
        self.assertIn("1/3 search, 0 detail", html_report)
        self.assertIn("<details>", html_report)
        self.assertNotIn("secret-tok", html_report)
        self.assertNotIn("secret-c", html_report)

        with patch("services.run_reporter.requests.post") as mock_post:
            mock_post.return_value = MagicMock(status_code=204, text="")
            with patch.dict(os.environ, ci_env, clear=False):
                ok = send_discord_run_report(
                    report, webhook_url="https://discord.com/api/webhooks/1/tok"
                )
            self.assertTrue(ok)
            fname, fbytes, ctype = mock_post.call_args.kwargs["files"]["files[0]"]
            self.assertEqual(fname, "run-summary.html")
            self.assertIn("text/html", ctype)
            self.assertNotIn("20.115.10.42", fbytes.decode("utf-8"))

        embed = payload["embeds"][0]
        self.assertNotIn("url", embed)
        self.assertNotIn("github.com/owner/job-scraper/actions/runs", embed["description"])
        self.assertNotIn("github.com/owner/job-scraper/actions/runs", html_report)
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn("Runner Egress", fields)
        self.assertIn("US/Virginia", fields["Runner Egress"])
        self.assertIn("AS8075 Microsoft Corporation", fields["Runner Egress"])
        self.assertIn("20.115.10.x", fields["Runner Egress"])
        self.assertNotIn("20.115.10.42", json.dumps(payload))

        self.assertIn("TopJobs Connectivity Probe", fields)
        self.assertIn("IPv4", fields["TopJobs Connectivity Probe"])
        self.assertIn("122.255.1.10", fields["TopJobs Connectivity Probe"])
        self.assertIn("IPv6", fields["TopJobs Connectivity Probe"])

        # Second embed renders mobile-friendly grouped per-portal diagnostics without code blocks
        self.assertEqual(len(payload["embeds"]), 2)
        diag_embed = payload["embeds"][1]
        self.assertIn("Per-Portal Diagnostics (7)", diag_embed["title"])
        diag_desc = diag_embed["description"]
        self.assertNotIn("```", diag_desc)
        self.assertIn("**❌ Issues (3)**", diag_desc)
        self.assertIn("**✅ Matched Jobs (1)**", diag_desc)
        self.assertIn("**➖ OK, 0 Matches (1)**", diag_desc)
        self.assertIn("**⚪ Empty / Skipped (2)**", diag_desc)
        self.assertLess(diag_desc.index("**❌ Issues (3)**"), diag_desc.index("**✅ Matched Jobs (1)**"))
        self.assertLess(diag_desc.index("**✅ Matched Jobs (1)**"), diag_desc.index("**➖ OK, 0 Matches (1)**"))
        self.assertLess(diag_desc.index("**➖ OK, 0 Matches (1)**"), diag_desc.index("**⚪ Empty / Skipped (2)**"))
        self.assertIn("• HNB: HTTP 403 · aws_elb_waf", diag_desc)
        self.assertIn("• LinkedIn: HTTP 429 · rate_limit", diag_desc)
        self.assertIn("• TopJobs: HTTP n/a · connect_timeout", diag_desc)
        self.assertIn("• Rooster: 3 matched · 3 details · 9 total · HTTP 200", diag_desc)
        self.assertIn("**➖ OK, 0 Matches (1)**\nWSO2", diag_desc)
        self.assertIn("**⚪ Empty / Skipped (2)**\nCodeGen, Virtusa", diag_desc)
        self.assertNotIn("curl.se/libcurl", diag_desc)

        degraded_val = fields["Degraded Portals"]
        self.assertIn("HNB", degraded_val)
        self.assertIn("aws_elb_waf", degraded_val)
        self.assertIn("server=awselb/2.0", degraded_val)
        self.assertIn("LinkedIn", degraded_val)
        self.assertIn("rate_limit", degraded_val)
        self.assertIn("retry-after=60", degraded_val)
        self.assertIn("1/3 search, 0 detail", degraded_val)
        self.assertIn("TopJobs", degraded_val)
        self.assertIn("connect_timeout", degraded_val)
        self.assertIn("ip=ipv4", degraded_val)
        self.assertNotIn("curl.se/libcurl", degraded_val)
        self.assertNotIn("secret-tok", json.dumps(payload))
        self.assertNotIn("secret-c", json.dumps(payload))

    def test_discord_stress_test_12_degraded_portals_with_huge_html_respects_all_limits(self):
        from services.run_reporter import (
            DISCORD_MAX_DESC_LEN,
            DISCORD_MAX_EMBED_TOTAL,
            DISCORD_MAX_FIELD_VALUE_LEN,
            build_discord_payload,
            compute_embed_total_chars,
            compute_payload_embeds_total_chars,
            format_html_run_summary,
        )

        webhook = "https://discord.com/api/webhooks/555/ultra-secret-hook"
        huge_html = (
            "<html><head><style>.x{display:none}</style>"
            "<script>var evil = '</details>```';</script></head><body>"
            f"<h1>Blocked </details>``` {webhook}</h1><p>" + ("Detailed error message | " * 250) + "</p></body></html>"
        )
        degraded = []
        for idx in range(12):
            ed = build_error_diagnostic(
                portal_name=f"DegradedPortal{idx:02d}",
                error_category=STATUS_BLOCKED,
                response=FakeHttpResponse(
                    status_code=403,
                    headers={"Server": "cloudflare", "Cf-Mitigated": "challenge", "Set-Cookie": f"s={idx}"},
                    text=huge_html,
                    url=f"https://portal{idx}.example.com/careers?auth=tok{idx}&page=1",
                ),
            )
            degraded.append(
                PortalDiagnostic(
                    portal_name=f"DegradedPortal{idx:02d}",
                    status=STATUS_BLOCKED,
                    http_status=403,
                    message=ed.summary,
                    error_diagnostic=ed,
                )
            )

        report = self._base_report(portal_diagnostics=degraded)
        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": webhook}, clear=False):
            payload = build_discord_payload(report, extra_secrets=[webhook])
            html_out = format_html_run_summary(report, extra_secrets=[webhook])

        for emb in payload["embeds"]:
            self.assertLessEqual(len(emb.get("description", "")), DISCORD_MAX_DESC_LEN)
            for fld in emb.get("fields", []):
                self.assertLessEqual(len(fld["value"]), DISCORD_MAX_FIELD_VALUE_LEN)
            self.assertLessEqual(compute_embed_total_chars(emb), DISCORD_MAX_EMBED_TOTAL)
        self.assertLessEqual(compute_payload_embeds_total_chars(payload), DISCORD_MAX_EMBED_TOTAL)
        embed = payload["embeds"][0]
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn("more)", fields["Degraded Portals"])
        diag_embed = payload["embeds"][1]
        self.assertIn("Per-Portal Diagnostics (12)", diag_embed["title"])
        self.assertIn("**❌ Issues (12)**", diag_embed["description"])
        self.assertNotIn("```", diag_embed["description"])
        self.assertNotIn("**✅ Matched Jobs", diag_embed["description"])
        self.assertNotIn("**➖ OK, 0 Matches", diag_embed["description"])
        self.assertNotIn("**⚪ Empty / Skipped", diag_embed["description"])
        self.assertNotIn(webhook, json.dumps(payload))
        self.assertNotIn(webhook, html_out)
        # Ensure embedded </details> inside body is escaped and cannot break outer <details> balance
        self.assertEqual(html_out.count("<details>"), 12)
        self.assertEqual(html_out.count("</details>"), 12)

    def test_healthy_local_run_omits_probe_and_uses_local_unavailable_fallback(self):
        from services.run_reporter import build_discord_payload, format_html_run_summary

        clean_env = {
            "RUNNER_EGRESS_IP": "",
            "RUNNER_EGRESS_COUNTRY": "",
            "RUNNER_EGRESS_REGION": "",
            "RUNNER_EGRESS_CITY": "",
            "RUNNER_EGRESS_ORG": "",
            "TOPJOBS_PROBE_V4_EXIT": "",
            "TOPJOBS_PROBE_V6_EXIT": "",
            "GITHUB_SERVER_URL": "",
            "GITHUB_REPOSITORY": "",
            "GITHUB_RUN_ID": "",
        }
        report = self._base_report()
        with patch.dict(os.environ, clean_env, clear=False):
            payload = build_discord_payload(report)
            html_out = format_html_run_summary(report)

        embed = payload["embeds"][0]
        self.assertNotIn("url", embed)
        field_names = [f["name"] for f in embed["fields"]]
        self.assertNotIn("Runner Egress", field_names)
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertEqual(fields["Degraded Portals"], "None")
        diag_embed = payload["embeds"][1]
        self.assertIn("Per-Portal Diagnostics (1)", diag_embed["title"])
        self.assertEqual(diag_embed["description"], "**➖ OK, 0 Matches (1)**\nWSO2")
        self.assertNotIn("**❌ Issues", diag_embed["description"])
        self.assertNotIn("**✅ Matched Jobs", diag_embed["description"])
        self.assertNotIn("**⚪ Empty / Skipped", diag_embed["description"])
        self.assertIn("local / unavailable", html_out)
        self.assertNotIn("TopJobs Connectivity Probe", html_out)
        self.assertNotIn("<details>", html_out)

    @patch("main.send_discord_run_report", return_value=True)
    @patch("main.send_email_notification")
    @patch("main.save_seen_jobs")
    @patch("main.load_seen_jobs", return_value=set())
    @patch("main.PlaywrightScraper")
    def test_main_populates_egress_probe_and_ci_url_on_run_report(
        self,
        mock_pw_cls,
        _mock_load,
        _mock_save,
        _mock_email,
        mock_discord,
    ):
        import logging
        import main
        import scrapers

        mock_pw = MagicMock()
        mock_pw.name = "Playwright"
        mock_pw.scrape.return_value = []
        mock_pw_cls.return_value = mock_pw

        scraper_classes = [
            scrapers.TopJobsScraper,
            scrapers.RoosterScraper,
            scrapers.WSO2Scraper,
            scrapers.CodeGenScraper,
            scrapers.NinetyNineXScraper,
            scrapers.SmartRecruitersScraper,
            scrapers.WorkdayScraper,
            scrapers.ITProScraper,
            scrapers.LinkedInScraper,
            scrapers.XpressJobsScraper,
            scrapers.HayleysScraper,
            scrapers.KeellsScraper,
            scrapers.MasScraper,
            scrapers.SoftSoraScraper,
            scrapers.MitespScraper,
            scrapers.SingerScraper,
            scrapers.CargillsScraper,
            scrapers.OctaveScraper,
            scrapers.CodimiteScraper,
            scrapers.DialogScraper,
            scrapers.AscenticScraper,
            scrapers.HnbScraper,
            scrapers.VirtusaScraper,
        ]
        patches = [patch.object(cls, "scrape", return_value=[]) for cls in scraper_classes]
        for p in patches:
            p.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                log_path = os.path.join(tmpdir, "scraper.log")
                hist_path = os.path.join(tmpdir, "history.jsonl")
                summary_path = os.path.join(tmpdir, "step_summary.md")
                env = {
                    "RUNNER_EGRESS_IP": "20.115.10.42",
                    "RUNNER_EGRESS_COUNTRY": "US",
                    "RUNNER_EGRESS_REGION": "Virginia",
                    "RUNNER_EGRESS_ORG": "AS8075 Microsoft",
                    "TOPJOBS_PROBE_V4_EXIT": "0",
                    "TOPJOBS_PROBE_V4_HTTP": "200",
                    "TOPJOBS_PROBE_V6_EXIT": "28",
                    "TOPJOBS_PROBE_V6_HTTP": "000",
                    "GITHUB_SERVER_URL": "https://github.com",
                    "GITHUB_REPOSITORY": "owner/repo",
                    "GITHUB_RUN_ID": "123456",
                    "GITHUB_STEP_SUMMARY": summary_path,
                    "DISCORD_REPORT_MODE": "always",
                }
                try:
                    with patch.dict(os.environ, env, clear=False):
                        ok = main.run_scraper(history_file=hist_path, log_file=log_path)
                    self.assertTrue(ok)
                    # Discord-only summary: GITHUB_STEP_SUMMARY is not written
                    self.assertFalse(os.path.exists(summary_path))
                finally:
                    root = logging.getLogger()
                    abs_log = os.path.abspath(log_path)
                    for h in list(root.handlers):
                        if getattr(h, "baseFilename", None) == abs_log:
                            root.removeHandler(h)
                            h.close()

            mock_discord.assert_called_once()
            rep = mock_discord.call_args[0][0]
            self.assertIsNotNone(rep.egress_summary)
            self.assertEqual(rep.egress_summary.ip_masked, "20.115.10.x")
            self.assertIsNotNone(rep.topjobs_probe)
            self.assertTrue(rep.topjobs_probe.available)
            self.assertEqual(rep.topjobs_probe.v4_exit, "0")
            self.assertEqual(rep.topjobs_probe.v6_exit, "28")
            self.assertIsNone(rep.ci_run_url)
        finally:
            for p in patches:
                p.stop()


class TestPartialDegradationContext(unittest.TestCase):
    """US4: Verify Workday and LinkedIn preserve partial context alongside HTTP/WAF diagnostics."""

    @patch("scrapers.workday.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_workday_partial_success_preserves_lseg_cloudflare_challenge_and_detail_429(
        self, mock_create_session, _mock_sleep
    ):
        from scrapers.workday import WorkdayScraper
        from services.run_reporter import (
            RunDiagnosticReport,
            build_discord_payload,
            format_html_run_summary,
        )

        # Scenario A: LSEG hits 429 Cloudflare challenge while Sysco LABS succeeds
        lseg_session = MagicMock()
        lseg_session.get.return_value = FakeHttpResponse(status_code=200, text="<html></html>")
        lseg_429 = FakeHttpResponse(
            status_code=429,
            headers={"Server": "cloudflare", "Cf-Mitigated": "challenge", "CF-RAY": "lseg-ray-1"},
            text="<html><head><title>Just a moment...</title></head><body>Enable JavaScript and cookies to continue</body></html>",
            url="https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/jobs",
            http_error_message="HTTP Error 429:",
        )
        lseg_session.post.return_value = lseg_429

        sysco_session = MagicMock()
        sysco_session.get.return_value = FakeHttpResponse(status_code=200, text="<html></html>")
        sysco_session.post.return_value = FakeHttpResponse(
            status_code=200,
            json_data={
                "total": 1,
                "jobPostings": [
                    {
                        "title": "Software Engineering Intern",
                        "externalPath": "/job/Colombo/Software-Engineering-Intern_R1",
                        "bulletFields": ["Colombo"],
                    }
                ],
            },
        )
        mock_create_session.side_effect = [lseg_session, sysco_session]

        wd = WorkdayScraper(max_retries=0, request_delay=0, detail_delay=0)
        jobs = wd.scrape()

        self.assertEqual(len(jobs), 1)
        diag = wd.last_diagnostic
        self.assertEqual(diag.status, STATUS_RATE_LIMITED)
        self.assertEqual(diag.http_status, 429)
        self.assertIsNotNone(diag.error_diagnostic)
        ed = diag.error_diagnostic
        self.assertEqual(ed.blocker_class, BLOCKER_CLOUDFLARE_CHALLENGE)
        self.assertEqual(ed.tenant, "LSEG")
        self.assertEqual(ed.phase, "search")
        self.assertIn("LSEG (Cloudflare challenge)", ed.partial_context)
        self.assertEqual(ed.key_headers.get("cf-mitigated"), "challenge")

        report = RunDiagnosticReport(
            started_at=datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc),
            ended_at=datetime(2026, 12, 27, 10, 1, tzinfo=timezone.utc),
            duration_seconds=60.0,
            portal_diagnostics=[diag],
        )
        discord_fields = {f["name"]: f["value"] for f in build_discord_payload(report)["embeds"][0]["fields"]}
        self.assertIn("cloudflare_challenge", discord_fields["Degraded Portals"])
        self.assertIn("cf-mitigated=challenge", discord_fields["Degraded Portals"])
        self.assertIn("LSEG (Cloudflare challenge)", discord_fields["Degraded Portals"])
        html_out = format_html_run_summary(report)
        self.assertIn("cloudflare_challenge", html_out)
        self.assertIn("LSEG (Cloudflare challenge)", html_out)

        # Scenario B: LSEG search succeeds, detail request returns plain 429 with Retry-After: 60
        lseg_detail_session = MagicMock()
        lseg_detail_session.get.side_effect = [
            FakeHttpResponse(status_code=200, text="<html></html>"),  # warmup
            FakeHttpResponse(
                status_code=429,
                headers={"Retry-After": "60", "Server": "envoy"},
                text="Too many detail requests",
                url="https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/job/Colombo/Junior_R2",
            ),
            FakeHttpResponse(
                status_code=429,
                headers={"Retry-After": "60", "Server": "envoy"},
                text="Too many detail requests",
                url="https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/job/Colombo/Junior_R2",
            ),
            FakeHttpResponse(
                status_code=429,
                headers={"Retry-After": "60", "Server": "envoy"},
                text="Too many detail requests",
                url="https://lseg.wd3.myworkdayjobs.com/wday/cxs/lseg/Careers/job/Colombo/Junior_R2",
            ),
        ]
        lseg_detail_session.post.side_effect = [
            FakeHttpResponse(
                status_code=200,
                json_data={
                    "total": 1,
                    "jobPostings": [
                        {
                            "title": "Junior Software Engineer",
                            "externalPath": "/job/Colombo/Junior_R2",
                            "bulletFields": ["Colombo"],
                        }
                    ],
                },
            ),
            FakeHttpResponse(status_code=200, json_data={"total": 0, "jobPostings": []}),
            FakeHttpResponse(status_code=200, json_data={"total": 0, "jobPostings": []}),
        ]
        sysco_empty = MagicMock()
        sysco_empty.get.return_value = FakeHttpResponse(status_code=200, text="<html></html>")
        sysco_empty.post.return_value = FakeHttpResponse(status_code=200, json_data={"total": 0, "jobPostings": []})
        mock_create_session.side_effect = [lseg_detail_session, sysco_empty]

        wd_detail = WorkdayScraper(max_retries=0, request_delay=0, detail_delay=0)
        wd_detail.scrape()
        ed_detail = wd_detail.last_diagnostic.error_diagnostic
        self.assertIsNotNone(ed_detail)
        self.assertEqual(ed_detail.blocker_class, BLOCKER_RATE_LIMIT)
        self.assertEqual(ed_detail.phase, "detail")
        self.assertEqual(ed_detail.tenant, "LSEG")
        self.assertIn("LSEG (detail 429)", ed_detail.partial_context)
        self.assertEqual(ed_detail.key_headers.get("retry-after"), "60")

    @patch("scrapers.linkedin.time.sleep")
    @patch("scrapers.http_client.create_session")
    def test_linkedin_partial_search_429_preserves_counts_and_retry_after(
        self, mock_create_session, _mock_sleep
    ):
        from scrapers.linkedin import LinkedInScraper

        mock_session = MagicMock()
        mock_create_session.return_value = mock_session
        resp_429 = FakeHttpResponse(
            status_code=429,
            headers={"Retry-After": "45", "Server": "Play"},
            text="Too Many Requests",
            url=LinkedInScraper.SEARCH_API_URL,
        )
        resp_200 = FakeHttpResponse(
            status_code=200,
            text=(
                '<ul><li><a class="base-card__full-link" href="https://lk.linkedin.com/jobs/view/qa-intern-1">'
                '</a><h3>QA Intern</h3><h4>TechCo</h4></li></ul>'
            ),
        )
        mock_session.get.side_effect = [resp_429, resp_200]

        scraper = LinkedInScraper(
            queries=["software intern", "qa intern"],
            max_retries=0,
            request_delay=0,
            detail_delay=0,
            seen_job_ids=set(),
        )
        jobs = scraper.scrape()

        self.assertEqual(len(jobs), 1)
        diag = scraper.last_diagnostic
        self.assertEqual(diag.status, STATUS_RATE_LIMITED)
        self.assertEqual(diag.http_status, 429)
        self.assertIsNotNone(diag.error_diagnostic)
        self.assertEqual(diag.error_diagnostic.blocker_class, BLOCKER_RATE_LIMIT)
        self.assertEqual(diag.error_diagnostic.partial_context, "1/2 search, 0 detail")
        self.assertEqual(diag.error_diagnostic.key_headers.get("retry-after"), "45")


if __name__ == "__main__":
    unittest.main()
