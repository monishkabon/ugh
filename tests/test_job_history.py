from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest

from models.job import Job
from services.job_history import (
    JobHistoryError,
    load_job_history,
    record_job_observations,
)
from utils.role_categories import ROLE_DATA_AI, ROLE_SOFTWARE_DEV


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


if __name__ == "__main__":
    unittest.main()
