import concurrent.futures
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from curl_cffi.const import CurlIpResolve, CurlOpt

from scrapers import http_client
from scrapers.base import (
    ALL_BLOCKER_CLASSES,
    BLOCKER_AWS_ELB_WAF,
    BLOCKER_CLOUDFLARE_WAF,
    BLOCKER_CONNECT_TIMEOUT,
    BLOCKER_ORIGIN_NGINX,
    BLOCKER_PROXY_AUTH_ERROR,
    BLOCKER_PROXY_CONNECT_ERROR,
    BLOCKER_PROXY_TIMEOUT,
    BLOCKER_READ_TIMEOUT,
    BLOCKER_RELAY_AUTH_ERROR,
    BLOCKER_RELAY_TARGET_REJECTED,
    BLOCKER_RELAY_UNREACHABLE,
    BLOCKER_RELAY_UPSTREAM_TIMEOUT,
    EGRESS_BLOCKER_CLASSES,
    IPV4_CURL_OPTIONS,
    STATUS_NETWORK_ERROR,
    STATUS_OK,
    ErrorDiagnostic,
    PortalDiagnostic,
    build_error_diagnostic,
    classify_blocker,
)
from scrapers.hnb import HnbScraper
from scrapers.rooster import RoosterScraper
from scrapers.topjobs import TopJobsScraper
from scrapers.xpressjobs import XpressJobsScraper
from services.run_reporter import (
    DISCORD_MAX_EMBED_TOTAL,
    DISCORD_MAX_FIELD_VALUE_LEN,
    EgressBackendProbeResult,
    EgressConfigSummary,
    RunDiagnosticReport,
    RunnerEgressSummary,
    build_discord_payload,
    compute_payload_embeds_total_chars,
    format_html_run_summary,
    load_egress_backend_probes,
    load_egress_config_summary,
)
from utils.logging_config import redact_text


class _FakeResp:
    def __init__(
        self,
        status_code=200,
        headers=None,
        text="",
        content=None,
        json_data=None,
        url="https://example.com",
    ):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.text = text
        self.content = content if content is not None else text.encode("utf-8", errors="replace")
        self._json_data = json_data
        self.url = url

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise http_client.HTTPError(f"HTTP Error {self.status_code}:", response=self)


class TestSelectiveEgressRouter(unittest.TestCase):
    """Offline tests for multi-tier egress routing, failover, circuit breaking, fail-fast, and redaction."""

    CLEAN_ENV_KEYS = (
        "SCRAPER_RUNNER_MODE",
        "EGRESS_STRATEGY",
        "EGRESS_ROUTED_PORTALS",
        "EGRESS_RELAY_URL",
        "EGRESS_RELAY_SECRET",
        "PORTAL_EGRESS_PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "EGRESS_BACKEND_PROBES_JSON",
    )

    def setUp(self):
        http_client.reset_egress_state()

    def tearDown(self):
        http_client.reset_egress_state()

    def _base_env(self, overrides=None):
        env = {k: "" for k in self.CLEAN_ENV_KEYS}
        if overrides:
            env.update(overrides)
        return env

    @patch("scrapers.http_client.get")
    def test_unset_env_defaults_to_direct_with_zero_behavioral_change(self, mock_get):
        mock_get.return_value = _FakeResp(status_code=200, text="<table></table>")
        with patch.dict(os.environ, self._base_env(), clear=False):
            res = http_client.execute_routed_get(
                "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
                portal_name="TopJobs",
                timeout=(10, 20),
                curl_options=IPV4_CURL_OPTIONS,
            )
        self.assertEqual(res.egress_mode, http_client.EGRESS_DIRECT)
        self.assertEqual(res.egress_trail, "direct(200)")
        mock_get.assert_called_once()
        call_url = mock_get.call_args.args[0]
        self.assertEqual(
            call_url, "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ"
        )
        self.assertNotIn("proxies", mock_get.call_args.kwargs)
        self.assertEqual(mock_get.call_args.kwargs["timeout"], (10, 20))
        self.assertEqual(mock_get.call_args.kwargs["curl_options"], IPV4_CURL_OPTIONS)

    @patch("scrapers.http_client.get")
    def test_opt_in_portal_scoping_keeps_non_opted_in_portals_direct(self, mock_get):
        mock_get.return_value = _FakeResp(status_code=200, text="{}")
        env = self._base_env({
            "EGRESS_RELAY_URL": "https://my-relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "relay-secret-val",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@10.20.30.40:1080",
            "EGRESS_STRATEGY": "auto",
        })
        with patch.dict(os.environ, env, clear=False):
            for non_opted in ("Workday", "LinkedIn", "Rooster", "ITPro", "WSO2"):
                res = http_client.execute_routed_get(
                    "https://api.rooster.jobs/search", portal_name=non_opted
                )
                self.assertEqual(res.egress_mode, http_client.EGRESS_DIRECT)
                self.assertEqual(mock_get.call_args.args[0], "https://api.rooster.jobs/search")
                self.assertNotIn("proxies", mock_get.call_args.kwargs)

            for opted in ("TopJobs", "xpressjobs", "HNB"):
                res = http_client.execute_routed_get(
                    "https://xpress.jobs/api/jobs/searchJobs?page=1", portal_name=opted
                )
                self.assertEqual(res.egress_mode, http_client.EGRESS_CF_WORKER)
                self.assertTrue(
                    mock_get.call_args.args[0].startswith("https://my-relay.example.workers.dev?url=")
                )

            # Custom EGRESS_ROUTED_PORTALS override (case-insensitive + whitespace)
            custom_env = dict(env)
            custom_env["EGRESS_ROUTED_PORTALS"] = " hnb ,  Rooster "
            with patch.dict(os.environ, custom_env, clear=False):
                self.assertTrue(http_client.is_portal_egress_routed("Rooster"))
                self.assertFalse(http_client.is_portal_egress_routed("TopJobs"))

            # Global proxy env vars never mutated
            self.assertEqual(os.environ.get("HTTP_PROXY", ""), "")
            self.assertEqual(os.environ.get("HTTPS_PROXY", ""), "")

    @patch("scrapers.http_client.get")
    def test_self_hosted_runner_bypasses_worker_and_vps_proxy(self, mock_get):
        mock_get.return_value = _FakeResp(status_code=200, text="<html></html>")
        for runner_val in ("self_hosted", "self-hosted", "SELF_HOSTED"):
            http_client.reset_egress_state()
            env = self._base_env({
                "SCRAPER_RUNNER_MODE": runner_val,
                "EGRESS_RELAY_URL": "https://private-worker.example.workers.dev",
                "EGRESS_RELAY_SECRET": "top-secret-key",
                "PORTAL_EGRESS_PROXY_URL": "socks5h://user:pass@1.2.3.4:1080",
            })
            with patch.dict(os.environ, env, clear=False):
                with self.assertLogs("scrapers.http_client", level="INFO") as cm:
                    res = http_client.execute_routed_get(
                        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
                        portal_name="TopJobs",
                    )
                self.assertEqual(res.egress_mode, http_client.EGRESS_SELF_HOSTED)
                self.assertEqual(
                    mock_get.call_args.args[0],
                    "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
                )
                self.assertNotIn("proxies", mock_get.call_args.kwargs)
                joined = "\n".join(cm.output)
                self.assertIn("avoid double-proxying", joined)
                self.assertNotIn("top-secret-key", joined)
                self.assertNotIn("1.2.3.4", joined)

    def test_egress_strategy_precedence_and_malformed_config_fallback(self):
        both = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev/",
            "EGRESS_RELAY_SECRET": "abc12345",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@9.8.7.6:1080",
        })
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "auto"}).ordered_backends(),
            [http_client.EGRESS_CF_WORKER, http_client.EGRESS_VPS_PROXY],
        )
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "worker_then_vps"}).ordered_backends(),
            [http_client.EGRESS_CF_WORKER, http_client.EGRESS_VPS_PROXY],
        )
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "vps_then_worker"}).ordered_backends(),
            [http_client.EGRESS_VPS_PROXY, http_client.EGRESS_CF_WORKER],
        )
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "worker_only"}).ordered_backends(),
            [http_client.EGRESS_CF_WORKER],
        )
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "vps_only"}).ordered_backends(),
            [http_client.EGRESS_VPS_PROXY],
        )
        self.assertEqual(
            http_client.resolve_egress_config(env={**both, "EGRESS_STRATEGY": "direct"}).ordered_backends(),
            [http_client.EGRESS_DIRECT],
        )

        # Partial Worker config falls back cleanly to valid VPS proxy
        partial_worker = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "PORTAL_EGRESS_PROXY_URL": "http://u:p@9.8.7.6:8080",
        })
        cfg_pw = http_client.resolve_egress_config(env=partial_worker)
        self.assertIsNone(cfg_pw.worker)
        self.assertIsNotNone(cfg_pw.proxy)
        self.assertEqual(cfg_pw.ordered_backends(), [http_client.EGRESS_VPS_PROXY])
        self.assertTrue(any("without EGRESS_RELAY_SECRET" in w for w in cfg_pw.warnings))

        # Secret without URL falls back to direct when no proxy
        secret_only = self._base_env({"EGRESS_RELAY_SECRET": "orphan-secret"})
        cfg_so = http_client.resolve_egress_config(env=secret_only)
        self.assertIsNone(cfg_so.worker)
        self.assertEqual(cfg_so.ordered_backends(), [http_client.EGRESS_DIRECT])
        self.assertTrue(any("without EGRESS_RELAY_URL" in w for w in cfg_so.warnings))
        self.assertNotIn("orphan-secret", " ".join(cfg_so.warnings))

        # Non-HTTPS Worker URL and unsupported proxy scheme fall back to direct
        malformed = self._base_env({
            "EGRESS_RELAY_URL": "http://insecure.workers.dev",
            "EGRESS_RELAY_SECRET": "sec",
            "PORTAL_EGRESS_PROXY_URL": "ftp://u:p@9.8.7.6:21",
        })
        cfg_bad = http_client.resolve_egress_config(env=malformed)
        self.assertIsNone(cfg_bad.worker)
        self.assertIsNone(cfg_bad.proxy)
        self.assertEqual(cfg_bad.ordered_backends(), [http_client.EGRESS_DIRECT])
        self.assertEqual(len(cfg_bad.warnings), 2)

    @patch("scrapers.http_client.get")
    def test_topjobs_preserves_ipv4_split_timeouts_and_binary_query_fidelity_across_backends(self, mock_get):
        listing_html = (
            "<html><body><table>"
            "<tr onclick=\"createAlert('1','AC1','JC1','EC1','x')\">"
            "<td><h1>TechCo</h1><h2>Associate Software Engineer</h2></td></tr>"
            "</table></body></html>"
        )
        detail_html = "<html><body><main><p>0-1 years experience required.</p></main></body></html>"

        def fake_get(url, headers=None, **kwargs):
            if "FA%3DSDQ" in url or "FA=SDQ" in url:
                return _FakeResp(status_code=200, text=listing_html, headers={"X-Relay-Mode": "cf-worker"})
            if "FA%3DHNS" in url or "FA=HNS" in url:
                return _FakeResp(status_code=200, text="<table></table>", headers={"X-Relay-Mode": "cf-worker"})
            return _FakeResp(status_code=200, text=detail_html, headers={"X-Relay-Mode": "cf-worker"})

        mock_get.side_effect = fake_get

        # Worker mode
        env_worker = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "secret-xyz",
            "EGRESS_STRATEGY": "worker_only",
        })
        with patch.dict(os.environ, env_worker, clear=False):
            scraper = TopJobsScraper(enable_itt=False, connect_timeout=9, read_timeout=19)
            jobs = scraper.scrape()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(scraper.last_diagnostic.egress_mode, http_client.EGRESS_CF_WORKER)
            for call in mock_get.call_args_list:
                self.assertTrue(call.args[0].startswith("https://relay.example.workers.dev?url="))
                self.assertEqual(call.kwargs["headers"]["X-Relay-Key"], "secret-xyz")
                self.assertEqual(call.kwargs["curl_options"], {CurlOpt.IPRESOLVE: int(CurlIpResolve.V4)})
            self.assertEqual(mock_get.call_args_list[0].kwargs["timeout"], (9, 19))
            self.assertEqual(mock_get.call_args_list[2].kwargs["timeout"], (9, 15))

        # VPS proxy mode with socks5h://
        mock_get.reset_mock()
        env_proxy = self._base_env({
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@198.51.100.5:1080",
            "EGRESS_STRATEGY": "vps_only",
        })
        with patch.dict(os.environ, env_proxy, clear=False):
            scraper = TopJobsScraper(enable_itt=False, connect_timeout=7, read_timeout=17)
            jobs = scraper.scrape()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(scraper.last_diagnostic.egress_mode, http_client.EGRESS_VPS_PROXY)
            for call in mock_get.call_args_list:
                self.assertEqual(
                    call.kwargs["proxies"],
                    {
                        "http": "socks5h://u:p@198.51.100.5:1080",
                        "https": "socks5h://u:p@198.51.100.5:1080",
                    },
                )
                self.assertEqual(call.kwargs["curl_options"], IPV4_CURL_OPTIONS)

        # Query string +/%20 preservation in Worker URL encoding
        mock_get.reset_mock()
        mock_get.side_effect = None
        mock_get.return_value = _FakeResp(status_code=200, content=b"\x89PNG\xff\xfe", text="")
        target = "https://xpress.jobs/api/jobs/searchJobs?page=1&keyword=entry+level&label=a%20b&sortBy=SortedCreateDate+DESC"
        with patch.dict(os.environ, env_worker, clear=False):
            res = http_client.execute_routed_get(target, portal_name="XpressJobs")
            sent_url = mock_get.call_args.args[0]
            self.assertIn("keyword%3Dentry%2Blevel", sent_url)
            self.assertIn("label%3Da%2520b", sent_url)
            self.assertIn("sortBy%3DSortedCreateDate%2BDESC", sent_url)
            self.assertEqual(res.response.content, b"\x89PNG\xff\xfe")

    @patch("scrapers.http_client.get")
    def test_automatic_failover_across_all_triggers_and_sticky_host_breaker(self, mock_get):
        dual_env = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "sec-1234",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@198.51.100.9:1080",
            "EGRESS_STRATEGY": "auto",
        })

        trigger_outcomes = [
            ("aws_elb_waf", _FakeResp(status_code=403, headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"})),
            ("cloudflare_waf", _FakeResp(status_code=403, headers={"Server": "cloudflare", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"})),
            ("relay_auth_error", _FakeResp(status_code=401, headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "auth_error"})),
            ("relay_target_rejected", _FakeResp(status_code=403, headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "target_rejected"})),
            ("relay_upstream_timeout", _FakeResp(status_code=524, headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "upstream_timeout"})),
            ("worker_5xx", _FakeResp(status_code=502, headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "upstream_error"})),
            ("relay_unreachable", http_client.ConnectionError("Failed to connect to worker")),
            ("connect_timeout", http_client.ConnectTimeout("curl: (28) Connection timed out")),
        ]

        for label, primary_outcome in trigger_outcomes:
            with self.subTest(trigger=label):
                http_client.reset_egress_state()
                mock_get.reset_mock()

                def side_effect(url, **kwargs):
                    if url.startswith("https://relay.example.workers.dev"):
                        if isinstance(primary_outcome, Exception):
                            raise primary_outcome
                        return primary_outcome
                    return _FakeResp(status_code=200, text="ok")

                mock_get.side_effect = side_effect
                with patch.dict(os.environ, dual_env, clear=False):
                    res = http_client.execute_routed_get(
                        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
                        portal_name="TopJobs",
                    )
                    self.assertEqual(res.egress_mode, http_client.EGRESS_VPS_PROXY)
                    self.assertEqual(res.response.status_code, 200)
                    self.assertIn(" -> vps_proxy(200)", res.egress_trail)
                    self.assertEqual(mock_get.call_count, 2)

                    # Sticky circuit breaker routes subsequent request on same host straight to vps_proxy
                    res2 = http_client.execute_routed_get(
                        "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=HNS",
                        portal_name="TopJobs",
                    )
                    self.assertEqual(res2.egress_mode, http_client.EGRESS_VPS_PROXY)
                    self.assertEqual(mock_get.call_count, 3)  # only 1 new call!
                    self.assertEqual(
                        http_client.get_sticky_backend_for_host("www.topjobs.lk"),
                        http_client.EGRESS_VPS_PROXY,
                    )

        # Reverse order: vps_then_worker triggers on proxy_auth_error, proxy_timeout, proxy_connect_error
        vps_triggers = [
            ("proxy_auth_error", _FakeResp(status_code=407, headers={})),
            ("proxy_timeout", http_client.ProxyError("proxy connect timed out")),
            ("proxy_connect_error", http_client.ProxyError("Could not resolve proxy host")),
        ]
        for label, proxy_outcome in vps_triggers:
            with self.subTest(vps_trigger=label):
                http_client.reset_egress_state()
                mock_get.reset_mock()

                def side_effect(url, **kwargs):
                    if "proxies" in kwargs:
                        if isinstance(proxy_outcome, Exception):
                            raise proxy_outcome
                        return proxy_outcome
                    return _FakeResp(status_code=200, text="ok", headers={"X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "200"})

                mock_get.side_effect = side_effect
                rev_env = {**dual_env, "EGRESS_STRATEGY": "vps_then_worker"}
                with patch.dict(os.environ, rev_env, clear=False):
                    res = http_client.execute_routed_get(
                        "https://xpress.jobs/api/jobs/organizationJobs?page=1",
                        portal_name="HNB",
                    )
                    self.assertEqual(res.egress_mode, http_client.EGRESS_CF_WORKER)
                    self.assertIn(" -> cf_worker_relay(200)", res.egress_trail)
                    self.assertEqual(mock_get.call_count, 2)

    @patch("scrapers.http_client.get")
    def test_no_failover_on_200_or_origin_404_and_double_failure_not_pinned(self, mock_get):
        dual_env = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "sec-1234",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@198.51.100.9:1080",
            "EGRESS_STRATEGY": "auto",
        })

        # Origin 404 must NOT trigger failover
        mock_get.return_value = _FakeResp(
            status_code=404,
            headers={"Server": "nginx", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "404"},
        )
        with patch.dict(os.environ, dual_env, clear=False):
            res = http_client.execute_routed_get(
                "https://xpress.jobs/jobs/view/999999", portal_name="XpressJobs"
            )
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(res.egress_mode, http_client.EGRESS_CF_WORKER)
        self.assertEqual(res.response.status_code, 404)

        # Double failure records full trail and does NOT pin failed secondary
        http_client.reset_egress_state()
        mock_get.reset_mock()

        def double_fail(url, **kwargs):
            if url.startswith("https://relay.example.workers.dev"):
                return _FakeResp(
                    status_code=403,
                    headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
                )
            raise http_client.ProxyError("proxy connect timed out")

        mock_get.side_effect = double_fail
        with patch.dict(os.environ, dual_env, clear=False):
            res = http_client.execute_routed_get(
                "https://xpress.jobs/api/jobs/organizationJobs?page=1", portal_name="HNB"
            )
        self.assertEqual(mock_get.call_count, 2)
        self.assertIsNotNone(res.exc)
        self.assertEqual(
            res.egress_trail,
            "cf_worker_relay(403 aws_elb_waf) -> vps_proxy(proxy_timeout)",
        )
        self.assertIsNone(http_client.get_sticky_backend_for_host("xpress.jobs"))

    @patch("scrapers.http_client.get")
    def test_thread_safety_under_concurrent_portals(self, mock_get):
        def fake_get(url, **kwargs):
            if url.startswith("https://relay.example.workers.dev"):
                return _FakeResp(status_code=403, headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"})
            return _FakeResp(status_code=200, text="[]", json_data=[])

        mock_get.side_effect = fake_get
        env = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "sec-concurrent",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@198.51.100.7:1080",
        })
        with patch.dict(os.environ, env, clear=False):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                futs = []
                for _ in range(4):
                    futs.append(
                        pool.submit(
                            http_client.execute_routed_get,
                            "https://xpress.jobs/api/jobs/searchJobs?page=1",
                            portal_name="XpressJobs",
                        )
                    )
                    futs.append(
                        pool.submit(
                            http_client.execute_routed_get,
                            "https://api.rooster.jobs/search",
                            portal_name="Rooster",
                        )
                    )
                results = [f.result() for f in futs]

            xpress_modes = [r.egress_mode for i, r in enumerate(results) if i % 2 == 0]
            rooster_modes = [r.egress_mode for i, r in enumerate(results) if i % 2 == 1]
            self.assertTrue(all(m == http_client.EGRESS_VPS_PROXY for m in xpress_modes))
            self.assertTrue(all(m == http_client.EGRESS_DIRECT for m in rooster_modes))

    @patch("scrapers.http_client.get")
    def test_xpressjobs_fail_fast_after_exhausted_initial_aws_elb_waf_403(self, mock_get):
        # Single/direct path: 1 request total instead of 9
        mock_get.return_value = _FakeResp(
            status_code=403,
            headers={"Server": "awselb/2.0", "Content-Type": "text/html"},
            text="<html><h1>403 Forbidden</h1></html>",
        )
        with patch.dict(os.environ, self._base_env(), clear=False):
            xp = XpressJobsScraper(max_recent_pages=3)
            with self.assertLogs(xp.logger.name, level="WARNING") as cm:
                jobs = xp.scrape()
        self.assertEqual(jobs, [])
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(xp.last_diagnostic.status, STATUS_NETWORK_ERROR)
        self.assertEqual(xp.last_diagnostic.error_diagnostic.blocker_class, BLOCKER_AWS_ELB_WAF)
        self.assertIn("aborted 8 remaining queries", xp.last_diagnostic.error_diagnostic.partial_context)
        self.assertTrue(any("aborted 8 remaining queries" in line for line in cm.output))

        # Dual backend where BOTH return aws_elb_waf 403: 2 HTTP calls for query 1, 0 for queries 2..9
        http_client.reset_egress_state()
        mock_get.reset_mock()
        dual_env = self._base_env({
            "EGRESS_RELAY_URL": "https://relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": "sec-xp",
            "PORTAL_EGRESS_PROXY_URL": "socks5h://u:p@198.51.100.11:1080",
        })
        mock_get.return_value = _FakeResp(
            status_code=403,
            headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
            text="<html><h1>403 Forbidden</h1></html>",
        )
        with patch.dict(os.environ, dual_env, clear=False):
            xp2 = XpressJobsScraper(max_recent_pages=3)
            jobs2 = xp2.scrape()
        self.assertEqual(jobs2, [])
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(
            xp2.last_diagnostic.egress_trail,
            "cf_worker_relay(403 aws_elb_waf) -> vps_proxy(403 aws_elb_waf)",
        )

        # Dual backend where Worker gets 403 but VPS proxy succeeds 200 -> scrapes normally (no abort)
        http_client.reset_egress_state()
        mock_get.reset_mock()

        def failover_ok(url, **kwargs):
            if url.startswith("https://relay.example.workers.dev"):
                return _FakeResp(
                    status_code=403,
                    headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
                )
            return _FakeResp(
                status_code=200,
                json_data=[{"jobId": 101, "jobTitle": "Software Engineering Intern", "organizationName": "Acme"}],
                headers={"Server": "nginx"},
            )

        mock_get.side_effect = failover_ok
        with patch.dict(os.environ, dual_env, clear=False):
            xp3 = XpressJobsScraper(max_recent_pages=1)
            jobs3 = xp3.scrape()
        self.assertEqual(len(jobs3), 1)
        self.assertEqual(xp3.last_diagnostic.status, STATUS_OK)
        self.assertEqual(xp3.last_diagnostic.egress_mode, http_client.EGRESS_VPS_PROXY)
        self.assertEqual(
            xp3.last_diagnostic.egress_trail,
            "cf_worker_relay(403 aws_elb_waf) -> vps_proxy(200)",
        )

    def test_all_7_new_egress_blocker_classes_and_relayed_upstream_classification(self):
        self.assertEqual(len(EGRESS_BLOCKER_CLASSES), 7)
        self.assertTrue(EGRESS_BLOCKER_CLASSES.issubset(ALL_BLOCKER_CLASSES))

        self.assertEqual(
            classify_blocker(
                http_status=401,
                headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "auth_error"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_RELAY_AUTH_ERROR,
        )
        self.assertEqual(
            classify_blocker(
                http_status=403,
                headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "target_rejected"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_RELAY_TARGET_REJECTED,
        )
        self.assertEqual(
            classify_blocker(
                http_status=524,
                headers={"X-Relay-Mode": "cf-worker", "X-Relay-Error": "upstream_timeout"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_RELAY_UPSTREAM_TIMEOUT,
        )
        self.assertEqual(
            classify_blocker(
                http_status=522,
                headers={"X-Relay-Mode": "cf-worker"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_RELAY_UPSTREAM_TIMEOUT,
        )
        self.assertEqual(
            classify_blocker(
                exc=http_client.ConnectionError("DNS fail"),
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_RELAY_UNREACHABLE,
        )
        self.assertEqual(
            classify_blocker(
                http_status=407,
                headers={},
                egress_backend=http_client.EGRESS_VPS_PROXY,
            ),
            BLOCKER_PROXY_AUTH_ERROR,
        )
        self.assertEqual(
            classify_blocker(
                exc=http_client.ProxyError("Could not resolve proxy"),
                egress_backend=http_client.EGRESS_VPS_PROXY,
            ),
            BLOCKER_PROXY_CONNECT_ERROR,
        )
        self.assertEqual(
            classify_blocker(
                exc=http_client.ProxyError("Proxy connect timed out (curl: (28))"),
                egress_backend=http_client.EGRESS_VPS_PROXY,
            ),
            BLOCKER_PROXY_TIMEOUT,
        )
        # Relayed upstream 403 preserves aws_elb_waf / origin_nginx
        self.assertEqual(
            classify_blocker(
                http_status=403,
                headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_AWS_ELB_WAF,
        )
        self.assertEqual(
            classify_blocker(
                http_status=403,
                headers={"Server": "nginx/1.18.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
                egress_backend=http_client.EGRESS_CF_WORKER,
            ),
            BLOCKER_ORIGIN_NGINX,
        )

    def test_reporting_and_zero_secret_credential_or_host_leakage(self):
        relay_secret = "ULTRA_SECRET_RELAY_KEY_998877"
        relay_host = "my-private-relay-99.example.workers.dev"
        relay_url = f"https://{relay_host}"
        proxy_url = "socks5h://secretuser:secretpass@1.2.3.4:1080"
        probes_json = json.dumps([
            {
                "backend": "cf_worker_relay",
                "target": "www.topjobs.lk",
                "http_status": "200",
                "elapsed_s": "0.420",
                "server": "Apache",
                "outcome": "ok",
            },
            {
                "backend": "vps_proxy",
                "target": "xpress.jobs",
                "http_status": "200",
                "elapsed_s": "0.310",
                "server": "nginx",
                "outcome": "ok",
            },
        ])

        env = self._base_env({
            "EGRESS_RELAY_URL": relay_url,
            "EGRESS_RELAY_SECRET": relay_secret,
            "PORTAL_EGRESS_PROXY_URL": proxy_url,
            "EGRESS_STRATEGY": "auto",
            "EGRESS_BACKEND_PROBES_JSON": probes_json,
        })

        with patch.dict(os.environ, env, clear=False):
            loaded_probes = load_egress_backend_probes()
            self.assertEqual(len(loaded_probes), 2)
            cfg_summary = load_egress_config_summary()
            self.assertIn("cf_worker_relay", cfg_summary.active_backends)
            self.assertIn("vps_proxy", cfg_summary.active_backends)

            # Simulate an exception leaking secret, header, proxy URI, and private Worker host
            leaking_exc = http_client.ProxyError(
                f"Failed proxy {proxy_url} after {relay_url} X-Relay-Key: {relay_secret}"
            )
            ed = build_error_diagnostic(
                portal_name="HNB",
                error_category=STATUS_NETWORK_ERROR,
                exc=leaking_exc,
                url="https://xpress.jobs/api/jobs/organizationJobs?page=1",
                egress_mode=http_client.EGRESS_VPS_PROXY,
                egress_trail="cf_worker_relay(403 aws_elb_waf) -> vps_proxy(proxy_connect_error)",
            )
            self.assertEqual(ed.blocker_class, BLOCKER_PROXY_CONNECT_ERROR)

            diag_hnb = PortalDiagnostic(
                portal_name="HNB",
                status=STATUS_NETWORK_ERROR,
                http_status=None,
                egress_mode=http_client.EGRESS_VPS_PROXY,
                egress_trail="cf_worker_relay(403 aws_elb_waf) -> vps_proxy(proxy_connect_error)",
                message=ed.summary,
                error_diagnostic=ed,
            )
            diag_topjobs = PortalDiagnostic(
                portal_name="TopJobs",
                status=STATUS_OK,
                http_status=200,
                raw_count=10,
                matched_internships=2,
                egress_mode=http_client.EGRESS_CF_WORKER,
                egress_trail="cf_worker_relay(200)",
            )
            log_line = diag_hnb.format_line()
            self.assertIn("egress=vps_proxy", log_line)
            self.assertIn("trail=cf_worker_relay(403 aws_elb_waf) -> vps_proxy(proxy_connect_error)", log_line)

            now = datetime.now(timezone.utc)
            report = RunDiagnosticReport(
                started_at=now,
                ended_at=now,
                duration_seconds=4.2,
                total_jobs=2,
                new_jobs=1,
                portal_diagnostics=[diag_hnb, diag_topjobs],
                run_log=f"Leaked line {proxy_url} X-Relay-Key={relay_secret} {relay_url}\n",
                egress_summary=RunnerEgressSummary(
                    ip_masked="20.10.5.x", country="US", region="VA", org="AS8075", available=True
                ),
                egress_backend_probes=loaded_probes,
                egress_config_summary=cfg_summary,
            )

            discord_payload = build_discord_payload(report)
            html_out = format_html_run_summary(report)

            # Discord limits strictly respected
            self.assertLessEqual(compute_payload_embeds_total_chars(discord_payload), DISCORD_MAX_EMBED_TOTAL)
            for emb in discord_payload["embeds"]:
                for fld in emb.get("fields", []):
                    self.assertLessEqual(len(fld["value"]), DISCORD_MAX_FIELD_VALUE_LEN)

            discord_blob = json.dumps(discord_payload)
            for surface in (log_line, discord_blob, html_out):
                self.assertIn("vps_proxy", surface)
                for forbidden in (
                    relay_secret,
                    relay_host,
                    relay_url,
                    proxy_url,
                    "secretuser",
                    "secretpass",
                    "1.2.3.4",
                ):
                    self.assertNotIn(forbidden, surface)

            self.assertIn("Egress Backend Probes", html_out)
            self.assertIn("Egress Backend Probes", discord_blob)
            self.assertIn("cf_worker_relay", html_out)

            # Generic credentialed proxy URI redaction even when env var is unset
            with patch.dict(os.environ, self._base_env(), clear=False):
                scrubbed = redact_text(
                    "curl failed via socks5h://otheruser:otherpass@5.6.7.8:9999 X-Relay-Key: adhoc-secret"
                )
                self.assertNotIn("otheruser", scrubbed)
                self.assertNotIn("otherpass", scrubbed)
                self.assertNotIn("5.6.7.8", scrubbed)
                self.assertNotIn("adhoc-secret", scrubbed)


if __name__ == "__main__":
    unittest.main()
