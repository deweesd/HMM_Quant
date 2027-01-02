"""
Amendment 1: the crypto funding rule, and the Alpaca cash-rule simulator the
pre-go-live replay runs against.
"""
import os

import numpy as np
import pandas as pd
import pytest

from quant.paper.config import ASSETS, FUNDING_BUFFER, fund_crypto_from_etfs, is_crypto
from quant.paper.replay import AlpacaSim

CM = np.array([is_crypto(a) for a in ASSETS])


def _random_weights(n, seed=0):
    rng = np.random.default_rng(seed)
    w = rng.uniform(0, 0.4, (n, len(ASSETS))) * (rng.uniform(size=(n, len(ASSETS))) < 0.7)
    w[:, CM] *= rng.uniform(0, 0.3, (n, 1)) * (rng.uniform(size=(n, 1)) < 0.7)   # crypto often off
    return w


# ── the rule's invariants, over many random books ────────────────────────────
def test_funding_rule_invariants():
    for w in _random_weights(5000):
        f = fund_crypto_from_etfs(w)
        c, e0, e1 = w[CM].sum(), w[~CM].sum(), f[~CM].sum()
        assert np.array_equal(f[CM], w[CM])                       # crypto is never touched
        assert (f >= 0).all()
        if c == 0 or c + e0 <= 1 - FUNDING_BUFFER:
            assert np.array_equal(f, w)                            # not binding → no-op
        else:
            assert c + e1 == pytest.approx(1 - FUNDING_BUFFER, abs=1e-12)   # exactly fills the room
            s = f[~CM][w[~CM] > 0] / w[~CM][w[~CM] > 0]
            assert np.allclose(s, s[0])                            # ETF sleeve scaled pro rata
            assert 0 <= s[0] < 1


def test_funding_rule_array_and_frame_agree():
    W = pd.DataFrame(_random_weights(2000, seed=1), columns=list(ASSETS))
    F = fund_crypto_from_etfs(W)
    for i in range(len(W)):
        assert np.allclose(F.iloc[i].to_numpy(), fund_crypto_from_etfs(W.iloc[i].to_numpy()), atol=1e-15)


def test_funding_rule_crypto_alone_over_room_zeroes_etfs():
    w = np.zeros(len(ASSETS))
    w[~CM] = 0.2
    w[CM] = 0.6                                                    # 1.2 crypto > 0.995 room
    f = fund_crypto_from_etfs(w)
    assert (f[~CM] == 0).all() and np.array_equal(f[CM], w[CM])


def test_funding_rule_is_idempotent():
    for w in _random_weights(500, seed=2):
        f = fund_crypto_from_etfs(w)
        assert np.allclose(fund_crypto_from_etfs(f), f, atol=1e-15)


# ── the Alpaca simulator itself ──────────────────────────────────────────────
def _sim(lag):
    b = AlpacaSim(cash=10_000.0, settle_lag=lag, prices={"SPY": 100.0, "BTC": 1000.0})
    b.settle(0)
    return b


def test_sim_rejects_crypto_buy_above_settled_cash():
    b = _sim(1)
    assert b.submit("a", "BTC", "buy", 10.5, "gtc").status == "rejected"
    assert b.submit("b", "BTC", "buy", 9.0, "gtc").status == "accepted"
    assert b.non_marginable_bp() == pytest.approx(1_000.0)        # pending buy is reserved
    assert b.submit("c", "BTC", "buy", 1.5, "gtc").status == "rejected"


def test_sim_etf_sale_proceeds_settle_after_lag():
    b = _sim(1)
    b.submit("buy", "SPY", "buy", 150, "opg")
    b.fill("buy", 100.0)                                           # on margin: cash −5,000
    assert b.non_marginable_bp() == 0.0
    b.submit("sell", "SPY", "sell", 100, "opg")
    b.fill("sell", 100.0)                                          # cash +5,000 = 5,000, unsettled
    assert b.cash == pytest.approx(5_000.0)
    assert b.non_marginable_bp() == 0.0
    b.settle(1)
    assert b.non_marginable_bp() == pytest.approx(5_000.0)


def test_sim_lag_zero_is_immediate():
    b = _sim(0)
    b.submit("s", "SPY", "buy", 50, "opg")
    b.fill("s", 100.0)
    b.submit("t", "SPY", "sell", 50, "opg")
    b.fill("t", 100.0)
    assert b.non_marginable_bp() == pytest.approx(10_000.0)


# ── short real-data replay (needs the local data store) ─────────────────────
needs_store = pytest.mark.skipif(not os.environ.get("QUANT_DATA_DIR"), reason="needs QUANT_DATA_DIR data store")


@needs_store
def test_replay_quarter_with_t_plus_1_settlement():
    from quant.paper.replay import replay
    r = replay("2021-01-04", "2021-04-01", settle_lag=1, verbose=False)
    assert r["crypto_rejects"] == 0               # trader never sends a crypto buy Alpaca would refuse
    assert r["halts"] == [] and r["kills"] == []
    assert r["te_vs_feasible"] < 0.010            # below te_warn
    assert abs(r["gap_total_vs_feasible"]) < 0.005
    assert r["min_cash_frac"] > -1.0              # Reg T: never borrowing more than equity
