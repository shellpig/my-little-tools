import math
from dataclasses import dataclass
from datetime import datetime

from codex_client import QuotaError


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
