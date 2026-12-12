import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


class QuotaError(Exception):
    """An error safe to show in the desktop app."""


def codex_executable():
    if os.name == "nt":
        npm_shim = shutil.which("codex.cmd")
        if npm_shim:
            package = Path(npm_shim).parent / "node_modules" / "@openai" / "codex"
            architecture = "arm64" if os.environ.get("PROCESSOR_ARCHITECTURE") == "ARM64" else "x64"
            for scope in (package / "node_modules" / "@openai", package.parent):
                vendor = scope / f"codex-win32-{architecture}" / "vendor"
                executable = next(vendor.glob("*/bin/codex.exe"), None)
                if executable:
                    return executable
        executable = shutil.which("codex.exe")
    else:
        executable = shutil.which("codex")
    if not executable:
        raise QuotaError("找不到 Codex CLI。請先安裝 Codex CLI，再重試。")
    return Path(executable)


class CodexClient:
    def __init__(self, working_directory, profile=None):
        self.working_directory = working_directory
        self.profile = profile
        self.messages = queue.Queue()
        self.login_results = {}
        self.request_id = 0

    def __enter__(self):
        args = [str(codex_executable()), "app-server", "--stdio"]
        env = os.environ.copy()
        if self.profile is not None:
            try:
                self.profile.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise QuotaError("無法建立本機 Codex 登入目錄。") from exc
            env["CODEX_HOME"] = str(self.profile)
            for name in ("OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL", "CODEX_CI"):
                env.pop(name, None)
            args += ["-c", 'cli_auth_credentials_store="keyring"']
        try:
            self.process = subprocess.Popen(
                args,
                cwd=self.working_directory,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise QuotaError("無法啟動 Codex CLI。請確認安裝狀態。") from exc
        self.reader = threading.Thread(target=self._read_stdout, args=(self.process.stdout,), daemon=True)
        self.reader.start()
        try:
            self.request("initialize", {"clientInfo": {
                "name": "subscription_quota", "title": "Subscription Quota", "version": "0.1.0",
            }})
            self._send({"method": "initialized"})
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=1)

    def _read_stdout(self, stream):
        try:
            with stream:
                for line in stream:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict):
                        self.messages.put(message)
        finally:
            self.messages.put(None)

    def _send(self, message):
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise QuotaError("Codex CLI 已關閉。請重試。") from exc

    def _receive(self, deadline, cancel_event=None):
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise QuotaError("已取消登入。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise QuotaError("等待 Codex 回應逾時。請重試。")
            try:
                message = self.messages.get(timeout=min(remaining, 0.25))
            except queue.Empty:
                continue
            if message is None:
                raise QuotaError("Codex CLI 提前關閉。請重試。")
            if message.get("method") == "account/login/completed":
                params = message.get("params")
                if isinstance(params, dict) and isinstance(params.get("loginId"), str):
                    self.login_results[params["loginId"]] = params.get("success") is True
            return message

    def request(self, method, params=None, *, cancel_event=None):
        self.request_id += 1
        request = {"id": self.request_id, "method": method}
        if params is not None:
            request["params"] = params
        self._send(request)
        deadline = time.monotonic() + 25
        while True:
            message = self._receive(deadline, cancel_event)
            if message.get("id") != self.request_id or "method" in message:
                continue
            result = message.get("result")
            if not isinstance(result, dict):
                if method == "account/login/start":
                    raise QuotaError("Codex 無法啟動登入授權。請確認 CLI 已更新並稍後重試。")
                if method == "account/rateLimits/read":
                    raise QuotaError("Codex 無法取得額度。請稍後更新，或重新連接這個帳號。")
                raise QuotaError("Codex 無法確認登入狀態。請檢查 CLI 或稍後重試。")
            return result

    def active_email(self):
        account = self.request("account/read", {"refreshToken": False}).get("account")
        if account is None:
            return None
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            return None
        email = account.get("email")
        if not isinstance(email, str) or not email.strip():
            raise QuotaError("Codex 未提供目前的 ChatGPT 帳號，無法確認登入身分。")
        return email.strip()

    def sign_in(self, on_device_code, cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise QuotaError("已取消登入。")
        result = self.request("account/login/start", {"type": "chatgpt"}, cancel_event=cancel_event)
        login_id = result.get("loginId")
        url = result.get("authUrl")
        try:
            link = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            link = None
        if (result.get("type") != "chatgpt" or not isinstance(login_id, str)
                or not link or link.scheme != "https"
                or link.netloc not in {"auth.openai.com", "chatgpt.com"}):
            raise QuotaError("Codex 回傳的登入資訊格式不符。請確認 CLI 版本後重試。")
        on_device_code(url, "")
        deadline = time.monotonic() + 15 * 60
        while login_id not in self.login_results:
            self._receive(deadline, cancel_event)
        if not self.login_results.pop(login_id):
            raise QuotaError("Codex 登入未完成。請重新開啟授權頁面後重試。")
