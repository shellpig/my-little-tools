"""Receive a provider's documented status-line JSON on stdin."""
import json
import sys

from agy_provider import parse_statusline as agy_statusline
from claude_provider import active_identity, parse_statusline as claude_statusline
from quota_core import QuotaError, QuotaTool


def capture(tool, service_id, payload, account_id=None):
    if service_id == "agy":
        try:
            identity, limits = agy_statusline(payload)
        except QuotaError:
            return None
        return tool.capture_statusline(service_id, identity, limits)
    if service_id == "claude" and account_id:
        limits = claude_statusline(payload)
        if limits:
            identity = active_identity(tool.directory)
            return tool.capture_statusline(service_id, identity, limits, account_id=account_id)
    return None


def main():
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in ("claude", "agy"):
        return 1
    service_id = sys.argv[1]
    account_id = sys.argv[2] if len(sys.argv) == 3 else None
    try:
        snapshot = capture(QuotaTool(), service_id, json.load(sys.stdin.buffer), account_id)
    except (QuotaError, OSError, ValueError, UnicodeError):
        return 1
    if service_id == "claude" and snapshot is not None:
        sys.stdout.reconfigure(encoding="utf-8")
        print("  ·  ".join(f"{limit.name} 剩餘 {limit.remaining_percent:g}%" for limit in snapshot.limits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
