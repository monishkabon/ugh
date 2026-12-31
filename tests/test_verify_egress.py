import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scrapers import http_client
from scripts import verify_egress
from tests.test_error_diagnostics import extract_workflow_steps

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "scrape.yml"


class _FakeVerifyResp:
    def __init__(self, status_code=200, headers=None, text="", json_data=None):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.text = text
        self._json_data = json_data

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)


def _ok_getter(url, headers=None, **kwargs):
    if "ipinfo.io/json" in url:
        return _FakeVerifyResp(
            status_code=200,
            json_data={"ip": "139.59.220.42", "country": "SG", "region": "Singapore", "org": "AS14061 DigitalOcean"},
        )
    if "topjobs.lk" in url or "topjobs.lk" in url.replace("%2F", "/"):
        return _FakeVerifyResp(
            status_code=200,
            headers={"Server": "Apache"},
            text="<html><table><tr onclick=\"createAlert('1','A','B','C','x')\"></tr></table></html>",
        )
    if "organizationJobs" in url:
        return _FakeVerifyResp(
            status_code=200,
            headers={"Server": "nginx/1.18.0"},
            json_data={"jobs": [{"jobId": 1, "jobTitle": "Software Intern"}]},
        )
    if "searchJobs" in url:
        return _FakeVerifyResp(
            status_code=200,
            headers={"Server": "nginx/1.18.0"},
            json_data=[{"jobId": 2, "jobTitle": "Junior Engineer"}],
        )
    return _FakeVerifyResp(status_code=404, text="not found")


class TestVerifyEgressCLI(unittest.TestCase):
    """Offline tests for scripts/verify_egress.py across direct, worker, vps-proxy, and all modes."""

    def test_direct_mode_passes_and_masks_ip(self):
        report = verify_egress.run_verification(
            mode="direct",
            env={},
            getter=_ok_getter,
            mask_ip=True,
        )
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(len(report.modes), 1)
        self.assertTrue(report.modes[0].all_passed)
        self.assertIn("139.59.220.x", report.modes[0].egress_info)
        self.assertNotIn("139.59.220.42", report.modes[0].egress_info)
        rendered = verify_egress.format_verification_report(report)
        self.assertIn("Overall Pre-Flight Verdict: PASS (exit=0)", rendered)

    def test_direct_mode_fails_on_403_awselb_or_connect_timeout(self):
        def blocked_getter(url, headers=None, **kwargs):
            if "ipinfo.io/json" in url:
                return _FakeVerifyResp(status_code=200, json_data={"ip": "20.1.2.3", "country": "US"})
            if "topjobs.lk" in url:
                raise http_client.ConnectTimeout("curl: (28) Connection timed out")
            return _FakeVerifyResp(status_code=403, headers={"Server": "awselb/2.0"}, text="<h1>403</h1>")

        report = verify_egress.run_verification(mode="direct", env={}, getter=blocked_getter)
        self.assertEqual(report.exit_code, 1)
        self.assertFalse(report.modes[0].all_passed)
        blockers = {c.target_label: c.blocker_class for c in report.modes[0].checks}
        self.assertEqual(blockers["topjobs_sdq"], "connect_timeout")
        self.assertEqual(blockers["xpress_org"], "aws_elb_waf")

    def test_worker_and_vps_proxy_modes_and_secret_redaction(self):
        relay_secret = "SUPER_SECRET_CLI_TOKEN_111"
        proxy_url = "socks5h://cliuser:clipass@198.51.100.44:1080"
        env = {
            "EGRESS_RELAY_URL": "https://cli-relay.example.workers.dev",
            "EGRESS_RELAY_SECRET": relay_secret,
            "PORTAL_EGRESS_PROXY_URL": proxy_url,
        }

        def mixed_getter(url, headers=None, **kwargs):
            # Worker blocked with aws_elb_waf 403; direct blocked; VPS proxy returns 200
            if url.startswith("https://cli-relay.example.workers.dev"):
                return _FakeVerifyResp(
                    status_code=403,
                    headers={"Server": "awselb/2.0", "X-Relay-Mode": "cf-worker", "X-Relay-Upstream-Status": "403"},
                )
            if "proxies" in kwargs:
                return _ok_getter(url, headers=headers, **kwargs)
            if "ipinfo.io/json" in url:
                return _FakeVerifyResp(status_code=200, json_data={"ip": "20.1.2.3", "country": "US"})
            return _FakeVerifyResp(status_code=403, headers={"Server": "awselb/2.0"})

        with patch.dict(os.environ, env, clear=False):
            report_all = verify_egress.run_verification(mode="all", env=env, getter=mixed_getter, mask_ip=True)
            self.assertEqual(report_all.exit_code, 0)
            by_mode = {m.mode: m for m in report_all.modes}
            self.assertFalse(by_mode["direct"].all_passed)
            self.assertFalse(by_mode["worker"].all_passed)
            self.assertTrue(by_mode["vps-proxy"].all_passed)

            output = verify_egress.format_verification_report(report_all)
            for secret_val in (relay_secret, proxy_url, "cliuser", "clipass", "198.51.100.44", "cli-relay.example.workers.dev"):
                self.assertNotIn(secret_val, output)

            # Worker-only fails when Worker is blocked
            report_worker_only = verify_egress.run_verification(mode="worker", env=env, getter=mixed_getter)
            self.assertEqual(report_worker_only.exit_code, 1)

        # Unconfigured mode returns exit 1 cleanly
        report_missing = verify_egress.run_verification(mode="vps-proxy", env={}, getter=_ok_getter)
        self.assertEqual(report_missing.exit_code, 1)
        self.assertTrue(bool(report_missing.modes[0].skipped_reason))


class TestWorkflowEgressAndSelfHostedContracts(unittest.TestCase):
    """Offline contract tests for .github/workflows/scrape.yml runner switching, probes, and invariants."""

    def test_workflow_runner_switching_probes_and_invariants(self):
        raw = WORKFLOW_PATH.read_text(encoding="utf-8")

        # Validate YAML syntax cleanly if PyYAML is installed
        try:
            import yaml  # type: ignore

            parsed = yaml.safe_load(raw)
            self.assertIsInstance(parsed, dict)
            self.assertIn("jobs", parsed)
            self.assertIn("scrape", parsed["jobs"])
        except ImportError:
            pass

        # Runner targeting & self-hosted support
        self.assertIn("runner_target:", raw)
        self.assertIn("SCRAPER_RUNNER_MODE", raw)
        self.assertIn('["self-hosted","linux","vps-sg"]', raw)
        self.assertIn("ubuntu-latest", raw)
        self.assertIn(".venv-scraper", raw)
        self.assertIn("Clean stale temporary artifacts (self-hosted)", raw)

        # Discord-only reporting policy preserved (Q2=A)
        self.assertNotIn("GITHUB_STEP_SUMMARY", raw)

        # Step ordering invariants preserved
        steps = extract_workflow_steps(raw)
        names = [s["name"] for s in steps]
        topjobs_probe_idx = names.index("Probe TopJobs IPv4/IPv6 connectivity")
        backend_probe_idx = names.index("Probe egress backends")
        egress_idx = names.index("Log runner egress telemetry")
        run_idx = names.index("Run scraper")

        self.assertLess(topjobs_probe_idx, backend_probe_idx)
        self.assertLess(backend_probe_idx, egress_idx)
        self.assertEqual(egress_idx + 1, run_idx)

        # Direct TopJobs probe and ipinfo egress steps remain secret-free
        self.assertNotIn("secrets.", steps[topjobs_probe_idx]["raw"])
        self.assertNotIn("secrets.", steps[egress_idx]["raw"])

        # Backend probe step skips self_hosted and exports EGRESS_BACKEND_PROBES_JSON
        backend_step = steps[backend_probe_idx]
        self.assertIn("self_hosted", backend_step["if"])
        self.assertIn("EGRESS_BACKEND_PROBES_JSON", backend_step["run"])

        # Run scraper receives all egress secrets/variables
        run_step_raw = steps[run_idx]["raw"]
        for var_name in (
            "EGRESS_RELAY_URL",
            "EGRESS_RELAY_SECRET",
            "PORTAL_EGRESS_PROXY_URL",
            "EGRESS_STRATEGY",
            "EGRESS_ROUTED_PORTALS",
        ):
            self.assertIn(var_name, run_step_raw)


if __name__ == "__main__":
    unittest.main()
