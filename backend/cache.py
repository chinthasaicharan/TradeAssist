"""Simple in-memory TTL cache."""
import time
from typing import Any

_store: dict[str, tuple[Any, float]] = {}


def get(key: str) -> Any | None:
    entry = _store.get(key)
    if entry is None:
        return None
    value, expires_at = entry
    if time.time() > expires_at:
        del _store[key]
        return None
    return value


def set(key: str, value: Any, ttl: int = 300) -> None:
    _store[key] = (value, time.time() + ttl)


def clear() -> None:
    _store.clear()


def clear_prefix(prefix: str) -> int:
    """Drop only cached entries whose key starts with prefix; returns count."""
    keys = [k for k in _store if k.startswith(prefix)]
    for k in keys:
        _store.pop(k, None)
    return len(keys)
