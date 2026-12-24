from datetime import datetime, timezone
import email
import unittest
from unittest.mock import patch, MagicMock

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from services.job_history import JobObservation
from services.notifier import (
    format_job_message,
    format_trend_digest_message,
    format_weekly_report_message,
    send_trend_report_email,
    send_weekly_report_email,
)
from services.trend_report import build_trend_report, build_weekly_report
from utils.role_categories import ROLE_SOFTWARE_DEV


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

    def test_format_job_message_renders_entry_level_section_below_internships(self):
        internship = Job(
            title="Software Engineering Intern",
            company="WSO2",
            url="https://wso2.com/careers/intern-1",
            source="WSO2",
        )
        entry_job = Job(
            title="Associate Software Engineer",
            company="Sysco LABS",
            url="https://careers.sysco.com/job/2",
            source="Sysco LABS (Workday)",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )
        duplicate_as_entry = Job(
            title="Software Engineering Intern",
            company="WSO2",
            url="https://wso2.com/careers/intern-1",
            source="WSO2",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )
        incomplete_entry = Job(
            title="Junior QA Engineer",
            company="Acme",
            url="",
            source="Acme",
            alert_type=ALERT_TYPE_ENTRY_LEVEL,
        )

        html = format_job_message([internship, entry_job, duplicate_as_entry, incomplete_entry])

        self.assertIn("Found <strong>1</strong> new internship posting(s):", html)
        self.assertIn("Entry-Level Jobs", html)
        self.assertIn("Found <strong>1</strong> new entry-level job posting(s):", html)

        # Verify section ordering: internships appear before entry-level section and its listings
        intern_pos = html.index("Software Engineering Intern")
        entry_heading_pos = html.index("Entry-Level Jobs")
        entry_title_pos = html.index("Associate Software Engineer")
        self.assertLess(intern_pos, entry_heading_pos)
        self.assertLess(entry_heading_pos, entry_title_pos)

        # Verify entry-level details: title, company, source, direct link
        self.assertIn("Sysco LABS", html)
        self.assertIn("Sysco LABS (Workday)", html)
        self.assertIn("https://careers.sysco.com/job/2", html)

        # Internship should appear only once (not duplicated in entry-level) and incomplete excluded
        self.assertEqual(html.count("Software Engineering Intern"), 1)
        self.assertNotIn("Junior QA Engineer", html)

    def test_format_job_message_renders_empty_entry_level_section_when_no_matches(self):
        internship = Job(
            title="Software Engineering Intern",
            company="WSO2",
            url="https://wso2.com/careers/intern-1",
            source="WSO2",
        )

        html = format_job_message([internship])

        self.assertIn("Found <strong>1</strong> new internship posting(s):", html)
        self.assertIn("Entry-Level Jobs", html)
        self.assertIn("No matching entry-level jobs found in this run.", html)
        self.assertLess(html.index("Software Engineering Intern"), html.index("Entry-Level Jobs"))
        self.assertLess(
            html.index("Entry-Level Jobs"),
            html.index("No matching entry-level jobs found in this run."),
        )

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch(
        "services.notifier.NOTIFY_EMAIL",
        "alice@example.com, bob@example.com, charlie@example.com",
    )
    def test_email_recipients_privacy_bcc(self, mock_smtp_ssl):
        import email
        from services.notifier import send_email_notification

        mock_server = MagicMock()
        mock_smtp_ssl.return_value.__enter__.return_value = mock_server

        success = send_email_notification("<p>Job Alerts</p>", "Test Alert")
        self.assertTrue(success)

        # Ensure single email delivery call was made
        self.assertEqual(mock_server.sendmail.call_count, 1)

        # Inspect the call arguments: (from_addr, to_addrs, msg_string)
        from_addr, to_addrs, raw_msg = mock_server.sendmail.call_args[0]
        self.assertEqual(from_addr, "sender@gmail.com")
        self.assertEqual(
            to_addrs, ["alice@example.com", "bob@example.com", "charlie@example.com"]
        )

        # Verify parsed email headers: recipient emails must NOT leak in To, Cc, or Bcc
        parsed = email.message_from_string(raw_msg)
        self.assertEqual(parsed["To"], "Internship Subscribers <sender@gmail.com>")
        self.assertIsNone(parsed["Cc"])
        self.assertIsNone(parsed["Bcc"])

        # Check raw header section does not contain any subscriber email
        header_section = raw_msg.split("\n\n", 1)[0]
        self.assertNotIn("alice@example.com", header_section)
        self.assertNotIn("bob@example.com", header_section)
        self.assertNotIn("charlie@example.com", header_section)

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    def test_email_batch_chunking_safeguard(self, mock_smtp_ssl):
        from services.notifier import send_email_notification

        mock_server = MagicMock()
        mock_smtp_ssl.return_value.__enter__.return_value = mock_server

        # 125 recipients should be sent in 3 batches (50, 50, 25) in 1 connection
        recipients = [f"user{i}@example.com" for i in range(125)]
        with patch("services.notifier.NOTIFY_EMAIL", ", ".join(recipients)):
            success = send_email_notification("<p>Job Alerts</p>")
            self.assertTrue(success)

        self.assertEqual(mock_server.sendmail.call_count, 3)
        # Check batch sizes
        batch_sizes = [len(call[0][1]) for call in mock_server.sendmail.call_args_list]
        self.assertEqual(batch_sizes, [50, 50, 25])

    @patch("services.notifier.GMAIL_ADDRESS", "")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "")
    def test_send_email_missing_credentials(self):
        from services.notifier import send_email_notification

        success = send_email_notification("<p>Job Alerts</p>")
        self.assertFalse(success)

    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.NOTIFY_EMAIL", "")
    def test_send_email_no_recipients(self):
        from services.notifier import send_email_notification

        # When NOTIFY_EMAIL is empty, it falls back to GMAIL_ADDRESS
        # But if both are empty/invalid, it returns False
        with patch("services.notifier.GMAIL_ADDRESS", ""):
            success = send_email_notification("<p>Job Alerts</p>")
            self.assertFalse(success)

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch("services.notifier.NOTIFY_EMAIL", "list1@example.com, list2@example.com")
    @patch("services.notifier.TREND_REPORT_EMAIL", "personal@example.com")
    def test_trend_digest_sent_only_to_personal_recipient_with_attachment(self, mock_smtp_ssl):
        mock_server = MagicMock()
        mock_smtp_ssl.return_value.__enter__.return_value = mock_server

        now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
        obs = [
            JobObservation(
                job_id="j1",
                title="Software Intern",
                company="Acme",
                url="https://example.com/1",
                source="Acme",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
            )
        ]
        report = build_trend_report(obs, reference_time=now)

        success = send_trend_report_email(report)
        self.assertTrue(success)
        self.assertEqual(mock_server.sendmail.call_count, 1)

        from_addr, to_addrs, raw_msg = mock_server.sendmail.call_args[0]
        self.assertEqual(from_addr, "sender@gmail.com")
        self.assertEqual(to_addrs, ["personal@example.com"])
        self.assertNotIn("list1@example.com", raw_msg)
        self.assertNotIn("list2@example.com", raw_msg)

        parsed = email.message_from_string(raw_msg)
        self.assertEqual(parsed["To"], "personal@example.com")
        subject = str(email.header.make_header(email.header.decode_header(parsed["Subject"])))
        self.assertIn("Monthly Job Posting Trends Digest", subject)
        attachments = [
            part
            for part in parsed.walk()
            if part.get_content_disposition() == "attachment"
        ]
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "job-posting-trends.html")
        attached_html = attachments[0].get_payload(decode=True).decode("utf-8")
        self.assertIn("<svg", attached_html)

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch("services.notifier.NOTIFY_EMAIL", "list1@example.com, list2@example.com")
    def test_trend_digest_fails_without_fallback_when_personal_recipient_missing_or_invalid(
        self, mock_smtp_ssl
    ):
        report = build_trend_report([], reference_time=datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc))

        for bad_recipient in ("", "not-an-email", "a@example.com, b@example.com"):
            with self.subTest(recipient=bad_recipient):
                with patch("services.notifier.TREND_REPORT_EMAIL", bad_recipient):
                    self.assertFalse(send_trend_report_email(report))
        mock_smtp_ssl.assert_not_called()

    def test_format_trend_digest_message_empty_state(self):
        report = build_trend_report([], reference_time=datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc))
        body = format_trend_digest_message(report)
        self.assertIn("No Observation Data Yet", body)
        self.assertIn("job-posting-trends.html", body)

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch("services.notifier.NOTIFY_EMAIL", "list1@example.com, list2@example.com")
    @patch("services.notifier.TREND_REPORT_EMAIL", "personal@example.com")
    def test_weekly_report_sent_only_to_personal_recipient_with_attachment(self, mock_smtp_ssl):
        mock_server = MagicMock()
        mock_smtp_ssl.return_value.__enter__.return_value = mock_server

        now = datetime(2026, 12, 21, 3, 27, tzinfo=timezone.utc)
        obs = [
            JobObservation(
                job_id="w1",
                title="Software Engineering Intern",
                company="WSO2",
                url="https://wso2.com/jobs/1",
                source="WSO2",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_INTERNSHIP,
                match_basis="title_role:software engineering",
            ),
            JobObservation(
                job_id="w2",
                title="Associate Software Engineer",
                company="Codimite",
                url="https://codimite.ai/jobs/2",
                source="Codimite",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_ENTRY_LEVEL,
                match_basis="entry_level:software engineer:<=2yr_exp",
            ),
        ]
        weekly_report = build_weekly_report(obs, reference_time=now)
        success = send_weekly_report_email(weekly_report)
        self.assertTrue(success)
        self.assertEqual(mock_server.sendmail.call_count, 1)

        from_addr, to_addrs, raw_msg = mock_server.sendmail.call_args[0]
        self.assertEqual(from_addr, "sender@gmail.com")
        self.assertEqual(to_addrs, ["personal@example.com"])
        self.assertNotIn("list1@example.com", raw_msg)
        self.assertNotIn("list2@example.com", raw_msg)

        parsed = email.message_from_string(raw_msg)
        self.assertEqual(parsed["To"], "personal@example.com")
        subject = str(email.header.make_header(email.header.decode_header(parsed["Subject"])))
        self.assertIn("Weekly Job Posting Report", subject)
        attachments = [
            part
            for part in parsed.walk()
            if part.get_content_disposition() == "attachment"
        ]
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "weekly-job-report.html")
        attached_html = attachments[0].get_payload(decode=True).decode("utf-8")
        self.assertIn("<svg", attached_html)
        self.assertIn("Software Engineering Intern", attached_html)

    @patch("services.notifier.smtplib.SMTP_SSL")
    @patch("services.notifier.GMAIL_APP_PASSWORD", "mock_password")
    @patch("services.notifier.GMAIL_ADDRESS", "sender@gmail.com")
    @patch("services.notifier.NOTIFY_EMAIL", "list1@example.com, list2@example.com")
    def test_weekly_report_fails_without_fallback_when_personal_recipient_missing_or_invalid(
        self, mock_smtp_ssl
    ):
        weekly_report = build_weekly_report(
            [], reference_time=datetime(2026, 12, 21, 3, 27, tzinfo=timezone.utc)
        )
        for bad_recipient in ("", "invalid-email", "a@example.com, b@example.com"):
            with self.subTest(recipient=bad_recipient):
                with patch("services.notifier.TREND_REPORT_EMAIL", bad_recipient):
                    self.assertFalse(send_weekly_report_email(weekly_report))
        mock_smtp_ssl.assert_not_called()

        empty_body = format_weekly_report_message(weekly_report)
        self.assertIn("No Observation Data Yet", empty_body)
        self.assertIn("weekly-job-report.html", empty_body)


if __name__ == "__main__":
    unittest.main()


