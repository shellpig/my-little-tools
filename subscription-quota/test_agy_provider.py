import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from agy_provider import active_identity, current_usage, parse_cli_usage, parse_statusline, sign_in_current
from provider_support import QuotaError


class AntigravityParsingTests(unittest.TestCase):
    @patch("agy_provider.subprocess.run")
    @patch("agy_provider.shutil.which", return_value=None)
    def test_uses_installed_windows_cli_when_path_does_not_include_it(self, which, run):
        with TemporaryDirectory() as local_app_data, patch.dict("os.environ", LOCALAPPDATA=local_app_data):
            installed = Path(local_app_data) / "agy" / "bin" / "agy.exe"
            installed.parent.mkdir(parents=True)
            installed.touch()
            run.return_value.returncode = 0
            run.return_value.stdout = "Signed in as person@example.com (Google OAuth)."

            self.assertEqual(active_identity("."), "person@example.com")
            self.assertEqual(run.call_args.args[0], [str(installed), "login", "--status"])

    def test_statusline_keeps_identity_and_each_bucket(self):
        email, limits = parse_statusline({
            "email": "person@example.com",
            "quota": {
                "gemini-5h": {"remaining_fraction": 0.25, "reset_time": "2026-12-12T12:00:00Z"},
                "gemini-weekly": {"remaining_fraction": 0.75},
                "3p-5h": {"reset_time": "2026-12-12T13:00:00Z"},
            },
        })
        self.assertEqual(email, "person@example.com")
        self.assertEqual([limit.name for limit in limits], ["gemini · 5 小時", "gemini · 每週", "3p · 5 小時"])
        self.assertEqual([limit.remaining_percent for limit in limits], [25, 75, None])
        self.assertIsNotNone(limits[0].resets_at)
        self.assertIsNone(limits[1].resets_at)

    def test_statusline_requires_email(self):
        with self.assertRaises(QuotaError):
            parse_statusline({"quota": {"gemini-5h": {"remaining_fraction": 1}}})

    def test_usage_preserves_group_and_window_names(self):
        limits = parse_cli_usage({"command": {"data": {"groups": [{
            "name": "Gemini Models", "buckets": [
                {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 0.5},
                {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.8},
            ],
        }]}}})
        self.assertEqual([limit.name for limit in limits], [
            "Gemini Models · 5 小時", "Gemini Models · 每週",
        ])
        self.assertEqual([limit.remaining_percent for limit in limits], [50, 80])

    def test_invalid_fraction_does_not_become_full(self):
        _, limits = parse_statusline({"email": "person@example.com", "quota": {
            "gemini-5h": {"remaining_fraction": 2},
        }})
        self.assertIsNone(limits[0].remaining_percent)

    def test_remaining_amount_is_not_a_percentage_or_assumed_credits(self):
        _, limits = parse_statusline({"email": "person@example.com", "quota": {
            "gemini-5h": {"remaining_amount": 12},
        }})
        self.assertEqual(limits[0].remaining_count, 12)
        self.assertIsNone(limits[0].remaining_percent)

    @patch("agy_provider._run")
    def test_reads_only_matching_identity_before_and_after(self, run):
        run.side_effect = [
            "Signed in as person@example.com (Google OAuth).\n",
            '{"command":{"data":{"groups":[{"name":"Gemini Models","buckets":'
            '[{"name":"Five Hour Limit Remaining","remaining_fraction":0.5}]}]}}}',
            "Signed in as person@example.com (Google OAuth).\n",
        ]
        limits = current_usage(".", "PERSON@example.com")
        self.assertEqual(limits[0].remaining_percent, 50)
        self.assertEqual(run.call_count, 3)

    @patch("agy_provider._run")
    def test_rejects_account_changed_during_read(self, run):
        run.side_effect = ["Signed in as a@example.com (Google OAuth).", "{}",
                           "Signed in as b@example.com (Google OAuth)."]
        with self.assertRaises(QuotaError):
            current_usage(".", "a@example.com")

    @patch("agy_provider._run", return_value="Signed in as unknown (Google OAuth).")
    def test_rejects_unrecognised_identity(self, run):
        with self.assertRaises(QuotaError):
            active_identity(".")

    @patch("agy_provider.subprocess.Popen")
    @patch("agy_provider.active_identity", return_value="person@example.com")
    def test_login_skips_when_already_signed_in(self, identity, popen):
        sign_in_current(".", "person@example.com")
        popen.assert_not_called()

    @patch("agy_provider.subprocess.Popen")
    @patch("agy_provider.shutil.which", return_value="agy.exe")
    @patch("agy_provider.active_identity", side_effect=[QuotaError("signed out"), "person@example.com"])
    def test_login_uses_no_browser(self, identity, which, popen):
        process = popen.return_value
        process.poll.return_value = 0
        process.returncode = 0
        sign_in_current(".", "person@example.com")
        self.assertEqual(popen.call_args.args[0], ["agy.exe", "login", "--no-browser"])

    @patch("agy_provider.subprocess.Popen")
    def test_cancelled_login_does_not_start_process(self, popen):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(QuotaError):
            sign_in_current(".", "person@example.com", cancelled)
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
