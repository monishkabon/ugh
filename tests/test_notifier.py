import unittest
from unittest.mock import patch, MagicMock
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


if __name__ == "__main__":
    unittest.main()


