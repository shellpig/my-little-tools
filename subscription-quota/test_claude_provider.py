import json
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from claude_provider import current_usage, parse_usage
from provider_support import QuotaError

PAYLOAD = {
    "five_hour": {"utilization": 30.0, "utilization_precise": 29.6,
                  "resets_at": "2026-12-12T05:49:59.731954+00:00"},
    "seven_day": {"utilization": 6.0, "resets_at": "2026-12-18T09:59:59+00:00"},
}


class ClaudeUsageTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = patch.dict("os.environ", CLAUDE_CONFIG_DIR=self.folder.name)
        env.start()
        self.addCleanup(env.stop)
        identity = patch("claude_provider.active_identity", return_value="person@example.com")
        self.identity = identity.start()
        self.addCleanup(identity.stop)

    def write_token(self, token, expires_in):
        Path(self.folder.name, ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
            "accessToken": token, "expiresAt": int((time.time() + expires_in) * 1000)}}), encoding="utf-8")

    def test_parses_remaining_percent_and_reset_time(self):
        limits = parse_usage(PAYLOAD)
        self.assertEqual([(l.name, l.remaining_percent) for l in limits], [("五小時", 70.4), ("每週", 94.0)])
        self.assertEqual(limits[0].resets_at, int(datetime(2026, 12, 12, 5, 49, 59, 731954, timezone.utc).timestamp()))

    def test_rejects_payload_without_windows(self):
        with self.assertRaises(QuotaError):
            parse_usage({"five_hour": None, "seven_day": None})

    @patch("claude_provider._renew_token")
    @patch("claude_provider._request_usage", return_value=PAYLOAD)
    def test_valid_token_does_not_renew(self, request, renew):
        self.write_token("fresh", 3600)
        self.assertEqual(len(current_usage(Path("."), "Person@Example.com")), 2)
        request.assert_called_once_with("fresh")
        renew.assert_not_called()

    @patch("claude_provider._request_usage", return_value=PAYLOAD)
    def test_expired_token_is_renewed_by_cli_first(self, request):
        self.write_token("old", -60)
        with patch("claude_provider._renew_token", side_effect=lambda _: self.write_token("new", 3600)) as renew:
            current_usage(Path("."), "person@example.com")
        renew.assert_called_once()
        request.assert_called_once_with("new")

    @patch("claude_provider._renew_token")
    def test_rejected_token_renews_then_reports_failure(self, renew):
        self.write_token("fresh", 3600)
        with patch("claude_provider._request_usage", return_value=None):
            with self.assertRaises(QuotaError):
                current_usage(Path("."), "person@example.com")
        renew.assert_called_once()

    @patch("claude_provider._request_usage")
    def test_other_login_is_refused_before_any_request(self, request):
        self.identity.return_value = "other@example.com"
        with self.assertRaises(QuotaError):
            current_usage(Path("."), "person@example.com")
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
