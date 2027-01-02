"""Local alerts watcher: formatting and poll state (no database, no real notifications)."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("watch", Path(__file__).parents[1] / "tools" / "alerts_watch" / "watch.py")
watch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(watch)


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, "HOME", tmp_path)
    monkeypatch.setattr(watch, "STATE", tmp_path / "last_id.txt")
    monkeypatch.setattr(watch, "LOG", tmp_path / "alerts.log")
    shown = []
    monkeypatch.setattr(watch, "notify", lambda t, b: shown.append((t, b)))
    return shown


def _row(i, level="warn", code="dd_warn"):
    return (i, datetime(2027, 1, 5, 22, 15, tzinfo=timezone.utc), level, code, f"message {i}", "2027-01-05")


def test_format_alert():
    t, b = watch.format_alert(_row(3, "halt", "recon"))
    assert t == "M3 paper [HALT] recon"
    assert "message 3" in b and "2027-01-05 22:15 UTC" in b and "session 2027-01-05" in b


def test_first_poll_shows_only_latest_then_new_ones(local, monkeypatch):
    monkeypatch.setattr(watch, "_fetch", lambda since, limit=200: [_row(1), _row(2), _row(3)] if since < 0 else
                        [r for r in [_row(4, "kill", "dd_kill")] if r[0] > since])
    assert watch.cmd_poll(None) == 0
    assert [t for t, _ in local] == ["M3 paper [!] dd_warn"] and watch.read_last_id() == 3
    watch.cmd_poll(None)
    assert local[-1][0] == "M3 paper [KILL] dd_kill" and watch.read_last_id() == 4
    watch.cmd_poll(None)
    assert len(local) == 2                                    # nothing new, nothing shown


def test_poll_failure_is_logged_not_raised(local, monkeypatch):
    def boom(*a, **k):
        raise OSError("network down")
    monkeypatch.setattr(watch, "_fetch", boom)
    assert watch.cmd_poll(None) == 1
    assert "network down" in watch.LOG.read_text(encoding="utf-8")
