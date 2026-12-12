import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import media_providers
import quota_core
from provider_support import AccountLoginRequired, Limit, QuotaError


class HiggsfieldSwitchTests(unittest.TestCase):
    def test_browser_check_prevents_starting_cli(self):
        with patch.object(media_providers, 'supported_windows_browser', return_value=False), \
                patch.object(media_providers.subprocess, 'Popen') as launch:
            with self.assertRaises(QuotaError):
                media_providers.higgsfield_sign_in(Path('.'), 'a@example.com', None, self.fail, self.fail)
            launch.assert_not_called()

    def test_switch_restores_saved_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            process = Mock(returncode=0)
            process.poll.side_effect = (None, 0, 0)

            def launch(*args, env, **kwargs):
                page = Path(env['TEMP']) / 'higgsfield-auth-test' / 'sign-in.html'
                page.parent.mkdir()
                page.write_text('test', encoding='utf-8')
                self.assertEqual(env['PATH'], '')
                return process

            workspaces = [{'id': 'old', 'is_selected': True}, {'id': 'saved', 'is_selected': False}]
            authorize = Mock()
            limits = (Limit('Saved workspace', credits=60),)
            executable = directory / 'higgsfield.exe'
            with patch.object(media_providers, 'supported_windows_browser', return_value=True), \
                    patch.object(media_providers, '_higgsfield_executable', return_value=executable), \
                    patch.object(media_providers.subprocess, 'Popen', side_effect=launch), \
                    patch.object(media_providers.time, 'sleep'), \
                    patch.object(media_providers, '_higgsfield_run', side_effect=[workspaces, None]) as run, \
                    patch.object(media_providers, 'higgsfield_usage', return_value=(limits, 'saved')):
                result = media_providers.higgsfield_sign_in(directory, 'a@example.com', 'saved', authorize, self.fail)

            self.assertEqual(result, (limits, 'saved'))
            authorize.assert_called_once()
            self.assertTrue(authorize.call_args.args[0].endswith('/sign-in.html'))
            run.assert_called_with(directory, executable, 'workspace', 'set', 'saved', read_json=False)

    def test_workspace_and_balance_survive_wrong_account_and_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            tool = quota_core.QuotaTool(Path(temp))
            a = tool.save_account('higgsfield', 'Account A', 'a@example.com')
            b = tool.save_account('higgsfield', 'Account B', 'b@example.com')
            a_limits = (Limit('A workspace', credits=1.5),)
            b_limits = (Limit('B workspace', credits=60),)
            with patch.object(quota_core, 'higgsfield_usage', side_effect=[(a_limits, 'a-workspace'),
                                                                         (b_limits, 'b-workspace')]):
                tool.refresh_account(a.id)
                tool.refresh_account(b.id)

            reopened = quota_core.QuotaTool(Path(temp))
            with patch.object(quota_core, 'higgsfield_sign_in', side_effect=AccountLoginRequired('Different account')) as sign_in:
                with self.assertRaises(AccountLoginRequired):
                    reopened.connect_account(a.id, switch_current=True, on_device_code=self.fail)
            self.assertEqual(sign_in.call_args.args[2], 'a-workspace')
            self.assertEqual(reopened.get_snapshot(a.id).limits, a_limits)
            self.assertEqual(reopened.get_snapshot(b.id).limits, b_limits)
