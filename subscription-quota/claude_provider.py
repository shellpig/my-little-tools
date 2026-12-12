"""Claude Code's documented auth status and status-line usage fields."""
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from provider_support import AccountLoginRequired, Limit, QuotaError, number, reset_timestamp, supported_windows_browser


def active_identity(directory: Path, profile: Path | None = None) -> str | None:
    """Return the CLI-reported email, or None when no email is available.

    This invokes only the documented read-only authentication status command.
    A profile selects a CLI config directory; it does not create or log in to one.
    """
    executable = shutil.which('claude.exe' if os.name == 'nt' else 'claude')
    if not executable:
        raise QuotaError('找不到 Claude Code CLI，請先安裝。')
    env = os.environ.copy()
    if profile is not None:
        env['CLAUDE_CONFIG_DIR'] = str(profile.resolve())
    try:
        result = subprocess.run(
            [executable, 'auth', 'status', '--json'], cwd=directory, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding='utf-8', errors='replace', timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError('無法讀取 Claude Code 登入狀態。') from exc
    if result.returncode not in (0, 1):
        raise QuotaError('Claude Code 無法回報登入狀態。')
    try:
        status = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise QuotaError('Claude Code 回傳的登入狀態無法辨識。') from exc
    if not isinstance(status, dict):
        raise QuotaError('Claude Code 回傳的登入狀態無法辨識。')
    if result.returncode == 1 or status.get('loggedIn') is not True or status.get('authMethod') != 'claude.ai':
        return None
    email = status.get('email')
    return email.strip() if isinstance(email, str) and email.strip() else None


def sign_in_current(directory: Path, expected_identity: str, cancel_event=None):
    if not expected_identity.strip():
        raise AccountLoginRequired('請先在帳號設定填寫 Claude 登入的電子郵件。')
    if cancel_event is not None and cancel_event.is_set():
        raise QuotaError('已取消登入。')
    current = active_identity(directory)
    if current and current.casefold() == expected_identity.casefold():
        return
    if not supported_windows_browser():
        raise QuotaError('請先將 Windows 的預設瀏覽器設為 Chrome 或 Firefox。')
    executable = shutil.which('claude.exe' if os.name == 'nt' else 'claude')
    try:
        process = subprocess.Popen(
            [executable, 'auth', 'login', '--claudeai', '--email', expected_identity], cwd=directory,
            creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0),
        )
    except OSError as exc:
        raise QuotaError('無法啟動 Claude Code 登入。') from exc
    deadline = time.monotonic() + 5 * 60
    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                raise QuotaError('已取消登入。')
            if time.monotonic() >= deadline:
                raise QuotaError('等待 Claude Code 登入授權逾時。')
            time.sleep(0.2)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode:
        raise QuotaError('Claude Code 登入未完成。')


def parse_statusline(payload: dict) -> tuple[Limit, ...]:
    """Parse available subscription windows from documented status-line JSON.

    Missing windows remain absent. Values describe consumed percentage, so the
    dashboard's remaining percentage is 100 minus that amount.
    """
    if not isinstance(payload, dict):
        raise QuotaError('Claude Code 狀態資料格式不正確。')
    rate_limits = payload.get('rate_limits')
    if not isinstance(rate_limits, dict):
        return ()
    limits = []
    for key, name in (('five_hour', '五小時'), ('seven_day', '每週')):
        window = rate_limits.get(key)
        if not isinstance(window, dict):
            continue
        used = number(window.get('used_percentage'))
        if used is None or not 0 <= used <= 100:
            continue
        limits.append(Limit(name=name, remaining_percent=100 - used,
                            resets_at=reset_timestamp(window.get('resets_at'))))
    return tuple(limits)


# Undocumented endpoint used by claude.ai's usage page; it may change without notice.
USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'


def _credentials_file() -> Path:
    config = os.environ.get('CLAUDE_CONFIG_DIR')
    return (Path(config) if config else Path.home() / '.claude') / '.credentials.json'


def _access_token() -> tuple[str, int | None]:
    try:
        data = json.loads(_credentials_file().read_text(encoding='utf-8'))
        oauth = data['claudeAiOauth']
        token = oauth['accessToken']
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QuotaError('找不到 Claude Code 的登入憑證。請先在終端機執行 claude auth login。') from exc
    if not isinstance(token, str) or not token:
        raise QuotaError('Claude Code 的登入憑證無法辨識。')
    expires = oauth.get('expiresAt')
    return token, expires if type(expires) is int else None


def _renew_token(directory: Path) -> None:
    """Let the official CLI renew its own token by sending one short request."""
    executable = shutil.which('claude.exe' if os.name == 'nt' else 'claude')
    if not executable:
        raise QuotaError('找不到 Claude Code CLI，請先安裝。')
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(('CLAUDECODE', 'CLAUDE_CODE_', 'ANTHROPIC_'))}
    try:
        result = subprocess.run(
            [executable, '-p', 'ok', '--model', 'haiku'], cwd=directory, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError('無法讓 Claude Code 更新登入憑證。') from exc
    if result.returncode != 0:
        raise QuotaError('Claude Code 無法更新登入憑證。請在終端機執行 claude auth login。')


def _request_usage(token: str) -> dict | None:
    """Return the usage JSON, or None when the token is rejected."""
    request = urllib.request.Request(USAGE_URL, headers={
        'Authorization': f'Bearer {token}',
        'anthropic-beta': 'oauth-2025-04-20',
        'User-Agent': 'subscription-quota',
    })
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return None
        raise QuotaError(f'Claude 用量介面回應錯誤（HTTP {exc.code}）。') from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise QuotaError('無法連線到 Claude 用量介面。') from exc


def parse_usage(payload) -> tuple[Limit, ...]:
    if not isinstance(payload, dict):
        raise QuotaError('Claude 用量介面回傳的格式無法辨識。')
    limits = []
    for key, name in (('five_hour', '五小時'), ('seven_day', '每週')):
        window = payload.get(key)
        if not isinstance(window, dict):
            continue
        used = number(window.get('utilization_precise'))
        if used is None:
            used = number(window.get('utilization'))
        if used is None or not 0 <= used <= 100:
            continue
        limits.append(Limit(name=name, remaining_percent=round(100 - used, 1),
                            resets_at=reset_timestamp(window.get('resets_at'))))
    if not limits:
        raise QuotaError('Claude 用量介面沒有提供五小時或每週額度。')
    return tuple(limits)


def current_usage(directory: Path, expected_identity: str) -> tuple[Limit, ...]:
    """Read subscription usage through the undocumented OAuth usage endpoint.

    The token is read from Claude Code's credentials file and sent only to
    api.anthropic.com. When it has expired, the official CLI renews it; this
    module never writes the credentials file.
    """
    if not isinstance(expected_identity, str) or not expected_identity.strip():
        raise AccountLoginRequired('請先在帳號設定填寫 Claude 登入的電子郵件。')
    expected = expected_identity.strip().casefold()
    current = active_identity(directory)
    if current is None:
        raise AccountLoginRequired('Claude Code 尚未以 claude.ai 帳號登入。請使用「切換登入」。')
    if current.casefold() != expected:
        raise AccountLoginRequired('Claude Code 目前登入的帳號與設定不同。請使用「切換登入」。')
    token, expires = _access_token()
    payload = None
    if expires is None or expires > (time.time() + 60) * 1000:
        payload = _request_usage(token)
    if payload is None:
        _renew_token(directory)
        payload = _request_usage(_access_token()[0])
        if payload is None:
            raise QuotaError('Claude 登入憑證已失效。請在終端機執行 claude auth login。')
    limits = parse_usage(payload)
    current = active_identity(directory)
    if current is None or current.casefold() != expected:
        raise QuotaError('讀取期間 Claude Code 的登入帳號已變更。')
    return limits
