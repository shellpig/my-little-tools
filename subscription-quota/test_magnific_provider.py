import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import magnific_provider
from provider_support import AccountLoginRequired, QuotaError
from quota_core import QuotaTool


def result(data=None, text=None):
    content = [SimpleNamespace(type="text", text=text)] if text is not None else []
    return SimpleNamespace(structured_content=data, content=content, is_error=False)


class MagnificProviderTests(unittest.TestCase):
    @unittest.skipIf(magnific_provider.Client is None, "Magnific integration dependencies are optional")
    def test_reads_the_mcp_sdks_parsed_payload(self):
        from mcp.types import CallToolResult

        response = CallToolResult.model_validate({"content": [], "structuredContent": {"remainingCredits": 123}})
        limit, = magnific_provider._balance(magnific_provider._payload(response))
        self.assertEqual(limit.credits, 123)

    def test_reads_zero_balance_and_ignores_usage_totals(self):
        data = magnific_provider._payload(result(text='{"data":{"credits":{"remaining":0,"used":99},"plan":{"tier":"Plus"}}}'))
        limit, = magnific_provider._balance(data)
        self.assertEqual(limit.credits, 0)
        self.assertIn("Plus", limit.name)
        with self.assertRaises(QuotaError):
            magnific_provider._balance({"credits": {"used": 40, "total": 100}})

    def test_rejects_a_different_email(self):
        client = SimpleNamespace(call_tool=AsyncMock(return_value=result({"profile": {"email": "other@example.com"}})))
        with self.assertRaises(AccountLoginRequired):
            asyncio.run(magnific_provider._verified_profile(client, "test@example.com"))
        client.call_tool.assert_awaited_once_with("account_profile", {})

    @unittest.skipIf(magnific_provider.Client is None, "Magnific integration dependencies are optional")
    def test_session_is_encrypted_and_bound_to_its_own_account(self):
        session = {"tokens": {"access_token": "fixture-sensitive-token"}}
        encrypted = magnific_provider._protect(session, "account-a")
        self.assertNotIn("fixture-sensitive-token", encrypted)
        self.assertEqual(magnific_provider._unprotect(encrypted, "account-a"), session)
        with self.assertRaises(AccountLoginRequired):
            magnific_provider._unprotect(encrypted, "account-b")

    def test_connect_and_refresh_reuse_the_saved_snapshot_and_session(self):
        with tempfile.TemporaryDirectory() as directory:
            tool = QuotaTool(Path(directory))
            first = tool.save_account("magnific", "First", "first@example.com")
            second = tool.save_account("magnific", "Second", "second@example.com")
            first_limits = magnific_provider._balance({"remainingCredits": 125})

            def connect(account_id, email, encrypted_session, save_session, **kwargs):
                self.assertEqual((account_id, email, encrypted_session), (first.id, first.identity, None))
                self.assertIsNotNone(kwargs["on_auth"])
                save_session("encrypted-account-a")
                return first_limits

            with patch.object(magnific_provider, "read_usage", side_effect=connect):
                tool.connect_account(first.id, on_device_code=self.fail)
            reopened = QuotaTool(Path(directory))
            self.assertTrue(reopened.magnific_connected(first.id))
            self.assertFalse(reopened.magnific_connected(second.id))
            self.assertEqual(reopened.get_snapshot(first.id).limits, first_limits)

            with patch.object(magnific_provider, "read_usage", side_effect=AccountLoginRequired("Expired")) as refresh:
                with self.assertRaises(AccountLoginRequired):
                    reopened.refresh_account(first.id)
                self.assertEqual(refresh.call_args.args[2], "encrypted-account-a")
            self.assertEqual(reopened.get_snapshot(first.id).limits, first_limits)
            reopened.save_account("magnific", "First", "new@example.com", first.id)
            self.assertFalse(reopened.magnific_connected(first.id))
            self.assertIsNone(reopened.get_snapshot(first.id))
