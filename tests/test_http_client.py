import os
import unittest
from unittest.mock import MagicMock, patch

import requests as legacy_requests
from curl_cffi import requests as cffi_requests

from config.settings import DEFAULT_HEADERS
from scrapers import http_client


class TestHttpClient(unittest.TestCase):
    """Offline unit tests for scrapers.http_client contract."""

    def test_default_headers_omit_browser_identity_headers(self):
        lower_keys = {k.lower() for k in DEFAULT_HEADERS}
        self.assertNotIn("user-agent", lower_keys)
        self.assertFalse(any(k.startswith("sec-ch-ua") for k in lower_keys))
        self.assertIn("accept", lower_keys)
        self.assertIn("accept-language", lower_keys)

    def test_resolve_impersonate_precedence(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCRAPER_IMPERSONATE", None)
            self.assertEqual(http_client.resolve_impersonate(), "chrome")
            self.assertEqual(http_client.resolve_impersonate("chrome154"), "chrome154")
            self.assertEqual(http_client.resolve_impersonate("  safari18_0  "), "safari18_0")
            self.assertEqual(http_client.resolve_impersonate("   "), "chrome")

        with patch.dict(os.environ, {"SCRAPER_IMPERSONATE": "chrome154"}, clear=False):
            self.assertEqual(http_client.resolve_impersonate(), "chrome154")
            self.assertEqual(http_client.resolve_impersonate("chrome136"), "chrome136")

    def test_sanitize_headers_strips_user_agent_and_sec_ch_ua_case_insensitively(self):
        raw = {
            "User-Agent": "Mozilla/5.0 Chrome/134.0.0.0",
            "user-agent": "stale-ua",
            "Sec-CH-UA": '"Chromium";v="134"',
            "sec-ch-ua-mobile": "?0",
            "SEC-CH-UA-PLATFORM": '"macOS"',
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Referer": "https://example.com/",
            "Origin": "https://example.com",
            "ora-irc-language": "en",
        }
        cleaned = http_client.sanitize_headers(raw)
        self.assertEqual(
            cleaned,
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Referer": "https://example.com/",
                "Origin": "https://example.com",
                "ora-irc-language": "en",
            },
        )
        # Default headers returned when headers=None
        default_cleaned = http_client.sanitize_headers(None)
        self.assertEqual(default_cleaned, DEFAULT_HEADERS)
        self.assertIsNot(default_cleaned, DEFAULT_HEADERS)

    @patch("scrapers.http_client.cffi_requests.Session")
    def test_create_session_passes_impersonate_and_sanitized_headers(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session.headers = {}
        mock_session_cls.return_value = mock_session

        with patch.dict(os.environ, {"SCRAPER_IMPERSONATE": "chrome154"}, clear=False):
            session = http_client.create_session(
                headers={
                    "User-Agent": "Mozilla/5.0 Chrome/134.0.0.0",
                    "sec-ch-ua": '"Chrome";v="134"',
                    "Referer": "https://www.virtusa.com/careers/job-search/global/en",
                }
            )

        self.assertIs(session, mock_session)
        mock_session_cls.assert_called_once_with(impersonate="chrome154")
        self.assertEqual(
            mock_session.headers,
            {"Referer": "https://www.virtusa.com/careers/job-search/global/en"},
        )

    @patch("scrapers.http_client.cffi_requests.get")
    def test_get_forwards_impersonate_sanitized_headers_and_tuple_timeout(self, mock_cffi_get):
        sentinel = MagicMock(status_code=200)
        mock_cffi_get.return_value = sentinel

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCRAPER_IMPERSONATE", None)
            resp = http_client.get(
                "https://softsora.com/careers/",
                headers={"User-Agent": "Chrome/134.0.0.0", "Accept": "text/html"},
                timeout=(10, 20),
            )

        self.assertIs(resp, sentinel)
        mock_cffi_get.assert_called_once_with(
            "https://softsora.com/careers/",
            headers={"Accept": "text/html"},
            impersonate="chrome",
            timeout=(10, 20),
        )

    @patch("scrapers.http_client.cffi_requests.get")
    def test_get_forwards_curl_options_only_when_provided(self, mock_cffi_get):
        from curl_cffi.const import CurlIpResolve, CurlOpt

        sentinel = MagicMock(status_code=200)
        mock_cffi_get.return_value = sentinel
        opts = {CurlOpt.IPRESOLVE: int(CurlIpResolve.V4)}

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCRAPER_IMPERSONATE", None)
            resp = http_client.get(
                "https://softsora.com/careers",
                headers={"Accept": "text/html"},
                timeout=(15, 30),
                curl_options=opts,
            )

        self.assertIs(resp, sentinel)
        mock_cffi_get.assert_called_once_with(
            "https://softsora.com/careers",
            headers={"Accept": "text/html"},
            impersonate="chrome",
            timeout=(15, 30),
            curl_options=opts,
        )

        mock_cffi_get.reset_mock()
        http_client.get("https://example.com", headers={"Accept": "text/html"}, curl_options=None)
        self.assertNotIn("curl_options", mock_cffi_get.call_args.kwargs)

    @patch("scrapers.http_client.cffi_requests.post")
    def test_post_forwards_impersonate_sanitized_headers_and_json(self, mock_cffi_post):
        sentinel = MagicMock(status_code=200)
        mock_cffi_post.return_value = sentinel

        resp = http_client.post(
            "https://api.rooster.jobs/jobSearch/jobs/search",
            headers={"User-Agent": "Chrome/134.0.0.0", "Content-Type": "application/json"},
            json={"query": ["intern"]},
            impersonate="chrome154",
            timeout=15,
        )

        self.assertIs(resp, sentinel)
        mock_cffi_post.assert_called_once_with(
            "https://api.rooster.jobs/jobSearch/jobs/search",
            headers={"Content-Type": "application/json"},
            impersonate="chrome154",
            json={"query": ["intern"]},
            timeout=15,
        )

    def test_exception_aliases_match_curl_cffi_and_do_not_inherit_legacy_requests(self):
        self.assertIs(http_client.RequestException, cffi_requests.exceptions.RequestException)
        self.assertIs(http_client.HTTPError, cffi_requests.exceptions.HTTPError)
        self.assertIs(http_client.ConnectTimeout, cffi_requests.exceptions.ConnectTimeout)
        self.assertTrue(issubclass(http_client.HTTPError, http_client.RequestException))
        self.assertTrue(issubclass(http_client.ConnectTimeout, http_client.RequestException))
        self.assertFalse(
            issubclass(http_client.RequestException, legacy_requests.exceptions.RequestException)
        )

        fake_resp = MagicMock(status_code=503)
        err = http_client.HTTPError("HTTP 503", response=fake_resp)
        self.assertIs(err.response, fake_resp)


if __name__ == "__main__":
    unittest.main()
