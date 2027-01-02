"""
The paper tab through the real dashboard entry point (Streamlit AppTest):
the gate, and that ?tab=paper never reaches the HMM pipeline.
"""
from datetime import date

import pandas as pd
import pytest
import sqlalchemy as sa

from app.auth import hash_password

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP = __import__("pathlib").Path(__file__).resolve().parents[1] / "app" / "dashboard.py"
PW = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _fresh_caches():
    import streamlit as st                 # the tab caches its engine + reads; each test has its own DB
    st.cache_data.clear()
    st.cache_resource.clear()
    yield


def _seed(tmp_path, monkeypatch, n):
    from quant.paper.ledger import Ledger
    url = f"sqlite:///{(tmp_path / 'paper.db').as_posix()}"
    L = Ledger(engine=sa.create_engine(url))
    L.create_all()
    days = list(pd.bdate_range("2025-06-02", periods=n).date)
    eq = [100_000.0 * (1 + 0.001 * i) for i in range(n)]
    for d, e in zip(days, eq):
        L.save_equity({"session_date": d, "mark_equity": e, "broker_equity": e, "cash": e, "gross": 0.0,
                       "positions": {}})
    L.set_shadow(pd.Series(eq, index=days), pd.Series(eq, index=days))
    monkeypatch.setenv("PAPER_DB_URL", url)
    return url


@pytest.fixture
def db(tmp_path, monkeypatch):
    return _seed(tmp_path, monkeypatch, 5)


def test_first_session_only_shows_waiting_message(monkeypatch, tmp_path):
    _seed(tmp_path, monkeypatch, 1)
    at = _app(monkeypatch, hash_password(PW))
    at.text_input[0].input(PW)
    at = at.button[0].click().run()
    assert not at.exception
    assert "first two sessions" in _text(at)


def _app(monkeypatch, hashed):
    if hashed is None:
        monkeypatch.delenv("PAPER_TAB_PASSWORD_HASH", raising=False)
    else:
        monkeypatch.setenv("PAPER_TAB_PASSWORD_HASH", hashed)
    at = AppTest.from_file(str(APP), default_timeout=60)
    at.query_params["tab"] = "paper"
    at.run()
    assert "Fetching" not in _text(at)                     # the HMM ticker pipeline never ran
    return at


def _text(at):
    return " ".join(str(getattr(e, "value", "")) for e in list(at.info) + list(at.error) + list(at.markdown))


def test_unconfigured_tab_shows_nothing(monkeypatch):
    at = _app(monkeypatch, None)
    assert not at.exception
    assert "not configured" in _text(at)
    assert len(at.metric) == 0


def test_wrong_password_is_refused(monkeypatch, db):
    at = _app(monkeypatch, hash_password(PW))
    assert len(at.text_input) == 1 and len(at.metric) == 0
    at.text_input[0].input("wrong")
    at = at.button[0].click().run()
    assert "Fetching" not in _text(at)
    assert "Incorrect password" in _text(at)
    assert len(at.metric) == 0


def test_correct_password_renders_the_book(monkeypatch, db):
    at = _app(monkeypatch, hash_password(PW))
    at.text_input[0].input(PW)
    at = at.button[0].click().run()
    assert not at.exception, at.exception
    assert len(at.metric) >= 1
