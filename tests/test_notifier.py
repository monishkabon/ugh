import unittest
from models.job import Job
from services.notifier import format_job_message


class TestNotifier(unittest.TestCase):
    def test_scam_warning_disclaimer_present_and_styled(self):
        job = Job(
            title="Software Engineering Intern",
            company="Google",
            url="https://careers.google.com/jobs/123",
            source="Careers",
            job_id="google-123",
        )
        html = format_job_message([job])

        # Verify scam warning disclaimer content
        self.assertIn("Disclaimer / Scam Warning:", html)
        self.assertIn("Legitimate employers will never ask for payment", html)

        # Verify styling (red color, small font size)
        self.assertIn("color: #d32f2f", html)
        self.assertIn("font-size: 11px", html)

        # Verify disclaimer is positioned above the main alert header and job listings
        disclaimer_pos = html.index("Disclaimer / Scam Warning:")
        header_pos = html.index("Internship Alert")
        jobs_pos = html.index("Software Engineering Intern")

        self.assertLess(disclaimer_pos, header_pos)
        self.assertLess(disclaimer_pos, jobs_pos)

    def test_format_with_dict(self):
        job_dict = {
            "title": "Data Science Intern",
            "company": "Meta",
            "url": "https://meta.com/jobs/456",
            "source": "LinkedIn",
        }
        html = format_job_message([job_dict])
        self.assertIn("Disclaimer / Scam Warning:", html)
        self.assertIn("Data Science Intern", html)


if __name__ == "__main__":
    unittest.main()
