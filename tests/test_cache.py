"""Tests for pipeline/cache.py disk cache layer."""
import json
import os
import time

import pytest


@pytest.fixture(autouse=True)
def patch_cache_dir(tmp_path, monkeypatch):
    import pipeline.cache as cache_mod
    monkeypatch.setenv("CACHE_DIR", str(tmp_path))
    cache_mod._clear_memory()
    yield
    cache_mod._clear_memory()


def test_read_cache_returns_none_when_missing():
    from pipeline.cache import read_cache
    assert read_cache("BTC-USD", "730d", 6) is None


def test_write_and_read_cache_roundtrip():
    from pipeline.cache import write_cache, read_cache
    data = {"ticker": "BTC-USD", "value": 42}
    write_cache("BTC-USD", "730d", 6, data)
    result = read_cache("BTC-USD", "730d", 6)
    assert result == data


def test_read_cache_returns_none_when_stale(monkeypatch):
    from pipeline.cache import write_cache, read_cache
    import pipeline.cache as cache_mod
    monkeypatch.setattr(cache_mod, "TTL_MINUTES", 0)
    write_cache("BTC-USD", "730d", 6, {"x": 1})
    time.sleep(0.05)
    assert read_cache("BTC-USD", "730d", 6) is None


def test_different_keys_do_not_collide():
    from pipeline.cache import write_cache, read_cache
    write_cache("BTC-USD", "730d", 6, {"ticker": "BTC"})
    write_cache("ETH-USD", "730d", 6, {"ticker": "ETH"})
    assert read_cache("BTC-USD", "730d", 6)["ticker"] == "BTC"
    assert read_cache("ETH-USD", "730d", 6)["ticker"] == "ETH"


def test_manifest_updated_on_write():
    from datetime import datetime, timezone

    from pipeline.cache import write_cache, get_last_refreshed
    write_cache("BTC-USD", "730d", 6, {"x": 1})
    ts = get_last_refreshed("BTC-USD")

    assert isinstance(ts, datetime)
    assert ts.tzinfo is not None, "timestamp must be timezone-aware"
    age = (datetime.now(timezone.utc) - ts).total_seconds()
    assert 0 <= age < 60


def test_get_last_refreshed_returns_none_when_no_manifest():
    from pipeline.cache import get_last_refreshed
    assert get_last_refreshed("BTC-USD") is None


def test_get_last_refreshed_returns_none_for_unknown_ticker():
    from pipeline.cache import write_cache, get_last_refreshed
    write_cache("BTC-USD", "730d", 6, {"x": 1})
    assert get_last_refreshed("ETH-USD") is None


def test_read_cache_returns_none_on_corrupt_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_DIR", str(tmp_path))
    from pipeline.cache import write_cache, read_cache
    import glob
    write_cache("BTC-USD", "730d", 6, {"x": 1})
    pkl_files = glob.glob(str(tmp_path / "*.pkl"))
    with open(pkl_files[0], "wb") as f:
        f.write(b"not-a-pickle")
    assert read_cache("BTC-USD", "730d", 6) is None


# ── directory resolution ──────────────────────────────────────────────────────

def test_cache_dir_honours_env_var(tmp_path, monkeypatch):
    from pipeline.cache import cache_dir
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "custom"))
    assert cache_dir() == str(tmp_path / "custom")


def test_cache_dir_falls_back_when_env_unset(monkeypatch):
    """Without CACHE_DIR the app must still resolve somewhere usable."""
    import pipeline.cache as cache_mod
    monkeypatch.delenv("CACHE_DIR", raising=False)
    monkeypatch.setattr(cache_mod, "_fallback_dir_cache", None)

    resolved = cache_mod.cache_dir()
    assert resolved
    assert os.path.isabs(resolved)


def test_fallback_avoids_slash_data_on_windows(monkeypatch):
    r"""'/data' means C:\data on Windows — never treat that as a mounted volume."""
    import pipeline.cache as cache_mod
    monkeypatch.delenv("CACHE_DIR", raising=False)
    monkeypatch.setattr(cache_mod, "_fallback_dir_cache", None)
    monkeypatch.setattr(os, "name", "nt")

    assert not cache_mod.cache_dir().startswith("/data")


def test_is_persistent_false_for_temp_dir(monkeypatch):
    import tempfile as tf

    import pipeline.cache as cache_mod
    monkeypatch.setenv("CACHE_DIR", os.path.join(tf.gettempdir(), "cryptoforecasttool_cache"))
    assert cache_mod.is_persistent() is False


def test_is_persistent_true_for_a_mounted_volume_path(tmp_path, monkeypatch):
    """A cache dir outside the temp root counts as durable storage."""
    import tempfile as tf

    import pipeline.cache as cache_mod
    # Pin the temp root somewhere unrelated so the volume path is definitively
    # outside it, on any platform.
    monkeypatch.setattr(tf, "gettempdir", lambda: str(tmp_path / "tmproot"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "volume" / "cache"))

    assert cache_mod.is_persistent() is True


def test_is_persistent_false_when_cache_dir_is_inside_temp_root(tmp_path, monkeypatch):
    import tempfile as tf

    import pipeline.cache as cache_mod
    monkeypatch.setattr(tf, "gettempdir", lambda: str(tmp_path / "tmproot"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "tmproot" / "cryptoforecasttool_cache"))

    assert cache_mod.is_persistent() is False


# ── write failures degrade instead of raising ─────────────────────────────────

def test_write_cache_returns_true_on_success():
    from pipeline.cache import write_cache
    assert write_cache("BTC-USD", "730d", 6, {"x": 1}) is True


def test_write_cache_returns_false_and_does_not_raise_on_unwritable_dir(monkeypatch):
    from pipeline.cache import write_cache
    import pipeline.cache as cache_mod

    def boom(*a, **k):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(cache_mod.os, "makedirs", boom)
    assert write_cache("BTC-USD", "730d", 6, {"x": 1}) is False


def test_cache_status_reports_write_failure(monkeypatch):
    import pipeline.cache as cache_mod

    def boom(*a, **k):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(cache_mod.os, "makedirs", boom)
    cache_mod.write_cache("BTC-USD", "730d", 6, {"x": 1})
    assert "PermissionError" in cache_mod.cache_status()["last_error"]


def test_cache_status_clears_error_after_a_good_write():
    import pipeline.cache as cache_mod
    cache_mod.write_cache("BTC-USD", "730d", 6, {"x": 1})
    assert cache_mod.cache_status()["last_error"] is None


# ── schema versioning ─────────────────────────────────────────────────────────

def test_schema_version_is_in_the_filename():
    import pipeline.cache as cache_mod
    path = cache_mod._cache_path("BTC-USD", "730d", 6)
    assert f"_v{cache_mod.CACHE_SCHEMA_VERSION}.pkl" in path


def test_bumping_schema_version_invalidates_old_entries(monkeypatch):
    """A stale pickle from an older schema must not be served."""
    import pipeline.cache as cache_mod
    cache_mod.write_cache("BTC-USD", "730d", 6, {"schema": "old"})
    assert cache_mod.read_cache("BTC-USD", "730d", 6) == {"schema": "old"}

    monkeypatch.setattr(cache_mod, "CACHE_SCHEMA_VERSION", cache_mod.CACHE_SCHEMA_VERSION + 1)
    assert cache_mod.read_cache("BTC-USD", "730d", 6) is None


# ── manifest robustness ───────────────────────────────────────────────────────

def test_get_last_refreshed_returns_none_on_corrupt_manifest(tmp_path):
    import pipeline.cache as cache_mod
    cache_mod.write_cache("BTC-USD", "730d", 6, {"x": 1})
    with open(cache_mod._manifest_path(), "w") as f:
        f.write("{not json")
    assert cache_mod.get_last_refreshed("BTC-USD") is None


def test_get_last_refreshed_returns_none_for_legacy_string_entries():
    import json as _json

    import pipeline.cache as cache_mod
    cache_mod.write_cache("BTC-USD", "730d", 6, {"x": 1})
    with open(cache_mod._manifest_path(), "w") as f:
        _json.dump({"BTC-USD": "14:32 UTC"}, f)
    assert cache_mod.get_last_refreshed("BTC-USD") is None


# ── in-memory fallback when the disk write fails ──────────────────────────────

def _break_disk(monkeypatch):
    import pipeline.cache as cache_mod

    def boom(*a, **k):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(cache_mod.os, "makedirs", boom)


def test_failed_write_is_still_readable_from_memory(monkeypatch):
    from pipeline.cache import read_cache, write_cache
    _break_disk(monkeypatch)
    assert write_cache("BTC-USD", "730d", 6, {"x": 42}) is False
    assert read_cache("BTC-USD", "730d", 6) == {"x": 42}
    assert read_cache("ETH-USD", "730d", 6) is None


def test_memory_fallback_respects_ttl(monkeypatch):
    import pipeline.cache as cache_mod
    _break_disk(monkeypatch)
    cache_mod.write_cache("BTC-USD", "730d", 6, {"x": 1})
    later = time.time() + (cache_mod.TTL_MINUTES + 1) * 60
    monkeypatch.setattr(cache_mod.time, "time", lambda: later)
    assert cache_mod.read_cache("BTC-USD", "730d", 6) is None


def test_successful_write_replaces_memory_entry(monkeypatch):
    import pipeline.cache as cache_mod
    with monkeypatch.context() as m:
        _break_disk(m)
        cache_mod.write_cache("BTC-USD", "730d", 6, {"x": "memory"})
    assert cache_mod.write_cache("BTC-USD", "730d", 6, {"x": "disk"}) is True
    assert cache_mod.read_cache("BTC-USD", "730d", 6) == {"x": "disk"}
    assert cache_mod._memory == {}
