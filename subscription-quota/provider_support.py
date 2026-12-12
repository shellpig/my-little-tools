import ctypes
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from codex_client import QuotaError


class AccountLoginRequired(QuotaError):
    """The requested account has no matching CLI sign-in."""


def supported_windows_browser(*, html=False):
    # Native CLI sign-in may use the Windows default file or URL association.
    query = ctypes.windll.shlwapi.AssocQueryStringW
    associations = [("http", 0x1000), ("https", 0x1000)]
    if html:
        associations.append((".html", 0))
    for association, flags in associations:
        path = ctypes.create_unicode_buffer(32768)
        length = ctypes.c_ulong(len(path))
        if query(flags, 2, association, "open", path, ctypes.byref(length)) != 0:
            return False
        if Path(path.value).name.casefold() not in {"chrome.exe", "firefox.exe"}:
            return False
    return True


@dataclass(frozen=True)
class Limit:
    name: str
    remaining_percent: float | None = None
    credits: float | None = None
    resets_at: int | None = None
    remaining_count: float | None = None
    expires_at: int | None = None


def number(value):
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def reset_timestamp(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            value = int(stamp.timestamp()) if stamp.tzinfo is not None else None
        except (ValueError, OSError, OverflowError):
            return None
    return value if type(value) is int and 0 < value <= 253402300799 else None
