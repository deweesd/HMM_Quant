"""
pipeline/cache.py
─────────────────
Disk cache for pre-computed pipeline results.

Cache location
──────────────
Resolved in this order:
  1. the CACHE_DIR environment variable, if set (used in tests and in prod);
  2. /data/cache on POSIX hosts that actually mount a writable /data volume;
  3. a directory under the system temp dir.

Step 3 matters: the original code hardcoded /data/cache, which only exists on
hosts that provide a mounted volume. Anywhere else every write raised, the
error was swallowed upstream, and the app silently fell back to recomputing the
whole pipeline on each cold start. Writes now degrade to ephemeral temp storage
and report that they did so, rather than failing invisibly.

In-memory fallback
──────────────────
When a disk write fails, the result is kept in process memory (same TTL) so
the background warm-up's work is not thrown away: the dashboard reads it back
instead of recomputing. It is lost on restart, unlike the disk cache.

Schema version
──────────────
CACHE_SCHEMA_VERSION is part of every filename. Bump it whenever the shape or
the *meaning* of a cached DataFrame changes, so stale pickles are ignored
instead of being silently mixed with freshly computed data.

Public API
──────────
  write_cache(ticker, period, n_states, data) → bool  (never raises)
  read_cache(ticker, period, n_states)        → dict | None
  get_last_refreshed(ticker)                  → datetime | None
  cache_dir()                                 → str
  cache_status()                              → dict  (for UI surfacing)
  CACHE_SCHEMA_VERSION                        — int
  TTL_MINUTES                                 — 70
"""

import json
import logging
import os
import pickle
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Optional

# Bump when cached DataFrames change shape or meaning.
#   v2 — time-based Momentum/Volatility; wall-clock cooldown and durations.
CACHE_SCHEMA_VERSION = 2

TTL_MINUTES = 70
_MANIFEST_FILENAME = "manifest.json"
_VOLUME_PATH = "/data"

logger = logging.getLogger(__name__)

# Memoised fallback so we probe the filesystem once per process.
_fallback_dir_cache: Optional[str] = None

# Set when a write fails, so the UI can say so instead of silently recomputing.
_last_write_error: Optional[str] = None

# path -> (unix time written, data). Only populated when a disk write fails.
_memory: dict = {}
_memory_lock = threading.Lock()


def _clear_memory() -> None:
    """Drop the in-memory fallback (for tests)."""
    with _memory_lock:
        _memory.clear()


def _fallback_dir() -> str:
    """Cache directory to use when CACHE_DIR is not set."""
    global _fallback_dir_cache
    if _fallback_dir_cache is not None:
        return _fallback_dir_cache

    # Only trust /data on POSIX hosts that really provide it — on Windows the
    # path would resolve to C:\data, which is not what anyone means by a volume.
    if os.name != "nt" and os.path.isdir(_VOLUME_PATH) and os.access(_VOLUME_PATH, os.W_OK):
        _fallback_dir_cache = os.path.join(_VOLUME_PATH, "cache")
    else:
        _fallback_dir_cache = os.path.join(tempfile.gettempdir(), "cryptoforecasttool_cache")

    return _fallback_dir_cache


def cache_dir() -> str:
    """Resolve the active cache directory (env var wins)."""
    return os.environ.get("CACHE_DIR") or _fallback_dir()


def is_persistent() -> bool:
    """True when the cache survives a process restart (a real mounted volume)."""
    resolved = os.path.abspath(cache_dir())
    return not resolved.startswith(os.path.abspath(tempfile.gettempdir()))


def cache_status() -> dict:
    """Snapshot of cache health, for surfacing in the UI."""
    return {
        "dir":        cache_dir(),
        "persistent": is_persistent(),
        "writable":   _probe_writable(),
        "last_error": _last_write_error,
        "schema":     CACHE_SCHEMA_VERSION,
    }


def _probe_writable() -> bool:
    try:
        _ensure_dir()
        return os.access(cache_dir(), os.W_OK)
    except OSError:
        return False


def _ensure_dir() -> None:
    os.makedirs(cache_dir(), exist_ok=True)


def _cache_path(ticker: str, period: str, n_states: int) -> str:
    name = f"{ticker}_{period}_{n_states}_v{CACHE_SCHEMA_VERSION}.pkl"
    return os.path.join(cache_dir(), name)


def _manifest_path() -> str:
    return os.path.join(cache_dir(), _MANIFEST_FILENAME)


def write_cache(ticker: str, period: str, n_states: int, data: dict) -> bool:
    """
    Pickle data to disk and update the manifest timestamp.

    Returns True on success, False on any filesystem error. Never raises: a
    missing or read-only cache directory must degrade to "recompute each time",
    not crash the request that happened to trigger the write.
    """
    global _last_write_error
    path = _cache_path(ticker, period, n_states)
    try:
        _ensure_dir()
        # Write to a temp file in the same directory, then atomically replace,
        # so a crash mid-write can't leave a truncated pickle behind.
        with tempfile.NamedTemporaryFile(
            "wb", dir=cache_dir(), delete=False, suffix=".tmp"
        ) as tmp:
            pickle.dump(data, tmp)
            tmp_path = tmp.name
        os.replace(tmp_path, path)
        _update_manifest(ticker)
        _last_write_error = None
        with _memory_lock:
            _memory.pop(path, None)
        logger.info("Cache written: %s", path)
        return True
    except (OSError, pickle.PicklingError) as exc:
        _last_write_error = f"{type(exc).__name__}: {exc}"
        logger.warning("Cache write failed for %s (%s): %s — keeping it in memory",
                       ticker, path, exc)
        with _memory_lock:
            _memory[path] = (time.time(), data)
        return False


def read_cache(ticker: str, period: str, n_states: int) -> Optional[dict]:
    """Return cached data if present and within TTL, else None."""
    path = _cache_path(ticker, period, n_states)
    with _memory_lock:
        hit = _memory.get(path)
    if hit is not None:
        written, data = hit
        if (time.time() - written) / 60 <= TTL_MINUTES:
            return data
        with _memory_lock:
            _memory.pop(path, None)
    try:
        if not os.path.exists(path):
            return None
        age_minutes = (datetime.now(timezone.utc).timestamp() - os.path.getmtime(path)) / 60
        if age_minutes > TTL_MINUTES:
            return None
        with open(path, "rb") as f:
            return pickle.load(f)
    except Exception:
        logger.warning("Cache file corrupt or unreadable: %s", path)
        return None


def get_last_refreshed(ticker: str) -> Optional[datetime]:
    """Return the UTC datetime of the last refresh for ticker, or None."""
    mpath = _manifest_path()
    try:
        if not os.path.exists(mpath):
            return None
        with open(mpath) as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None

    raw = manifest.get(ticker)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        # Legacy entries were stored as "HH:MM UTC" with no date — unusable.
        return None


def _update_manifest(ticker: str) -> None:
    mpath = _manifest_path()
    manifest: dict = {}
    if os.path.exists(mpath):
        try:
            with open(mpath) as f:
                manifest = json.load(f)
        except (OSError, json.JSONDecodeError):
            manifest = {}

    manifest[ticker] = datetime.now(timezone.utc).isoformat()
    with tempfile.NamedTemporaryFile(
        "w", dir=os.path.dirname(mpath), delete=False, suffix=".tmp"
    ) as tmp:
        json.dump(manifest, tmp)
        tmp_path = tmp.name
    os.replace(tmp_path, mpath)
