"""Append-only JSON Lines storage and in-place cleanup for unique job posting observations."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
import re
import tempfile
from typing import Iterable, List, Optional, Tuple

from config.settings import JOB_HISTORY_FILE
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from utils.matcher import (
    classify_job_with_basis,
    find_matching_role,
    is_early_career_candidate,
    is_relevant_job,
    matches_internship,
    matches_non_target_domain,
)
from utils.role_categories import VALID_ROLE_CATEGORIES, classify_role_category

logger = logging.getLogger(__name__)

ALERT_TYPE_UNKNOWN = "unknown"
VALID_OBSERVATION_ALERT_TYPES = frozenset({
    ALERT_TYPE_INTERNSHIP,
    ALERT_TYPE_ENTRY_LEVEL,
    ALERT_TYPE_UNKNOWN,
})

# Pure software/IT company sources where detail-verified tech shorthand (e.g., 'Intern/ Trainee SE' or 'Managed Services') is trustworthy during cleanup
_PURE_TECH_SOURCES = frozenset({
    "Codimite",
    "WSO2",
    "99x",
    "CodeGen",
    "SoftSora",
    "Ascentic",
    "Millennium IT ESP",
    "IFS (SmartRecruiters)",
    "Sysco LABS (Workday)",
    "LSEG (Workday)",
    "ITPro",
})
_TECH_SOURCE_SHORTHAND_RE = re.compile(
    r"(?<![a-z0-9])(?:se|managed\s+services|implementation\s+consultant)(?![a-z0-9])",
    re.IGNORECASE,
)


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


def infer_match_basis(title: str, alert_type: str = "") -> str:
    """Infer a concise match-basis explanation for a qualifying posting title."""
    _, basis = classify_job_with_basis(title)
    if basis:
        return basis
    matched_kw = find_matching_role(title)
    if matched_kw:
        if alert_type == ALERT_TYPE_ENTRY_LEVEL or (
            not matches_internship(title) and alert_type != ALERT_TYPE_INTERNSHIP
        ):
            return f"entry_level:{matched_kw}:legacy"
        return f"title_role:{matched_kw}"
    if alert_type == ALERT_TYPE_INTERNSHIP or matches_internship(title):
        return "detail_role:legacy"
    return "legacy"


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
    alert_type: str = ALERT_TYPE_UNKNOWN
    match_basis: str = ""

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
        if self.alert_type not in VALID_OBSERVATION_ALERT_TYPES:
            raise JobHistoryError(f"Invalid 'alert_type': {self.alert_type!r}")
        if not isinstance(self.match_basis, str):
            raise JobHistoryError("Observation 'match_basis' must be a string.")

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
            "alert_type": self.alert_type,
            "match_basis": self.match_basis,
        }

    @classmethod
    def from_dict(cls, data: object) -> "JobObservation":
        """Validate and construct a JobObservation from a parsed JSON object (supports legacy 7-field lines)."""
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

        raw_alert_type = data.get("alert_type", ALERT_TYPE_UNKNOWN)
        if raw_alert_type is None or raw_alert_type == "":
            raw_alert_type = ALERT_TYPE_UNKNOWN
        raw_match_basis = data.get("match_basis", "")
        if raw_match_basis is None:
            raw_match_basis = ""

        return cls(
            job_id=data["job_id"],
            title=data["title"],
            company=data["company"],
            url=data["url"],
            source=data["source"],
            role_category=data["role_category"],
            first_seen_at=_parse_utc_timestamp(data["first_seen_at"]),
            alert_type=raw_alert_type,
            match_basis=raw_match_basis,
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
    """Append first-seen observations for jobs not yet present in job history, prioritizing internships."""
    if observed_at is None:
        timestamp = datetime.now(timezone.utc)
    else:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise JobHistoryError("observed_at must be timezone-aware.")
        timestamp = observed_at.astimezone(timezone.utc)

    existing = load_job_history(file_path)
    seen_ids = {obs.job_id for obs in existing}

    prioritized_jobs = sorted(
        list(jobs),
        key=lambda j: 1 if getattr(j, "alert_type", ALERT_TYPE_INTERNSHIP) == ALERT_TYPE_ENTRY_LEVEL else 0,
    )

    new_observations: List[JobObservation] = []
    for job in prioritized_jobs:
        job_id = job.job_id or Job.compute_job_id(job.title, job.company, job.url)
        if job_id in seen_ids:
            continue
        resolved_alert_type = job.alert_type or ALERT_TYPE_INTERNSHIP
        resolved_basis = getattr(job, "match_basis", "") or infer_match_basis(
            job.title, resolved_alert_type
        )
        obs = JobObservation(
            job_id=job_id,
            title=job.title,
            company=job.company,
            url=job.url,
            source=job.source,
            role_category=classify_role_category(job.title),
            first_seen_at=timestamp,
            alert_type=resolved_alert_type,
            match_basis=resolved_basis,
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


def _evaluate_historical_observation(obs: JobObservation) -> Optional[Tuple[str, str]]:
    """
    Validate a stored observation against tightened role filtering rules.
    Returns (inferred_alert_type, inferred_match_basis) when valid, or None to purge.
    """
    title = obs.title
    if matches_non_target_domain(title):
        return None

    if matches_internship(title):
        if is_relevant_job(title):
            resolved_type = (
                obs.alert_type
                if obs.alert_type in (ALERT_TYPE_INTERNSHIP, ALERT_TYPE_ENTRY_LEVEL)
                else ALERT_TYPE_INTERNSHIP
            )
            basis = obs.match_basis or infer_match_basis(title, resolved_type)
            return resolved_type, basis
        if obs.source in _PURE_TECH_SOURCES and _TECH_SOURCE_SHORTHAND_RE.search(title):
            resolved_type = (
                obs.alert_type
                if obs.alert_type in (ALERT_TYPE_INTERNSHIP, ALERT_TYPE_ENTRY_LEVEL)
                else ALERT_TYPE_INTERNSHIP
            )
            basis = obs.match_basis or "detail_role:tech_source_shorthand"
            return resolved_type, basis
        return None

    if is_early_career_candidate(title):
        resolved_type = (
            obs.alert_type
            if obs.alert_type in (ALERT_TYPE_INTERNSHIP, ALERT_TYPE_ENTRY_LEVEL)
            else ALERT_TYPE_ENTRY_LEVEL
        )
        basis = obs.match_basis or infer_match_basis(title, resolved_type)
        return resolved_type, basis

    return None


def clean_job_history(
    file_path: str = JOB_HISTORY_FILE,
) -> Tuple[List[JobObservation], int, int]:
    """
    Clean and re-classify job observation history in place atomically.

    Removes records failing tightened role/non-target filtering, updates role_category,
    alert_type, and match_basis on retained records, and preserves original first_seen_at.

    Returns:
        (kept_observations, removed_count, updated_count)
    """
    if not file_path or not isinstance(file_path, str):
        raise JobHistoryError("Job history file path must be a non-empty string.")
    if os.path.isdir(file_path):
        raise JobHistoryError(f"Job history path is a directory, not a file: {file_path}")
    if not os.path.exists(file_path):
        return [], 0, 0

    existing = load_job_history(file_path)
    if not existing:
        return [], 0, 0

    kept: List[JobObservation] = []
    removed_count = 0
    updated_count = 0

    for obs in existing:
        verdict = _evaluate_historical_observation(obs)
        if verdict is None:
            removed_count += 1
            continue
        new_alert_type, new_basis = verdict
        new_category = classify_role_category(obs.title)
        cleaned_obs = JobObservation(
            job_id=obs.job_id,
            title=obs.title,
            company=obs.company,
            url=obs.url,
            source=obs.source,
            role_category=new_category,
            first_seen_at=obs.first_seen_at,
            alert_type=new_alert_type,
            match_basis=new_basis,
        )
        if (
            cleaned_obs.role_category != obs.role_category
            or cleaned_obs.alert_type != obs.alert_type
            or cleaned_obs.match_basis != obs.match_basis
        ):
            updated_count += 1
        kept.append(cleaned_obs)

    if removed_count > 0 or updated_count > 0:
        abs_target = os.path.abspath(file_path)
        parent_dir = os.path.dirname(abs_target)
        os.makedirs(parent_dir, exist_ok=True)
        tmp_fd, tmp_path = tempfile.mkstemp(prefix=".job_history_", suffix=".tmp", dir=parent_dir)
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
                for item in kept:
                    handle.write(json.dumps(item.to_dict(), ensure_ascii=False) + "\n")
            os.replace(tmp_path, abs_target)
        except OSError as exc:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise JobHistoryError(f"Unable to atomically rewrite {file_path}: {exc}") from exc

    logger.info(
        f"Cleaned job history at {file_path}: kept={len(kept)}, removed={removed_count}, updated={updated_count}"
    )
    return kept, removed_count, updated_count
