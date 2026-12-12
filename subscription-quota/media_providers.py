"""Read supported media-service balances through their official CLIs."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from provider_support import Limit, QuotaError, number, reset_timestamp


def _higgsfield_status(directory):
    executable = (shutil.which("higgsfield.exe") or shutil.which("higgsfield.cmd")
                  if os.name == "nt" else shutil.which("higgsfield"))
    if not executable:
        candidate = Path(directory) / "tools" / ("higgsfield.exe" if os.name == "nt" else "higgsfield")
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise QuotaError("找不到 Higgsfield CLI。請先依官方指引安裝並登入。")
    try:
        result = subprocess.run(
            [executable, "account", "status", "--json", "--no-color"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=25, check=False,
            cwd=directory,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError("無法讀取 Higgsfield CLI 狀態。請確認 CLI 已安裝並登入後重試。") from exc
    if result.returncode:
        raise QuotaError("Higgsfield 無法取得帳戶狀態。請確認登入及計費工作區後重試。")
    try:
        status = json.loads(result.stdout)
    except ValueError as exc:
        raise QuotaError("Higgsfield CLI 回傳的帳戶狀態格式不符。") from exc
    if not isinstance(status, dict):
        raise QuotaError("Higgsfield CLI 回傳的帳戶狀態格式不符。")
    return status


def _email(status):
    email = status.get("email")
    if not isinstance(email, str) or not email.strip():
        raise QuotaError("Higgsfield 未提供登入帳號，無法核對身分。")
    return email.strip()


def higgsfield_active(directory, profile=None):
    """Return the current CLI login; isolated profiles are not documented."""
    if profile is not None:
        raise QuotaError("Higgsfield CLI 尚未提供可確認的獨立登入設定。")
    return _email(_higgsfield_status(directory))


def higgsfield_usage(directory, expected_identity):
    """Read the current login's selected billing workspace, checking its email."""
    status = _higgsfield_status(directory)
    email = _email(status)
    if (not isinstance(expected_identity, str) or not expected_identity.strip()
            or email.casefold() != expected_identity.strip().casefold()):
        raise QuotaError("Higgsfield 目前登入帳號與此列設定的電子郵件不同。")
    credits = number(status.get("credits"))
    if credits is None or credits < 0:
        raise QuotaError("Higgsfield 未提供可用的點數餘額。")
    return (Limit(name="目前計費工作區點數", credits=credits),)


def _dreamina_run(directory, executable, args):
    try:
        result = subprocess.run(
            [executable, *args, "--format", "json", "--non-interactive"],
            cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
            timeout=25, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError("無法啟動 Dreamina CLI 或等待回應逾時。") from exc
    if result.returncode:
        raise QuotaError("Dreamina 無法取得帳戶資訊。請確認登入及 CLI 版本後重試。")
    try:
        response = json.loads(result.stdout)
    except ValueError as exc:
        raise QuotaError("Dreamina CLI 回傳的格式不符。") from exc
    if not isinstance(response, dict) or response.get("ok") is not True or not isinstance(response.get("data"), dict):
        raise QuotaError("Dreamina CLI 未提供可用的帳戶資訊。")
    return response["data"]


def _dreamina_profile(profile):
    if profile is None:
        return []
    if not isinstance(profile, str) or not re.fullmatch(r"subscription-quota-[0-9a-f]{32}", profile):
        raise QuotaError("Dreamina 帳號識別碼格式有誤。")
    return ["--profile", profile]


def _dreamina_executable(directory):
    executable = shutil.which("dreamina-canvas.exe" if os.name == "nt" else "dreamina-canvas")
    if not executable:
        candidate = Path(directory) / "tools" / ("dreamina-canvas.exe" if os.name == "nt" else "dreamina-canvas")
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise QuotaError("找不到 Dreamina 全球版 CLI。請先依官方指引安裝。")
    schema = _dreamina_run(directory, executable, ["schema", "auth", "account"])
    if schema.get("distribution") != "global" or schema.get("command") != "dreamina-canvas auth account":
        raise QuotaError("Dreamina CLI 不是支援的全球版或缺少帳戶查詢功能。")
    return executable


def _dreamina_account(directory, profile):
    executable = _dreamina_executable(directory)
    return _dreamina_run(directory, executable, ["auth", "account", *_dreamina_profile(profile)])


def _dreamina_identity(account):
    user_id = account.get("userId")
    if type(user_id) is not int or user_id <= 0:
        raise QuotaError("Dreamina 未提供可核對的使用者 ID。")
    return str(user_id)


def dreamina_active(directory, profile=None):
    executable = _dreamina_executable(directory)
    args = _dreamina_profile(profile)
    status = _dreamina_run(directory, executable, ["auth", "status", *args])
    if status.get("loggedIn") is False:
        return None
    return _dreamina_identity(_dreamina_run(directory, executable, ["auth", "account", *args]))


def dreamina_usage(directory, expected_identity, profile=None):
    account = _dreamina_account(directory, profile)
    if _dreamina_identity(account) != str(expected_identity).strip():
        raise QuotaError("Dreamina 登入帳號與此列設定的使用者 ID 不同。")
    credits = account.get("credits")
    balance = number(credits.get("available")) if isinstance(credits, dict) else None
    if balance is None:
        balance = number(account.get("availableCredits"))
    if balance is None or balance < 0:
        raise QuotaError("Dreamina 未提供可用的點數餘額。")
    limits = [Limit(name="個人點數", credits=balance)]
    if isinstance(credits, dict) and isinstance(credits.get("details"), list):
        for detail in credits["details"]:
            if not isinstance(detail, dict):
                continue
            amount = number(detail.get("available"))
            expiry = reset_timestamp(detail.get("expiresAt"))
            if amount is not None and amount >= 0 and expiry is not None:
                limits.append(Limit(name="到期點數明細", credits=amount, expires_at=expiry))
    return tuple(limits)


def dreamina_sign_in(directory, expected_identity, profile, on_device_code, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        raise QuotaError("已取消登入。")
    executable = _dreamina_executable(directory)
    args = _dreamina_profile(profile)
    current = None
    try:
        current = _dreamina_identity(_dreamina_run(directory, executable, ["auth", "account", *args]))
    except QuotaError:
        pass
    if current is not None and (expected_identity is None or current == expected_identity):
        return current
    replace_login = ["--force"] if current is not None else []
    login = _dreamina_run(directory, executable, ["auth", "login", "--no-browser", *replace_login, *args])
    if login.get("status") == "authorization_required":
        challenge = login.get("challenge")
        if not isinstance(challenge, dict):
            raise QuotaError("Dreamina 未提供可用的登入授權資訊。")
        code = challenge.get("deviceCode")
        user_code = challenge.get("userCode")
        url = challenge.get("verificationUriComplete") or challenge.get("verificationUri")
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parsed = None
        if (not isinstance(code, str) or not code or not isinstance(user_code, str)
                or not parsed or parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or not (parsed.hostname == "capcut.com" or parsed.hostname.endswith(".capcut.com"))):
            raise QuotaError("Dreamina 回傳的登入資訊格式不符。")
        on_device_code(url, user_code)
        try:
            process = subprocess.Popen(
                [executable, "auth", "wait", "--device-code", code, "--timeout", "5m",
                 *args, "--format", "json", "--non-interactive"],
                cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise QuotaError("無法等待 Dreamina 登入授權。") from exc
        try:
            deadline = time.monotonic() + 310
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise QuotaError("已取消登入。")
                if time.monotonic() >= deadline:
                    raise QuotaError("等待 Dreamina 登入授權逾時。")
                try:
                    output, _ = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        try:
            response = json.loads(output)
        except ValueError as exc:
            raise QuotaError("Dreamina 登入回應格式不符。") from exc
        if (process.returncode or not isinstance(response, dict) or response.get("ok") is not True
                or not isinstance(response.get("data"), dict) or response["data"].get("status") != "logged_in"):
            raise QuotaError("Dreamina 登入未完成或已逾時。")
    elif login.get("status") not in ("logged_in", "reused"):
        raise QuotaError("Dreamina 登入未完成。")
    actual = dreamina_active(directory, profile)
    if actual is None:
        raise QuotaError("Dreamina 尚未完成登入授權。")
    if expected_identity is not None and actual != expected_identity:
        raise QuotaError("Dreamina 登入帳號與設定的使用者 ID 不同。")
    return actual
