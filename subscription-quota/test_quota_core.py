import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from capture_statusline import capture
from quota_core import SERVICES, Limit, QuotaError, QuotaTool, Service, codex_limits


class TestCodexAccounts(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="subscription-quota-test-"))
        self.tool = QuotaTool(Path(folder))
        self.first = self.tool.save_account("codex", "主要", "first@example.com")
        self.second = self.tool.save_account("codex", "其他", "second@example.com")
        self.cli = self.enterContext(patch("quota_core.CodexClient"))

    def set_sessions(self, profiles):
        def open_client(directory, profile=None):
            connection = profiles[profile.name if profile is not None else "local"]
            connection.__enter__.return_value = connection
            return connection
        self.cli.side_effect = open_client

    def session(self, email, used_percent=None):
        connection = MagicMock()
        connection.active_email.return_value = email
        if used_percent is not None:
            connection.request.return_value = {"rateLimits": {"primary": {"usedPercent": used_percent}}}
        return connection

    def test_two_accounts_preserve_default_and_their_own_snapshots(self):
        first = self.session("first@example.com", 17)
        second = self.session("second@example.com", 82)
        local = self.session("first@example.com")
        self.set_sessions({self.first.id: first, self.second.id: second, "local": local})
        self.tool.connect_account(self.first.id, make_default=True, on_device_code=self.fail)
        self.cli.reset_mock()

        self.assertEqual(83, self.tool.refresh_account(self.first.id).limits[0].remaining_percent)
        self.assertEqual(18, self.tool.refresh_account(self.second.id).limits[0].remaining_percent)
        self.assertTrue(all(call.args[1] is not None for call in self.cli.call_args_list))
        self.assertEqual(self.first.id, self.tool.get_default("codex"))

        reopened = QuotaTool(self.tool.directory)
        self.assertEqual("first@example.com", reopened.check_active("codex"))
        self.assertEqual(83, reopened.get_snapshot(self.first.id).limits[0].remaining_percent)
        self.assertEqual(18, reopened.get_snapshot(self.second.id).limits[0].remaining_percent)
        local.sign_in.assert_not_called()

        def finish_local_login(_callback, _cancel):
            local.active_email.return_value = self.second.identity

        local.sign_in.side_effect = finish_local_login
        reopened.connect_account(self.second.id, make_default=True, on_device_code=self.fail)
        self.assertEqual(self.second.id, reopened.get_default("codex"))
        self.assertEqual(self.second.identity, reopened.check_active("codex"))
        local.sign_in.assert_called_once()
        second.sign_in.assert_not_called()

    def test_wrong_account_keeps_previous_reading_and_cannot_become_default(self):
        session = self.session("second@example.com", 22)
        self.set_sessions({self.second.id: session, "local": self.session("first@example.com")})
        before = self.tool.refresh_account(self.second.id)
        session.active_email.return_value = "first@example.com"

        with self.assertRaises(QuotaError):
            self.tool.refresh_account(self.second.id)
        self.assertEqual(before, self.tool.get_snapshot(self.second.id))
        session.request.assert_called_once()

        with self.assertRaises(QuotaError):
            self.tool.connect_account(self.second.id, make_default=True, on_device_code=self.fail)
        self.assertIsNone(self.tool.get_default("codex"))

    def test_example_is_safe_and_the_tool_refuses_repository_data_path(self):
        example = Path(__file__).with_name("accounts.example.json")
        sample = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual("example@example.com", sample["accounts"][0]["identity"])
        with self.assertRaises(QuotaError):
            QuotaTool(example.parent / "must-not-be-created")

    def test_service_order_survives_restart_and_appends_new_services(self):
        starting_order = [service.id for service in SERVICES]
        self.assertEqual(starting_order, self.tool.service_order())
        moved = [starting_order[-1], *starting_order[:-1]]
        self.tool.save_service_order(moved + ["retired-service", moved[0]])

        reopened = QuotaTool(self.tool.directory)
        self.assertEqual(moved, reopened.service_order())
        with patch("quota_core.SERVICES", (*SERVICES, Service("another-service", "Another service", ()))):
            self.assertEqual([*moved, "another-service"], reopened.service_order())
        self.assertEqual(self.first, reopened.list_accounts()[0])

    def test_limit_response_handles_multiple_buckets_and_zero_balance(self):
        result = {"rateLimitsByLimitId": {
            "codex": {
                "primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": 1800000000},
                "secondary": {"usedPercent": 10, "windowDurationMins": 10080},
                "credits": {"unlimited": False, "balance": "0"},
            },
            "next": {"limitName": "Other", "primary": {"usedPercent": 5}},
        }}
        first, second, credits, other = codex_limits(result)
        self.assertEqual(("Codex · 5 小時", 0, 1800000000), (first.name, first.remaining_percent, first.resets_at))
        self.assertEqual(("Codex · 7 天", 90), (second.name, second.remaining_percent))
        self.assertEqual(0, credits.credits)
        self.assertEqual(95, other.remaining_percent)

    def test_statusline_records_only_the_matching_account_and_keeps_source(self):
        first = self.tool.save_account("claude", "主要 Claude", "first@example.com")
        second = self.tool.save_account("claude", "其他 Claude", "second@example.com")
        payload = {"rate_limits": {"five_hour": {"used_percentage": 29}}}
        with patch("capture_statusline.active_identity", return_value=second.identity):
            self.assertIsNone(capture(self.tool, "claude", payload, first.id))
            result = capture(self.tool, "claude", payload, second.id)
        self.assertIsNone(self.tool.get_snapshot(first.id))
        self.assertEqual((71, "statusline"), (result.limits[0].remaining_percent, result.source))
        self.assertEqual(result, self.tool.get_snapshot(second.id))

    def test_claude_refresh_reads_usage_for_the_account_identity(self):
        account = self.tool.save_account("claude", "Claude", "person@example.com")
        limits = (Limit("五小時", remaining_percent=70.4),)
        with patch("quota_core.claude_usage", return_value=limits) as usage:
            result = self.tool.refresh_account(account.id)
        usage.assert_called_once_with(self.tool.directory, "person@example.com")
        self.assertEqual((limits, "oauth"), (result.limits, result.source))

    def test_manual_balance_updates_named_value_without_dropping_other_windows(self):
        account = self.tool.save_account("dreamina", "Dreamina", "")
        self.tool.record_manual(account.id, "可用點數", "240", False)
        self.tool.record_manual(account.id, "本月", "55.5", True)
        self.tool.record_manual(account.id, "可用點數", "0", False)
        result = QuotaTool(self.tool.directory).get_snapshot(account.id)
        self.assertEqual("manual", result.source)
        self.assertEqual((0, 55.5), (result.limits[0].credits, result.limits[1].remaining_percent))
        with self.assertRaises(QuotaError):
            self.tool.record_manual(account.id, "本月", "101", True)
        self.assertEqual(result, self.tool.get_snapshot(account.id))

    def test_dreamina_binds_new_profile_without_switching_normal_cli(self):
        first = self.tool.save_account("dreamina", "主要 Dreamina", "")
        second = self.tool.save_account("dreamina", "其他 Dreamina", "942")
        profile = f"subscription-quota-{first.id}"
        with patch("quota_core.dreamina_sign_in", return_value="741") as login:
            self.tool.connect_account(first.id, on_device_code=self.fail)
            login.assert_called_once_with(self.tool.directory, None, profile, self.fail, None)
        self.assertIsNone(self.tool.get_default("dreamina"))
        bound = self.tool.list_accounts()[-2]
        self.assertEqual((first.id, "741"), (bound.id, bound.identity))

        with patch("quota_core.dreamina_usage", return_value=(Limit("點數", credits=0),)) as read:
            snapshot = self.tool.refresh_account(first.id)
            read.assert_called_once_with(self.tool.directory, "741", profile)
        self.assertEqual(0, snapshot.limits[0].credits)
        self.assertIsNone(self.tool.get_snapshot(second.id))

    def test_dreamina_default_is_saved_only_after_normal_cli_authorization(self):
        account = self.tool.save_account("dreamina", "Dreamina", "741")
        profile = f"subscription-quota-{account.id}"
        with patch("quota_core.dreamina_sign_in", side_effect=["741", QuotaError("登入未完成")]):
            with self.assertRaises(QuotaError):
                self.tool.connect_account(account.id, make_default=True, on_device_code=self.fail)
        self.assertIsNone(self.tool.get_default("dreamina"))
        with patch("quota_core.dreamina_sign_in", return_value="741") as login:
            self.tool.connect_account(account.id, make_default=True, on_device_code=self.fail)
            self.assertEqual([profile, None], [call.args[2] for call in login.call_args_list])
        self.assertEqual(account.id, self.tool.get_default("dreamina"))

    def test_detection_is_idempotent_and_respects_removing_the_account(self):
        with patch.object(self.tool, "check_active", return_value="Current@example.com"):
            identity, detected = self.tool.detect_account("agy")
            self.assertEqual(identity, detected.identity)
            self.assertEqual(detected, self.tool.detect_account("agy")[1])
            self.assertIsNone(self.tool.get_default("agy"))
            self.tool.remove_account(detected.id)
            self.assertEqual((identity, None), self.tool.detect_account("agy"))
            self.assertNotIn(identity, self.tool.settings_file.read_text(encoding="utf-8"))

    def test_codex_reuses_matching_normal_cli_without_signing_in(self):
        profile = self.session(None)
        local = self.session("FIRST@example.com", 33)
        self.set_sessions({self.first.id: profile, "local": local})
        result = self.tool.refresh_account(self.first.id)
        self.assertEqual(67, result.limits[0].remaining_percent)
        profile.request.assert_not_called()
        local.sign_in.assert_not_called()

    def test_dreamina_reuses_normal_cli_only_for_matching_user(self):
        account = self.tool.save_account("dreamina", "Dreamina", "741")
        with patch("quota_core.dreamina_usage", side_effect=[QuotaError("尚未登入"), (Limit("點數", credits=30),)]) as read, \
                patch("quota_core.dreamina_active", return_value="741"):
            result = self.tool.refresh_account(account.id)
        self.assertEqual(30, result.limits[0].credits)
        self.assertEqual((self.tool.directory, "741"), read.call_args_list[-1].args)
        with patch("quota_core.dreamina_usage", side_effect=QuotaError("尚未登入")) as read, \
                patch("quota_core.dreamina_active", return_value="222"), self.assertRaises(QuotaError):
            self.tool.refresh_account(account.id)
        read.assert_called_once()
        self.assertEqual(result, self.tool.get_snapshot(account.id))


if __name__ == "__main__":
    unittest.main()
