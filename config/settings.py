import os
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEEN_JOBS_FILE = os.getenv("SEEN_JOBS_FILE", os.path.join(BASE_DIR, "seenjobs.txt"))
JOB_HISTORY_FILE = os.getenv("JOB_HISTORY_FILE", os.path.join(BASE_DIR, "job_history.jsonl"))

# Notification credentials and reporting configuration
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")
NOTIFY_EMAIL = os.getenv("NOTIFY_EMAIL", "")
TREND_REPORT_EMAIL = os.getenv("TREND_REPORT_EMAIL", "")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
DISCORD_REPORT_MODE = (os.getenv("DISCORD_REPORT_MODE", "always") or "").strip().lower() or "always"

# Matching strictness, portal toggles, and HTTP browser impersonation
STRICT_ROLE_MATCH = os.getenv("STRICT_ROLE_MATCH", "true").lower() == "true"
ENABLE_VIRTUSA_SCRAPER = os.getenv("ENABLE_VIRTUSA_SCRAPER", "false").strip().lower() in ("1", "true", "yes")
ENABLE_TOPJOBS_ITT = os.getenv("ENABLE_TOPJOBS_ITT", "false").strip().lower() in ("1", "true", "yes")
SCRAPER_IMPERSONATE = (os.getenv("SCRAPER_IMPERSONATE", "chrome") or "").strip() or "chrome"

# Logging, timeout, and detail-fetch limits
SCRAPER_LOG_FILE = os.getenv("SCRAPER_LOG_FILE", os.path.join(BASE_DIR, "logs", "scraper.log"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
DEFAULT_MAX_DETAIL_FETCHES = int(os.getenv("MAX_DETAIL_FETCHES", "40"))


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        return value if value > 0 else default
    except ValueError:
        return default


TOPJOBS_CONNECT_TIMEOUT = _env_int("TOPJOBS_CONNECT_TIMEOUT", 10)
TOPJOBS_READ_TIMEOUT = _env_int("TOPJOBS_READ_TIMEOUT", 20)

# Standard HTTP headers for impersonated scraping
# Omit User-Agent and sec-ch-ua* so curl_cffi aligns headers with its active TLS/HTTP2 fingerprint.
DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
