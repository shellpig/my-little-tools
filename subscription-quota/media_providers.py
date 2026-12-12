"""Read supported media-service balances through their official CLIs."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from provider_support import AccountLoginRequired, Limit, QuotaError, number, reset_timestamp, supported_windows_browser


DREAMINA_CREDIT_DETAIL = "到期點數明細"


def _higgsfield_executable(directory):
    executable = (shutil.which("higgsfield.exe") or shutil.which("higgsfield.cmd")
                  if os.name == "nt" else shutil.which("higgsfield"))
    if not executable:
        candidate = Path(directory) / "tools" / ("higgsfield.exe" if os.name == "nt" else "higgsfield")
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise QuotaError("找不到 Higgsfield CLI。請先依官方指引安裝並登入。")
    return executable


def _higgsfield_run(directory, executable, *args, read_json=True):
    try:
        result = subprocess.run(
            [executable, *args, "--json", "--no-color"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=25, check=False,
            cwd=directory,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError("無法讀取 Higgsfield CLI 狀態。請確認 CLI 已安裝並登入後重試。") from exc
    if result.returncode:
        if "no workspace selected" in (result.stdout + result.stderr).casefold():
            raise QuotaError("Higgsfield 尚未選擇計費工作區。請使用「切換登入」。")
        raise QuotaError("Higgsfield 無法取得帳戶狀態。請確認登入及計費工作區後重試。")
    if not read_json:
        return
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise QuotaError("Higgsfield CLI 回傳的帳戶狀態格式不符。") from exc


def _higgsfield_status(directory, executable):
    status = _higgsfield_run(directory, executable, "account", "status")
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
    return _email(_higgsfield_status(directory, _higgsfield_executable(directory)))


def _higgsfield_workspace(directory, executable):
    workspace = _higgsfield_run(directory, executable, "workspace", "status")
    if (not isinstance(workspace, dict) or not workspace.get("id")
            or not isinstance(workspace["id"], str)):
        raise QuotaError("Higgsfield 尚未選擇可辨識的計費工作區。請使用「切換登入」。")
    return workspace


def higgsfield_usage(directory, expected_identity):
    """Read the current login's selected billing workspace, checking its email."""
    if not isinstance(expected_identity, str) or not expected_identity.strip():
        raise AccountLoginRequired("請先在帳號設定填寫 Higgsfield 登入的電子郵件。")
    executable = _higgsfield_executable(directory)
    workspace = _higgsfield_workspace(directory, executable)
    status = _higgsfield_status(directory, executable)
    email = _email(status)
    if email.casefold() != expected_identity.strip().casefold():
        raise AccountLoginRequired("Higgsfield 目前登入帳號與此列的電子郵件不同。請使用「切換登入」。")
    credits = number(status.get("credits"))
    if credits is None or credits < 0:
        raise QuotaError("Higgsfield 未提供可用的點數餘額。")
    if _higgsfield_workspace(directory, executable)["id"] != workspace["id"]:
        raise QuotaError("讀取期間 Higgsfield 計費工作區已變更。請重新更新。")
    name = workspace.get("name")
    label = f"{name.strip()} 工作區點數" if isinstance(name, str) and name.strip() else "個人工作區點數"
    return (Limit(name=label, credits=credits),), workspace["id"]


def higgsfield_sign_in(directory, expected_identity, workspace_id, on_device_code, on_workspace, cancel_event=None):
    if not expected_identity.strip():
        raise QuotaError("請先在帳號設定填寫 Higgsfield 登入的電子郵件。")
    if cancel_event is not None and cancel_event.is_set():
        raise QuotaError("已取消登入。")
    if not supported_windows_browser(html=True):
        raise QuotaError("請先將 Windows 的預設瀏覽器及 HTML 檔案預設開啟程式設為 Chrome 或 Firefox。")
    executable = _higgsfield_executable(directory)
    with tempfile.TemporaryDirectory(prefix="higgsfield-login-", dir=directory) as temp:
        # Let the Go CLI write its documented local sign-in page. The lookup for its
        # browser launcher has an empty PATH so the dashboard can open the page privately.
        env = {**os.environ, "TEMP": temp, "TMP": temp}
        if Path(executable).suffix.casefold() == ".exe":
            env.update(PATH="", NoDefaultCurrentDirectoryInExePath="1")
        try:
            process = subprocess.Popen(
                [executable, "auth", "login"], cwd=directory, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise QuotaError("無法啟動 Higgsfield CLI 登入。") from exc
        deadline = time.monotonic() + 5 * 60
        presented = False
        try:
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    raise QuotaError("已取消登入。")
                if time.monotonic() >= deadline:
                    raise QuotaError("等待 Higgsfield 登入授權逾時。")
                if not presented:
                    page = next(Path(temp).glob("higgsfield-auth-*/sign-in.html"), None)
                    if page is not None:
                        on_device_code(page.as_uri(), "")
                        presented = True
                time.sleep(0.2)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise QuotaError("Higgsfield 登入未完成。請重新開啟授權頁面。")

    if cancel_event is not None and cancel_event.is_set():
        raise QuotaError("已取消登入。")
    workspaces = _higgsfield_run(directory, executable, "workspace", "list")
    if not isinstance(workspaces, list) or not workspaces:
        raise QuotaError("Higgsfield 沒有提供可選的計費工作區。")
    if not all(isinstance(workspace, dict) and isinstance(workspace.get("id"), str)
               and re.fullmatch(r"[A-Za-z0-9_-]+", workspace["id"])
               for workspace in workspaces):
        raise QuotaError("Higgsfield 回傳的工作區清單格式不符。")
    ids = {workspace["id"] for workspace in workspaces}
    current = next((workspace["id"] for workspace in workspaces if workspace.get("is_selected") is True), None)
    selected = workspace_id if workspace_id in ids else current
    if selected is None:
        if len(workspaces) == 1:
            selected = workspaces[0]["id"]
        elif on_workspace is not None:
            selected = on_workspace(workspaces)
    if selected not in ids or (cancel_event is not None and cancel_event.is_set()):
        raise QuotaError("已取消選擇 Higgsfield 工作區。")
    if selected != current:
        _higgsfield_run(directory, executable, "workspace", "set", selected, read_json=False)
    limits, verified_workspace = higgsfield_usage(directory, expected_identity)
    if verified_workspace != selected:
        raise QuotaError("Higgsfield 的工作區與選擇不符。請重新切換登入。")
    return limits, verified_workspace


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
                limits.append(Limit(name=DREAMINA_CREDIT_DETAIL, credits=amount, expires_at=expiry))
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
