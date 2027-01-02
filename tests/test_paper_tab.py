"""Password gate and pure helpers of the paper dashboard tab."""
import numpy as np
import pandas as pd
import pytest

from app import auth
from app import paper_tab as pt


def test_hash_roundtrip_and_rejects():
    h = auth.hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert auth.verify_password("correct horse", h)
    assert not auth.verify_password("wrong", h)
    assert not auth.verify_password("x", "garbage")
    assert not auth.verify_password("x", "")
    assert auth.hash_password("a") != auth.hash_password("a")          # salted


def test_throttle_session_and_global_lockout():
    t = [1000.0]
    th = auth.Throttle(clock=lambda: t[0])
    for _ in range(auth.MAX_FAILS):
        assert th.locked_for("s1") == 0
        th.fail("s1")
    assert th.locked_for("s1") > 0 and th.locked_for("s2") == 0
    t[0] += auth.LOCK_S + 1
    assert th.locked_for("s1") == 0
    for i in range(auth.GLOBAL_FAILS):
        th.fail(f"k{i}")
    assert th.locked_for("anyone") > 0


def test_new_password_refuses_repo_path(tmp_path):
    with pytest.raises(SystemExit):
        auth.main(["new-password", "--out", "app/pw.txt"])
    out = tmp_path / "secrets" / "pw.txt"
    assert auth.main(["new-password", "--out", str(out)]) == 0
    pw = out.read_text().strip()
    assert len(pw) >= 24
    with pytest.raises(SystemExit):                                     # never overwrites
        auth.main(["new-password", "--out", str(out)])


def _eq(n=80):
    d = pd.bdate_range("2027-01-04", periods=n).date
    r = np.random.default_rng(0).normal(2e-4, 0.004, n)
    p = 100_000 * np.cumprod(1 + r)
    return pd.DataFrame({"session_date": d, "mark_equity": p, "shadow_equity": p * (1 + 1e-4 * np.arange(n) / n),
                         "shadow_frozen": p * 1.001, "gross": 0.8})


def test_summary_and_gate_progress():
    eq = _eq()
    s = pt.summary(eq)
    assert s["sessions"] == 79
    assert s["gap"] == pytest.approx(eq.mark_equity.iloc[-1] / eq.shadow_equity.iloc[-1] - 1)
    assert s["te63"] == s["te63"] and s["drawdown"] <= 0
    g = pt.gate_progress(eq)
    assert g["sessions"] == 79 and g["weeks"] == 15


def test_tables_and_figures_build():
    eq = _eq()
    tg = pd.DataFrame({"session_date": ["2027-04-23"] * 2, "asset": ["SPY", "BTC"], "raw_w": [0.3, 0.05],
                       "target_w": [0.29, 0.05], "current_w": [0.28, 0.049]})
    assert list(pt.weights_table(tg)["Asset"]) == ["SPY", "BTC"]
    od = pd.DataFrame({"session_date": ["2027-04-23"], "asset": ["SPY"], "side": ["buy"], "filled_qty": [10.0],
                       "tif": ["opg"], "filled_avg_price": [500.1], "expected_px": [500.0], "slippage_bps": [2.0]})
    assert pt.fills_table(od)["Slippage (bps)"].iloc[0] == 2.0
    f = pt.equity_figure(eq)
    assert [t.name for t in f.data] == list(pt.SERIES)
    assert len(f.layout.annotations) == 3
    assert pt.gap_figure(eq).data[0].y[-1] == pytest.approx(pt.gap_series(eq).iloc[-1])
