"""Read quota data exposed by the Antigravity CLI's public interfaces."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from provider_support import AccountLoginRequired, Limit, QuotaError, number, reset_timestamp


def _limit(name, bucket):
    if not isinstance(bucket, dict) or bucket.get("disabled") is True:
        return None
    fraction = number(bucket.get("remaining_fraction"))
    if fraction is not None and not 0 <= fraction <= 1:
        fraction = None
    amount = number(bucket.get("remaining_amount"))
    return Limit(
        name=name,
        remaining_percent=None if fraction is None else fraction * 100,
        resets_at=reset_timestamp(bucket.get("reset_time")),
        remaining_count=amount if amount is not None and amount >= 0 else None,
    )


def parse_statusline(payload):
    """Read identity and quota together from a single CLI status-line payload."""
    if not isinstance(payload, dict):
        raise QuotaError("Antigravity 狀態列資料格式有誤。")
    email = payload.get("email")
    if not isinstance(email, str) or not email.strip():
        raise QuotaError("Antigravity 狀態列未提供登入帳號，無法核對身分。")
    quota = payload.get("quota")
    if not isinstance(quota, dict):
        raise QuotaError("Antigravity 狀態列未提供額度資料。")
    limits = []
    for bucket_id, bucket in quota.items():
        if not isinstance(bucket_id, str) or not bucket_id.strip():
            continue
        name = bucket_id
        if bucket_id.endswith("-weekly"):
            name = bucket_id.removesuffix("-weekly") + " · 每週"
        elif bucket_id.endswith("-5h"):
            name = bucket_id.removesuffix("-5h") + " · 5 小時"
        limit = _limit(name, bucket)
        if limit is not None:
            limits.append(limit)
    if not limits:
        raise QuotaError("Antigravity 狀態列未提供額度資料。")
    return email.strip(), tuple(limits)


def parse_cli_usage(payload):
    """Read an unassigned usage result; the CLI output need not contain identity."""
    if not isinstance(payload, dict):
        raise QuotaError("Antigravity 用量資料格式有誤。")
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise QuotaError("Antigravity 用量資料格式有誤。")
    limits = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        group_name = group.get("name")
        if not isinstance(group_name, str) or not group_name.strip():
            continue
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                continue
            name = bucket.get("name") or bucket.get("id")
            if not isinstance(name, str) or not name.strip():
                continue
            name = {"Five Hour Limit Remaining": "5 小時", "Weekly Limit Remaining": "每週"}.get(name, name)
            limit = _limit(f"{group_name.strip()} · {name.strip()}", bucket)
            if limit is not None:
                limits.append(limit)
    if not limits:
        raise QuotaError("Antigravity 未提供額度資料。")
    return tuple(limits)


def _find_executable():
    executable = shutil.which("agy.exe" if os.name == "nt" else "agy")
    if executable:
        return executable
    local_app_data = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    if local_app_data:
        installed = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        if installed.is_file():
            return str(installed)
    raise QuotaError("找不到 Antigravity CLI。請先安裝後重試。")


def _run(directory, *args):
    executable = _find_executable()
    try:
        result = subprocess.run(
            [executable, *args], cwd=directory, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError("Antigravity CLI 無法執行或回應逾時。") from exc
    if args == ("login", "--status") and result.returncode == 1:
        return None
    if result.returncode != 0:
        raise QuotaError("Antigravity CLI 無法取得登入狀態或額度。請確認已登入。")
    return result.stdout


def active_identity(directory):
    output = _run(directory, "login", "--status")
    if output is None:
        return None
    match = re.fullmatch(r"\s*Signed in as ([^\s@]+@[^\s@]+) \(Google OAuth\)\.\s*", output)
    if match is None:
        raise QuotaError("Antigravity CLI 未提供可核對的 Google 帳號。")
    return match.group(1)


def current_usage(directory, expected_identity):
    if not isinstance(expected_identity, str) or not expected_identity.strip():
        raise QuotaError("請先提供要核對的 Antigravity 帳號。")
    expected = expected_identity.strip().casefold()
    current = active_identity(directory)
    if current is None:
        raise AccountLoginRequired("Antigravity CLI 尚未登入。請使用「切換登入」。")
    if current.casefold() != expected:
        raise AccountLoginRequired("Antigravity 目前登入的帳號與設定不同。請使用「切換登入」。")
    output = _run(directory, "usage", "--json")
    current = active_identity(directory)
    if current is None or current.casefold() != expected:
        raise QuotaError("讀取期間 Antigravity 的登入帳號已變更。")
    try:
        payload = json.loads(output)
    except ValueError as exc:
        raise QuotaError("Antigravity 回傳的用量資料格式有誤。") from exc
    return parse_cli_usage(payload)


def sign_in_current(directory, expected_identity, cancel_event=None):
    if not isinstance(expected_identity, str) or not expected_identity.strip():
        raise QuotaError("請先提供要核對的 Antigravity 帳號。")
    expected = expected_identity.strip().casefold()
    if cancel_event is not None and cancel_event.is_set():
        raise QuotaError("已取消登入。")
    try:
        current = active_identity(directory)
    except QuotaError:
        current = None
    if current and current.casefold() == expected:
        return
    executable = _find_executable()
    try:
        process = subprocess.Popen(
            [executable, "login", "--no-browser"], cwd=directory,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    except OSError as exc:
        raise QuotaError("無法啟動 Antigravity 登入。") from exc
    deadline = time.monotonic() + 15 * 60
    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                raise QuotaError("已取消登入。")
            if time.monotonic() >= deadline:
                raise QuotaError("等待 Antigravity 登入逾時。")
            time.sleep(0.2)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    if process.returncode != 0:
        raise QuotaError("Antigravity 登入未完成。")
    current = active_identity(directory)
    if current is None or current.casefold() != expected:
        raise QuotaError("Antigravity 登入的帳號與設定不同。請在官方 CLI 切換後重試。")
