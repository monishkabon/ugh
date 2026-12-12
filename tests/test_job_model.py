import unittest

from models.job import (
    ALERT_TYPE_ENTRY_LEVEL,
    ALERT_TYPE_INTERNSHIP,
    Job,
)


class TestJobModel(unittest.TestCase):
    def test_default_alert_type_and_backward_compatible_construction(self):
        job_four_args = Job(
            title="Software Engineering Intern",
            company="Acme",
            url="https://example.com/jobs/1",
            source="Acme",
        )
        self.assertEqual(job_four_args.alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertEqual(len(job_four_args.job_id), 32)

        job_five_args = Job(
            "Software Engineering Intern",
            "Acme",
            "https://example.com/jobs/1",
            "Acme",
            "custom-id",
        )
        self.assertEqual(job_five_args.job_id, "custom-id")
        self.assertEqual(job_five_args.alert_type, ALERT_TYPE_INTERNSHIP)

    def test_entry_level_classification_preserves_job_id(self):
        intern_job = Job(
            title="Junior Software Engineer",
            company="Acme",
            url="https://example.com/jobs/2",
            source="Acme",
        )
        entry_job = Job(
            title="Junior Software Engineer",
            company="Acme",
            url="https://example.com/jobs/2",
            source="Acme",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )

        self.assertEqual(entry_job.alert_type, ALERT_TYPE_ENTRY_LEVEL)
        self.assertEqual(entry_job.job_id, intern_job.job_id)
        self.assertEqual(
            entry_job.job_id,
            Job.compute_job_id("Junior Software Engineer", "Acme", "https://example.com/jobs/2"),
        )
        self.assertEqual(entry_job.to_dict()["alert_type"], ALERT_TYPE_ENTRY_LEVEL)

    def test_invalid_alert_type_raises_value_error(self):
        with self.assertRaises(ValueError):
            Job(
                title="Software Engineer",
                company="Acme",
                url="https://example.com/jobs/3",
                source="Acme",
                alert_type="executive",
            )


if __name__ == "__main__":
    unittest.main()
