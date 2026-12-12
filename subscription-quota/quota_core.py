import json
import os
import re
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import msvcrt

import agy_provider
import magnific_provider
from codex_client import CodexClient, QuotaError
from claude_provider import active_identity as claude_active, current_usage as claude_usage
from claude_provider import sign_in_current as claude_sign_in
from media_providers import (
    dreamina_active, dreamina_sign_in, dreamina_usage, higgsfield_active, higgsfield_sign_in, higgsfield_usage,
)
from provider_support import AccountLoginRequired, Limit, number, reset_timestamp


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    links: tuple[tuple[str, str], ...]
    mode: str = "manual"

    @property
    def supported(self):
        return self.mode != "manual"


SERVICES = (
    Service("codex", "ChatGPT / Codex", (("ChatGPT", "https://chatgpt.com/"),
                                         ("官方用量", "https://chatgpt.com/codex/settings/usage")), "codex"),
    Service("claude", "Claude Code", (("Claude", "https://claude.ai/"),
                                      ("官方用量", "https://claude.ai/settings/usage")), "statusline"),
    Service("agy", "Gemini AGY", (("Antigravity", "https://antigravity.google/"),), "agy"),
    Service("dreamina", "Dreamina", (("Dreamina", "https://dreamina.capcut.com/"),
                                    ("CLI 安裝", "https://dreamina.capcut.com/ai-tool/install?from_page=top_navigation")),
            "dreamina"),
    Service("higgsfield", "Higgsfield", (("Higgsfield", "https://higgsfield.ai/"),
                                        ("帳戶", "https://higgsfield.ai/me/settings"),
                                        ("CLI 安裝", "https://github.com/higgsfield-ai/cli#install")), "active"),
    Service("magnific", "Magnific", (("Magnific", "https://www.magnific.com/zh/app"),), "magnific"),
)
SERVICES_BY_ID = {service.id: service for service in SERVICES}
CLI_IDENTITY_READERS = {
    "agy": agy_provider.active_identity,
    "claude": claude_active,
    "dreamina": dreamina_active,
    "higgsfield": higgsfield_active,
}
CLI_USAGE_READERS = {
    "agy": agy_provider.current_usage,
}


@dataclass(frozen=True)
class Account:
    id: str
    service_id: str
    label: str
    identity: str


@dataclass(frozen=True)
class Snapshot:
    checked_at: str
    limits: tuple[Limit, ...]
    source: str = "cli"


@contextmanager
def file_lock(path, *, wait=True):
    try:
        handle = path.open("a+b")
    except OSError as exc:
        raise QuotaError("無法開啟本機設定目錄。") from exc
    with handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise QuotaError("另一個額度看板正在操作。請等它完成後重試。") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def limit_window_name(minutes, fallback):
    if type(minutes) is not int or minutes <= 0:
        return fallback
    if minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes % 60 == 0:
        return f"{minutes // 60} 小時"
    return f"{minutes} 分鐘"


def codex_limits(result):
    limits = []
    buckets = result.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        buckets = {"codex": result.get("rateLimits")}
    credits_added = False
    for bucket_id, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        title = bucket.get("limitName") or bucket.get("limitId") or bucket_id
        if title == "codex":
            title = "Codex"
        for key, fallback in (("primary", "短期"), ("secondary", "長期")):
            window = bucket.get(key)
            if not isinstance(window, dict):
                continue
            used = number(window.get("usedPercent"))
            if used is None:
                continue
            limits.append(Limit(
                name=f"{title} · {limit_window_name(window.get('windowDurationMins'), fallback)}",
                remaining_percent=max(0.0, min(100.0, 100 - used)),
                resets_at=reset_timestamp(window.get("resetsAt")),
            ))
        credits = bucket.get("credits")
        if not credits_added and isinstance(credits, dict):
            balance = number(credits.get("balance"))
            if credits.get("unlimited") is True:
                limits.append(Limit(name="加購點數 · 無上限"))
                credits_added = True
            elif balance is not None:
                limits.append(Limit(name="加購點數", credits=balance))
                credits_added = True
    return tuple(limits)


class QuotaTool:
    def __init__(self, data_directory=None):
        if data_directory is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise QuotaError("找不到 Windows 本機應用程式資料目錄。")
            data_directory = Path(local_app_data) / "SubscriptionQuota"
        try:
            self.directory = Path(data_directory).resolve()
            if self.directory.is_relative_to(Path(__file__).resolve().parents[1]):
                raise QuotaError("請將帳號設定留在 Git 專案之外的本機目錄。")
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise QuotaError("無法建立本機帳號設定目錄。") from exc
        self.settings_file = self.directory / "accounts.json"

    @contextmanager
    def _state(self, *, write=False):
        with file_lock(self.directory / "accounts.lock"):
            try:
                state = json.loads(self.settings_file.read_text(encoding="utf-8"))
            except FileNotFoundError:
                state = {"accounts": [], "defaults": {}, "snapshots": {}}
            except (OSError, ValueError) as exc:
                raise QuotaError("無法讀取本機帳號設定。請檢查 accounts.json。") from exc
            if (not isinstance(state, dict) or not isinstance(state.get("accounts"), list)
                    or not isinstance(state.get("defaults"), dict) or not isinstance(state.get("snapshots"), dict)):
                raise QuotaError("本機 accounts.json 格式有誤。")
            yield state
            if write:
                self._write_state(state)

    def _write_state(self, state):
        staged_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory,
                                             prefix="accounts-", suffix=".tmp", delete=False) as staged:
                staged_path = Path(staged.name)
                json.dump(state, staged, ensure_ascii=False, indent=2, allow_nan=False)
                staged.write("\n")
            staged_path.replace(self.settings_file)
        except (OSError, ValueError) as exc:
            raise QuotaError("無法儲存本機帳號設定。請檢查檔案權限後重試。") from exc
        finally:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)

    def list_accounts(self):
        with self._state() as state:
            try:
                accounts = [Account(**record) for record in state["accounts"]]
            except TypeError as exc:
                raise QuotaError("本機 accounts.json 的帳號欄位有誤。") from exc
        if any(not all(isinstance(value, str) for value in asdict(account).values()) for account in accounts):
            raise QuotaError("本機 accounts.json 的帳號欄位有誤。")
        return accounts

    def _account(self, account_id):
        for account in self.list_accounts():
            if account.id == account_id:
                return account
        raise QuotaError("這個帳號已從看板移除。")

    @staticmethod
    def _identity_key(service_id, identity):
        return sha256(f"{service_id}\0{identity.casefold()}".encode()).hexdigest()

    @staticmethod
    def _matching_account(state, service_id, identity):
        for record in state["accounts"]:
            if record["service_id"] == service_id and record["identity"].casefold() == identity.casefold():
                return Account(**record)
        return None

    def detect_account(self, service_id):
        identity = self.check_active(service_id)
        if not identity:
            return None, None
        identity = identity.strip()
        key = self._identity_key(service_id, identity)
        with self._state() as state:
            account = self._matching_account(state, service_id, identity)
            if account or key in state.get("dismissed_cli_accounts", []):
                return identity, account
        with self._state(write=True) as state:
            account = self._matching_account(state, service_id, identity)
            if account or key in state.get("dismissed_cli_accounts", []):
                return identity, account
            label = identity.split("@", 1)[0] if "@" in identity else "CLI 帳號"
            account = Account(uuid4().hex, service_id, label, identity)
            state["accounts"].append(asdict(account))
            return identity, account

    def save_account(self, service_id, label, identity, account_id=None):
        label, identity = label.strip(), identity.strip()
        if service_id not in SERVICES_BY_ID or not label:
            raise QuotaError("請填寫帳號名稱並選擇服務。")
        if service_id == "codex" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", identity):
            raise QuotaError("請輸入此 ChatGPT 帳號的電子郵件，以便登入後核對。")
        if service_id == "magnific" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", identity):
            raise QuotaError("請輸入 Magnific 登入信箱，以便核對點數所屬帳號。")
        with file_lock(self.directory / "codex.lock", wait=False), self._state(write=True) as state:
            records = state["accounts"]
            for record in records:
                if (identity and record["id"] != account_id and record["service_id"] == service_id
                        and record["identity"].casefold() == identity.casefold()):
                    raise QuotaError("這個帳號已加入看板。")
            if account_id is None:
                account = Account(uuid4().hex, service_id, label, identity)
                records.append(asdict(account))
                return account
            for index, record in enumerate(records):
                if record["id"] == account_id and record["service_id"] == service_id:
                    account = Account(account_id, service_id, label, identity)
                    if record["identity"].casefold() != identity.casefold():
                        self._forget_snapshot_and_default(state, account_id, service_id)
                    records[index] = asdict(account)
                    return account
            raise QuotaError("找不到要更新的帳號。")

    @staticmethod
    def _forget_snapshot_and_default(state, account_id, service_id):
        state["snapshots"].pop(account_id, None)
        if service_id == "dreamina":
            state.get("dreamina_credit_labels", {}).pop(account_id, None)
        if service_id == "higgsfield":
            state.get("higgsfield_workspaces", {}).pop(account_id, None)
        if service_id == "magnific":
            state.get("magnific_sessions", {}).pop(account_id, None)
        if state["defaults"].get(service_id) == account_id:
            state["defaults"].pop(service_id)

    def remove_account(self, account_id):
        account = self._account(account_id)
        with file_lock(self.directory / "codex.lock", wait=False), self._state(write=True) as state:
            state["accounts"] = [record for record in state["accounts"] if record["id"] != account_id]
            self._forget_snapshot_and_default(state, account_id, account.service_id)
            if account.identity:
                key = self._identity_key(account.service_id, account.identity)
                dismissed = state.setdefault("dismissed_cli_accounts", [])
                if key not in dismissed:
                    dismissed.append(key)

    def get_default(self, service_id):
        with self._state() as state:
            return state["defaults"].get(service_id)

    @staticmethod
    def _normalize_service_order(saved_order):
        available = {service.id: None for service in SERVICES}
        if not isinstance(saved_order, list):
            return list(available)
        ordered = dict.fromkeys(
            service_id for service_id in saved_order
            if isinstance(service_id, str) and service_id in available
        )
        return list(ordered | available)

    def service_order(self):
        with self._state() as state:
            return self._normalize_service_order(state.get("service_order"))

    def save_service_order(self, service_ids):
        with self._state(write=True) as state:
            state["service_order"] = self._normalize_service_order(service_ids)

    def ui_scale(self):
        with self._state() as state:
            value = state.get("ui_scale")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return max(0.8, min(1.5, round(float(value), 2)))
            return 1.1

    def save_ui_scale(self, scale):
        clamped = max(0.8, min(1.5, round(float(scale), 2)))
        with self._state(write=True) as state:
            state["ui_scale"] = clamped
        return clamped

    def set_dreamina_credit_labels(self, account_id, labels):
        account = self._account(account_id)
        if account.service_id != "dreamina":
            raise QuotaError("只有 Dreamina 帳號可設定到期點數名稱。")
        with self._state(write=True) as state:
            self._check_record(state, account)
            state.setdefault("dreamina_credit_labels", {})[account_id] = {
                str(expiry): name for expiry, name in labels.items()
            }

    def get_snapshot(self, account_id):
        with self._state() as state:
            snapshot = state["snapshots"].get(account_id)
            labels = state.get("dreamina_credit_labels", {}).get(account_id, {})
        if snapshot is None:
            return None
        try:
            limits = tuple(Limit(**limit) for limit in snapshot["limits"])
            if labels:
                expiries = Counter(limit.expires_at for limit in limits if limit.credits is not None)
                limits = tuple(
                    replace(limit, name=labels[str(limit.expires_at)])
                    if limit.credits is not None and expiries[limit.expires_at] == 1 and str(limit.expires_at) in labels
                    else limit
                    for limit in limits
                )
            return Snapshot(snapshot["checked_at"], limits, snapshot.get("source", "cli"))
        except (KeyError, TypeError) as exc:
            raise QuotaError("本機 accounts.json 的額度紀錄有誤。") from exc

    def _codex_profile(self, account):
        if account.service_id != "codex":
            raise QuotaError("此服務的額度查詢尚未接通。")
        if not re.fullmatch(r"[0-9a-f]{32}", account.id):
            raise QuotaError("本機帳號識別碼格式有誤。")
        profile = (self.directory / "codex-profiles" / account.id).resolve()
        if not profile.is_relative_to(self.directory):
            raise QuotaError("帳號登入目錄必須位於本機應用程式資料內。")
        return profile

    @staticmethod
    def _confirm_identity(client, account):
        current = client.active_email()
        if current is None:
            raise QuotaError("此帳號尚未連接。請先協助登入。")
        if current.casefold() != account.identity.casefold():
            raise QuotaError("登入帳號與設定的電子郵件不同。請選擇正確的帳號後重試。")

    @staticmethod
    def _check_record(state, account):
        for record in state["accounts"]:
            if record["id"] == account.id and record["identity"].casefold() == account.identity.casefold():
                return
        raise QuotaError("帳號設定已變更。請重新整理後重試。")

    def refresh_account(self, account_id):
        account = self._account(account_id)
        mode = SERVICES_BY_ID[account.service_id].mode
        if mode == "magnific":
            with file_lock(self.directory / "codex.lock", wait=False):
                return self._update_magnific(account)
        if mode == "statusline":
            with file_lock(self.directory / "codex.lock", wait=False):
                limits = claude_usage(self.directory, account.identity)
                return self._save_snapshot(account, limits, "oauth")
        if mode == "dreamina":
            with file_lock(self.directory / "codex.lock", wait=False):
                identity = self._dreamina_id(account)
                if identity is None:
                    raise AccountLoginRequired("請先協助登入，讓看板取得 Dreamina 使用者 ID。")
                limits = self._read_dreamina(account, identity)
                return self._save_snapshot(account, limits)
        if mode == "active":
            with file_lock(self.directory / "codex.lock", wait=False):
                limits, workspace_id = higgsfield_usage(self.directory, account.identity)
                return self._save_snapshot(account, limits, workspace_id=workspace_id)
        if mode == "agy":
            if not account.identity:
                raise AccountLoginRequired("請先在帳號設定填寫 CLI 登入的電子郵件。")
            read_usage = CLI_USAGE_READERS.get(account.service_id)
            if read_usage is None:
                raise QuotaError("找不到這個服務的 CLI 額度查詢。")
            with file_lock(self.directory / "codex.lock", wait=False):
                limits = read_usage(self.directory, account.identity)
                return self._save_snapshot(account, limits)
        if mode == "manual":
            raise QuotaError("請由服務帳戶頁查看後，使用「記錄額度」。")
        profile = self._codex_profile(account)
        with file_lock(self.directory / "codex.lock", wait=False):
            limits = self._read_codex(account, profile)
            return self._save_snapshot(account, limits)

    def magnific_connected(self, account_id):
        with self._state() as state:
            return bool(state.get("magnific_sessions", {}).get(account_id))

    def _update_magnific(self, account, *, on_auth=None, cancel_event=None):
        with self._state() as state:
            self._check_record(state, account)
            session = state.get("magnific_sessions", {}).get(account.id)

        def save_session(encrypted):
            with self._state(write=True) as state:
                self._check_record(state, account)
                state.setdefault("magnific_sessions", {})[account.id] = encrypted

        limits = magnific_provider.read_usage(account.id, account.identity, session, save_session,
                                              on_auth=on_auth, cancel_event=cancel_event)
        return self._save_snapshot(account, limits, "mcp")

    def _read_codex(self, account, profile):
        expected = account.identity.casefold()
        profile_error = None
        for source in (profile, None):
            try:
                with CodexClient(self.directory, source) as client:
                    current = client.active_email()
                    if not current or current.casefold() != expected:
                        continue
                    limits = codex_limits(client.request("account/rateLimits/read"))
                    self._confirm_identity(client, account)
                    return limits
            except QuotaError as exc:
                if source is None:
                    raise
                profile_error = exc
        if profile_error is not None:
            raise profile_error
        raise AccountLoginRequired("尚未找到符合此帳號的 Codex 登入。請登入此帳號後重試。")

    def _read_dreamina(self, account, identity):
        profile = self._dreamina_profile(account)
        try:
            return dreamina_usage(self.directory, identity, profile)
        except QuotaError as profile_error:
            try:
                current = dreamina_active(self.directory)
            except QuotaError:
                raise profile_error from None
            if current == identity:
                return dreamina_usage(self.directory, identity)
            try:
                current = dreamina_active(self.directory, profile)
            except QuotaError:
                raise profile_error from None
            if current != identity:
                raise AccountLoginRequired("尚未找到符合此帳號的 Dreamina 登入。請登入此帳號後重試。") from None
            raise

    def _save_snapshot(self, account, limits, source="cli", *, workspace_id=None):
        if not limits:
            raise QuotaError("服務目前未提供額度數值。保留上次更新的資料。")
        snapshot = Snapshot(datetime.now(timezone.utc).isoformat(), tuple(limits), source)
        with self._state(write=True) as state:
            self._check_record(state, account)
            state["snapshots"][account.id] = asdict(snapshot)
            if workspace_id is not None:
                state.setdefault("higgsfield_workspaces", {})[account.id] = workspace_id
        return snapshot

    def capture_statusline(self, service_id, identity, limits, *, account_id=None):
        if not identity or not limits:
            return None
        for account in self.list_accounts():
            if (account.service_id == service_id and account.identity.casefold() == identity.casefold()
                    and (account_id is None or account_id == account.id)):
                return self._save_snapshot(account, limits, "statusline")
        return None

    def record_manual(self, account_id, label, amount_string, as_percent):
        account = self._account(account_id)
        amount = number(amount_string)
        if amount is None or amount < 0 or (as_percent and amount > 100):
            raise QuotaError("請輸入有效的剩餘額度。百分比範圍為 0 到 100。")
        name = label.strip() or ("剩餘額度" if as_percent else "可用點數")
        limit = Limit(name, remaining_percent=amount) if as_percent else Limit(name, credits=amount)
        with file_lock(self.directory / "codex.lock", wait=False):
            previous = self.get_snapshot(account_id)
            limits = list(previous.limits) if previous is not None and previous.source == "manual" else []
            for index, saved in enumerate(limits):
                if saved.name == name:
                    limits[index] = limit
                    break
            else:
                limits.append(limit)
            return self._save_snapshot(account, limits, "manual")

    def set_preferred(self, account_id):
        account = self._account(account_id)
        with file_lock(self.directory / "codex.lock", wait=False), self._state(write=True) as state:
            self._check_record(state, account)
            state["defaults"][account.service_id] = account_id

    def setup_info(self, service_id, account_id=None):
        if service_id == "magnific":
            return (
                "填入 Magnific 登入信箱後，按帳號列的「連接」完成瀏覽器授權。"
                "看板會核對登入帳號，並查詢剩餘點數。第一次使用若缺少連接元件，請在專案根目錄執行下方指令。",
                r".\.venv\Scripts\python.exe -m pip install -r .\subscription-quota\requirements-magnific.txt",
            )
        if service_id == "higgsfield":
            executable = self.directory / "tools" / "higgsfield.exe"
            command = f'& "{executable}" auth login' if executable.is_file() else "higgsfield auth login"
            return (
                "按「切換登入」可從看板開啟授權頁面。看板核對電子郵件後會更新點數，"
                "並記住這個帳號使用的工作區。若要自行登入，也可在 PowerShell 執行下方指令。"
                "使用 CLI 登入前請確認預設瀏覽器為 Chrome 或 Firefox。",
                command,
            )
        launcher = Path(__file__).resolve().with_name("capture-statusline.cmd")
        command = f'"{launcher}" {service_id}'
        if service_id == "claude":
            if account_id is not None and re.fullmatch(r"[0-9a-f]{32}", account_id):
                command += f" {account_id}"
            return (
                "按「更新」會用 Claude Code 的登入憑證查詢非官方用量介面；"
                "憑證過期時會先送出一則 haiku 短訊息讓 CLI 更新登入。介面可能無預警變更。\n"
                "也可以改用下方的狀態列設定，在終端機使用 claude 時自動保存：\n"
                "1. 在看板填入這個帳號的 Claude 登入信箱。\n"
                "2. 將下方設定加入 Claude Code 的 settings.json（預設在 ~/.claude；"
                "有設定 CLAUDE_CONFIG_DIR 時，則在該資料夾內）。\n"
                "3. 在 Claude Code 互動模式中，每次回覆後會自動保存額度。\n\n"
                "多組登入：每個帳號各用一個資料夾，啟動前先設定，例如 "
                "$env:CLAUDE_CONFIG_DIR=\"D:\\claude-b\"; claude，"
                "並在該資料夾的 settings.json 填入該帳號專屬的設定（命令結尾的帳號 ID 不同）。\n"
                "注意：這個設定會取代原本的狀態列，並改為顯示剩餘額度；statusLine 只能有一個命令。\n"
                "首次登入可執行 claude auth login，請先確認預設瀏覽器為 Chrome 或 Firefox。",
                json.dumps({"statusLine": {"type": "command", "command": command}}, indent=2),
            )
        if service_id == "agy":
            return (
                "更新會核對目前 AGY 登入並讀取各模型群組的額度。"
                "如果想在日常使用時保存額度，可將 statusLine 加入 ~/.gemini/antigravity-cli/settings.json；"
                "已有狀態列時請合併。",
                json.dumps({"statusLine": {"command": command, "stack_with_default": True}}, indent=2),
            )
        if service_id == "dreamina":
            executable = self.directory / "tools" / "dreamina-canvas.exe"
            command = (f'& "{executable}" auth account --format json' if executable.is_file()
                       else "dreamina-canvas auth account --format json")
            return (
                "請使用 Dreamina 全球版 CLI。新增帳號時可以先留空帳號識別，首次在看板協助登入後會保存使用者 ID。"
                "每個帳號的查詢登入都獨立保存。設為預設時，會另外核對正常 CLI 登入；切換時可能需要重新授權。",
                command,
            )
        return ("開啟服務官網查看額度，再用「記錄額度」保存該帳號的剩餘量。", "")

    def connect_account(self, account_id, *, make_default=False, switch_current=False,
                        on_device_code, on_workspace=None, cancel_event=None):
        account = self._account(account_id)
        with file_lock(self.directory / "codex.lock", wait=False):
            with self._state() as state:
                self._check_record(state, account)
                workspace_id = state.get("higgsfield_workspaces", {}).get(account.id)
            if account.service_id == "magnific":
                self._update_magnific(account, on_auth=on_device_code, cancel_event=cancel_event)
            elif account.service_id == "higgsfield":
                limits, workspace_id = higgsfield_sign_in(
                    self.directory, account.identity, workspace_id, on_device_code, on_workspace, cancel_event,
                )
                self._save_snapshot(account, limits, workspace_id=workspace_id)
            elif account.service_id == "claude":
                claude_sign_in(self.directory, account.identity, cancel_event)
                self._save_snapshot(account, claude_usage(self.directory, account.identity), "oauth")
            elif account.service_id == "agy":
                if not account.identity:
                    raise QuotaError("請先在帳號設定填寫 Google 登入的電子郵件。")
                agy_provider.sign_in_current(self.directory, account.identity, cancel_event)
                if switch_current:
                    self._save_snapshot(account, agy_provider.current_usage(self.directory, account.identity))
            elif account.service_id == "dreamina":
                identity = self._dreamina_id(account)
                profile = None if switch_current else self._dreamina_profile(account)
                actual = dreamina_sign_in(self.directory, identity, profile, on_device_code, cancel_event)
                if identity is None:
                    self._bind_dreamina_id(account, actual)
                    account = replace(account, identity=actual)
                if make_default and not switch_current:
                    dreamina_sign_in(self.directory, actual, None, on_device_code, cancel_event)
                if switch_current:
                    self._save_snapshot(account, dreamina_usage(self.directory, actual))
            else:
                profile = self._codex_profile(account)
                if not switch_current:
                    self._connect(account, profile, on_device_code, cancel_event)
                if make_default or switch_current:
                    self._connect(account, None, on_device_code, cancel_event)
                if switch_current:
                    self._save_snapshot(account, self._read_codex(account, profile))
            if make_default:
                with self._state(write=True) as state:
                    state["defaults"][account.service_id] = account.id

    @staticmethod
    def _dreamina_profile(account):
        return f"subscription-quota-{account.id}"

    def has_dreamina_login(self, account, normal_identity):
        identity = self._dreamina_id(account)
        return identity is not None and (
            identity == normal_identity or dreamina_active(self.directory, self._dreamina_profile(account)) == identity
        )

    @staticmethod
    def _dreamina_id(account):
        if not account.identity:
            return None
        if not re.fullmatch(r"[0-9]+", account.identity):
            raise QuotaError("請填寫 Dreamina 的數字使用者 ID，或留空後由看板協助登入。")
        return account.identity

    def _bind_dreamina_id(self, account, identity):
        with self._state(write=True) as state:
            self._check_record(state, account)
            for record in state["accounts"]:
                if (record["service_id"] == "dreamina" and record["id"] != account.id
                        and record["identity"] == identity):
                    raise QuotaError("這個 Dreamina 使用者 ID 已加入看板。")
            for record in state["accounts"]:
                if record["id"] == account.id:
                    record["identity"] = identity
                    break

    def _connect(self, account, profile, on_device_code, cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise QuotaError("已取消登入。")
        with CodexClient(self.directory, profile) as client:
            current = client.active_email()
            if current is None or current.casefold() != account.identity.casefold():
                client.sign_in(on_device_code, cancel_event)
            self._confirm_identity(client, account)

    def check_active(self, service_id):
        if service_id in CLI_IDENTITY_READERS:
            return CLI_IDENTITY_READERS[service_id](self.directory)
        if service_id != "codex":
            return None
        with file_lock(self.directory / "codex.lock", wait=False):
            with CodexClient(self.directory) as client:
                return client.active_email()
