"""Append-only JSON Lines storage for unique job posting first observations."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from typing import Iterable, List, Optional

from config.settings import JOB_HISTORY_FILE
from models.job import Job
from utils.role_categories import VALID_ROLE_CATEGORIES, classify_role_category

logger = logging.getLogger(__name__)


class JobHistoryError(Exception):
    """Raised when job observation history cannot be read, validated, or written."""


def _parse_utc_timestamp(raw_value: object) -> datetime:
    """Parse an ISO-8601 timestamp and require an explicit timezone offset."""
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise JobHistoryError("Observation 'first_seen_at' must be a non-empty ISO-8601 string.")
    text = raw_value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise JobHistoryError(f"Invalid 'first_seen_at' timestamp: {raw_value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise JobHistoryError(f"Observation 'first_seen_at' must be timezone-aware: {raw_value!r}")
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class JobObservation:
    """Immutable first-observed analytics record for a unique relevant job posting."""

    job_id: str
    title: str
    company: str
    url: str
    source: str
    role_category: str
    first_seen_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise JobHistoryError("Observation 'job_id' must be a non-empty string.")
        if not isinstance(self.title, str) or not self.title.strip():
            raise JobHistoryError("Observation 'title' must be a non-empty string.")
        for field_name in ("company", "url", "source"):
            value = getattr(self, field_name)
            if not isinstance(value, str):
                raise JobHistoryError(f"Observation '{field_name}' must be a string.")
        if self.role_category not in VALID_ROLE_CATEGORIES:
            raise JobHistoryError(f"Invalid 'role_category': {self.role_category!r}")
        if (
            not isinstance(self.first_seen_at, datetime)
            or self.first_seen_at.tzinfo is None
            or self.first_seen_at.utcoffset() is None
        ):
            raise JobHistoryError("Observation 'first_seen_at' must be a timezone-aware datetime.")

    def to_dict(self) -> dict:
        """Serialize observation to a JSON-compatible dictionary."""
        return {
            "job_id": self.job_id,
            "title": self.title,
            "company": self.company,
            "url": self.url,
            "source": self.source,
            "role_category": self.role_category,
            "first_seen_at": self.first_seen_at.astimezone(timezone.utc).isoformat(),
        }

    @classmethod
    def from_dict(cls, data: object) -> "JobObservation":
        """Validate and construct a JobObservation from a parsed JSON object."""
        if not isinstance(data, dict):
            raise JobHistoryError("History line must decode to a JSON object.")

        required_fields = (
            "job_id",
            "title",
            "company",
            "url",
            "source",
            "role_category",
            "first_seen_at",
        )
        missing = [f for f in required_fields if f not in data]
        if missing:
            raise JobHistoryError(f"Observation missing required field(s): {', '.join(missing)}")

        return cls(
            job_id=data["job_id"],
            title=data["title"],
            company=data["company"],
            url=data["url"],
            source=data["source"],
            role_category=data["role_category"],
            first_seen_at=_parse_utc_timestamp(data["first_seen_at"]),
        )


def load_job_history(file_path: str = JOB_HISTORY_FILE) -> List[JobObservation]:
    """Load validated job observations from JSON Lines storage."""
    if not file_path or not isinstance(file_path, str):
        raise JobHistoryError("Job history file path must be a non-empty string.")
    if not os.path.exists(file_path):
        logger.info(f"No existing job history file found at {file_path}. Starting fresh.")
        return []
    if os.path.isdir(file_path):
        raise JobHistoryError(f"Job history path is a directory, not a file: {file_path}")

    observations: List[JobObservation] = []
    seen_ids = set()
    try:
        with open(file_path, "r", encoding="utf-8") as handle:
            for line_num, raw_line in enumerate(handle, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    payload = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise JobHistoryError(
                        f"Malformed JSON in job history {file_path} at line {line_num}: {exc}"
                    ) from exc
                obs = JobObservation.from_dict(payload)
                if obs.job_id in seen_ids:
                    logger.warning(
                        f"Duplicate job_id {obs.job_id} found in {file_path} at line {line_num}; keeping first observation."
                    )
                    continue
                seen_ids.add(obs.job_id)
                observations.append(obs)
    except JobHistoryError:
        raise
    except OSError as exc:
        raise JobHistoryError(f"Unable to read job history file {file_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise JobHistoryError(f"Unable to decode job history file {file_path}: {exc}") from exc

    logger.info(f"Loaded {len(observations)} unique job observations from {file_path}")
    return observations


def record_job_observations(
    jobs: Iterable[Job],
    file_path: str = JOB_HISTORY_FILE,
    observed_at: Optional[datetime] = None,
) -> List[JobObservation]:
    """Append first-seen observations for jobs not yet present in job history."""
    if observed_at is None:
        timestamp = datetime.now(timezone.utc)
    else:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise JobHistoryError("observed_at must be timezone-aware.")
        timestamp = observed_at.astimezone(timezone.utc)

    existing = load_job_history(file_path)
    seen_ids = {obs.job_id for obs in existing}

    new_observations: List[JobObservation] = []
    for job in jobs:
        job_id = job.job_id or Job.compute_job_id(job.title, job.company, job.url)
        if job_id in seen_ids:
            continue
        obs = JobObservation(
            job_id=job_id,
            title=job.title,
            company=job.company,
            url=job.url,
            source=job.source,
            role_category=classify_role_category(job.title),
            first_seen_at=timestamp,
        )
        seen_ids.add(job_id)
        new_observations.append(obs)

    if new_observations:
        try:
            parent_dir = os.path.dirname(os.path.abspath(file_path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            with open(file_path, "a", encoding="utf-8") as handle:
                for obs in new_observations:
                    handle.write(json.dumps(obs.to_dict(), ensure_ascii=False) + "\n")
        except OSError as exc:
            raise JobHistoryError(f"Unable to write job history file {file_path}: {exc}") from exc

    logger.info(f"Recorded {len(new_observations)} new job observation(s) to {file_path}")
    return new_observations
