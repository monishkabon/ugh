"""Test package initialization ensuring diagnostic logs stay isolated from production logs."""
import atexit
import logging
from logging.handlers import RotatingFileHandler
import os
import shutil
import tempfile

_TEST_LOG_DIR = tempfile.mkdtemp(prefix="scraper_test_logs_")
_TEST_LOG_FILE = os.path.join(_TEST_LOG_DIR, "scraper.log")
os.environ["SCRAPER_LOG_FILE"] = _TEST_LOG_FILE


def _cleanup_test_logging() -> None:
    root_logger = logging.getLogger()
    abs_test_dir = os.path.abspath(_TEST_LOG_DIR)
    for handler in list(root_logger.handlers):
        if isinstance(handler, RotatingFileHandler):
            base_file = os.path.abspath(getattr(handler, "baseFilename", ""))
            if base_file.startswith(abs_test_dir):
                root_logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
    shutil.rmtree(_TEST_LOG_DIR, ignore_errors=True)


atexit.register(_cleanup_test_logging)
