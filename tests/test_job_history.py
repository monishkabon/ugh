from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from services.job_history import (
    ALERT_TYPE_UNKNOWN,
    JobHistoryError,
    clean_job_history,
    load_job_history,
    record_job_observations,
)
from utils.role_categories import ROLE_DATA_AI, ROLE_IT_SUPPORT, ROLE_QA_TESTING, ROLE_SOFTWARE_DEV


class TestJobHistory(unittest.TestCase):
    def test_missing_and_empty_file_return_empty_list(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = os.path.join(tmpdir, "missing.jsonl")
            self.assertEqual(load_job_history(missing_path), [])

            empty_path = os.path.join(tmpdir, "empty.jsonl")
            with open(empty_path, "w", encoding="utf-8"):
                pass
            self.assertEqual(load_job_history(empty_path), [])

    def test_first_seen_is_immutable_on_rediscovery(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            history_path = os.path.join(tmpdir, "job_history.jsonl")
            t1 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
            t2 = t1 + timedelta(days=3)

            job1 = Job(
                title="Software Engineering Intern",
                company="Acme",
                url="https://example.com/1",
                source="Acme",
            )
            job2 = Job(
                title="Data Analyst Intern",
                company="Beta",
                url="https://example.com/2",
                source="Beta",
            )

            added_first = record_job_observations([job1, job1], file_path=history_path, observed_at=t1)
            self.assertEqual(len(added_first), 1)
            self.assertEqual(added_first[0].role_category, ROLE_SOFTWARE_DEV)
            self.assertEqual(added_first[0].first_seen_at, t1)

            # Rediscover job1 with a changed title under same job_id plus new job2
            rediscovered_job1 = Job(
                title="QA Engineer Intern",
                company="Acme",
                url="https://example.com/1",
                source="Acme",
                job_id=job1.job_id,
            )
            added_second = record_job_observations(
                [rediscovered_job1, job2], file_path=history_path, observed_at=t2
            )
            self.assertEqual(len(added_second), 1)
            self.assertEqual(added_second[0].job_id, job2.job_id)
            self.assertEqual(added_second[0].role_category, ROLE_DATA_AI)

            loaded = load_job_history(history_path)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0].job_id, job1.job_id)
            self.assertEqual(loaded[0].first_seen_at, t1)
            self.assertEqual(loaded[0].role_category, ROLE_SOFTWARE_DEV)
            self.assertEqual(loaded[1].first_seen_at, t2)

    def test_validation_and_io_errors_raise_explicitly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Directory path cannot be read as history
            with self.assertRaises(JobHistoryError):
                load_job_history(tmpdir)

            # Malformed JSON raises JobHistoryError
            bad_json = os.path.join(tmpdir, "bad.jsonl")
            with open(bad_json, "w", encoding="utf-8") as handle:
                handle.write("{not-valid-json\n")
            with self.assertRaises(JobHistoryError):
                load_job_history(bad_json)

            # Naive timestamp rejected
            naive_ts = os.path.join(tmpdir, "naive.jsonl")
            with open(naive_ts, "w", encoding="utf-8") as handle:
                handle.write(
                    '{"job_id":"abc","title":"Intern","company":"C","url":"U","source":"S",'
                    '"role_category":"Uncategorized","first_seen_at":"2026-11-10T09:00:00"}\n'
                )
            with self.assertRaises(JobHistoryError):
                load_job_history(naive_ts)

            # Invalid category rejected
            bad_cat = os.path.join(tmpdir, "bad_cat.jsonl")
            with open(bad_cat, "w", encoding="utf-8") as handle:
                handle.write(
                    '{"job_id":"abc","title":"Intern","company":"C","url":"U","source":"S",'
                    '"role_category":"Finance","first_seen_at":"2026-11-10T09:00:00+00:00"}\n'
                )
            with self.assertRaises(JobHistoryError):
                load_job_history(bad_cat)

            # Unwritable path when recording observations raises JobHistoryError
            job = Job(title="Software Intern", company="C", url="https://c.com/1", source="C")
            with self.assertRaises(JobHistoryError):
                record_job_observations([job], file_path=tmpdir)

    def test_alert_type_match_basis_legacy_compat_and_internship_precedence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            history_path = os.path.join(tmpdir, "job_history.jsonl")
            # Seed a legacy 7-field JSONL line without alert_type or match_basis
            with open(history_path, "w", encoding="utf-8") as handle:
                handle.write(
                    '{"job_id":"legacy-1","title":"Software Engineer Intern","company":"LegacyCo",'
                    '"url":"https://legacy.example/1","source":"TopJobs",'
                    '"role_category":"Software Development","first_seen_at":"2026-12-08T08:00:00+00:00"}\n'
                )

            loaded_legacy = load_job_history(history_path)
            self.assertEqual(len(loaded_legacy), 1)
            self.assertEqual(loaded_legacy[0].alert_type, ALERT_TYPE_UNKNOWN)
            self.assertEqual(loaded_legacy[0].match_basis, "")

            # Record same job_id as entry_level AND internship in one batch -> internship wins
            t_now = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
            dup_entry = Job(
                title="Data Analytics Intern",
                company="Keells",
                url="https://keells.example/da",
                source="John Keells",
                alert_type=ALERT_TYPE_ENTRY_LEVEL,
            )
            dup_intern = Job(
                title="Data Analytics Intern",
                company="Keells",
                url="https://keells.example/da",
                source="John Keells",
                alert_type=ALERT_TYPE_INTERNSHIP,
                match_basis="title_role:data analytics",
            )
            entry_job = Job(
                title="Associate Software Engineer",
                company="WSO2",
                url="https://wso2.example/ase",
                source="WSO2",
                alert_type=ALERT_TYPE_ENTRY_LEVEL,
                match_basis="entry_level:software engineer:<=2yr_exp",
            )

            added = record_job_observations(
                [dup_entry, dup_intern, entry_job],
                file_path=history_path,
                observed_at=t_now,
            )
            self.assertEqual(len(added), 2)
            by_id = {obs.job_id: obs for obs in load_job_history(history_path)}
            self.assertEqual(by_id[dup_intern.job_id].alert_type, ALERT_TYPE_INTERNSHIP)
            self.assertEqual(by_id[dup_intern.job_id].match_basis, "title_role:data analytics")
            self.assertEqual(by_id[entry_job.job_id].alert_type, ALERT_TYPE_ENTRY_LEVEL)
            self.assertEqual(
                by_id[entry_job.job_id].match_basis,
                "entry_level:software engineer:<=2yr_exp",
            )

    def test_clean_job_history_purges_non_target_reclassifies_and_preserves_timestamps(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            history_path = os.path.join(tmpdir, "job_history.jsonl")
            seed_lines = [
                '{"job_id":"valid-qe","title":"Intern - Quality Engineering (R276411)","company":"Sysco LABS","url":"https://sysco/1","source":"Sysco LABS (Workday)","role_category":"Uncategorized","first_seen_at":"2026-12-08T08:33:02+00:00"}',
                '{"job_id":"valid-it","title":"Intern - Information Technology","company":"John Keells IT","url":"https://keells/2","source":"John Keells","role_category":"Uncategorized","first_seen_at":"2026-12-08T09:00:00+00:00"}',
                '{"job_id":"valid-se","title":"Intern/ Trainee SE","company":"Codimite","url":"https://codimite/43","source":"Codimite","role_category":"Uncategorized","first_seen_at":"2026-12-19T06:17:55+00:00"}',
                '{"job_id":"valid-entry","title":"Associate Software Engineer","company":"MAS","url":"https://mas/9","source":"MAS Holdings","role_category":"Software Development","first_seen_at":"2026-12-12T05:00:00+00:00"}',
                '{"job_id":"bad-hr","title":"Intern - Human Resources","company":"MAS","url":"https://mas/hr","source":"MAS Holdings","role_category":"Uncategorized","first_seen_at":"2026-12-19T06:17:55+00:00"}',
                '{"job_id":"bad-fin","title":"Finance & Accounting Intern","company":"Snapdrum","url":"https://rooster/fin","source":"Rooster","role_category":"Uncategorized","first_seen_at":"2026-12-19T17:38:13+00:00"}',
                '{"job_id":"bad-bd","title":"Business Development Intern","company":"Rooster","url":"https://rooster/bd","source":"Rooster","role_category":"Software Development","first_seen_at":"2026-12-12T05:00:00+00:00"}',
                '{"job_id":"bad-nonit","title":"Process Associate - Data Digitizing (Non-IT Role)","company":"TopJobs","url":"https://tj/nonit","source":"TopJobs","role_category":"Uncategorized","first_seen_at":"2026-12-14T05:00:00+00:00"}',
            ]
            with open(history_path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(seed_lines) + "\n")

            kept, removed, updated = clean_job_history(history_path)
            self.assertEqual(removed, 4)
            self.assertEqual(len(kept), 4)
            self.assertGreaterEqual(updated, 3)

            by_id = {obs.job_id: obs for obs in load_job_history(history_path)}
            self.assertEqual(set(by_id.keys()), {"valid-qe", "valid-it", "valid-se", "valid-entry"})
            self.assertEqual(by_id["valid-qe"].role_category, ROLE_QA_TESTING)
            self.assertEqual(by_id["valid-qe"].alert_type, ALERT_TYPE_INTERNSHIP)
            self.assertEqual(
                by_id["valid-qe"].first_seen_at,
                datetime(2026, 12, 8, 8, 33, 2, tzinfo=timezone.utc),
            )
            self.assertEqual(by_id["valid-it"].role_category, ROLE_IT_SUPPORT)
            self.assertEqual(by_id["valid-se"].role_category, ROLE_SOFTWARE_DEV)
            self.assertEqual(by_id["valid-entry"].alert_type, ALERT_TYPE_ENTRY_LEVEL)
            self.assertTrue(all(bool(obs.match_basis) for obs in by_id.values()))

            # Idempotency check on second invocation
            kept_again, removed_again, updated_again = clean_job_history(history_path)
            self.assertEqual(len(kept_again), 4)
            self.assertEqual(removed_again, 0)
            self.assertEqual(updated_again, 0)


if __name__ == "__main__":
    unittest.main()
