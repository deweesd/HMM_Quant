"""
quant/research/walkforward.py
─────────────────────────────
Rolling walk-forward validation.

    |──── train ────|─ embargo ─|── test ──|
                    |──── train ────|─ embargo ─|── test ──|  ...

For each fold the strategy is fit on the train window only, then produces
weights for the test window using data up to each decision time. The test
windows' weights are stitched together and run through ONE continuous
backtest, so costs of moving between folds are paid. Metrics are computed on
the out-of-sample span only.
"""

from dataclasses import dataclass
from typing import List, Optional, Protocol

import pandas as pd

from quant.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from quant.research import metrics


class Strategy(Protocol):
    name: str
    def fit(self, panel: dict, funding: Optional[pd.DataFrame]) -> None: ...
    def weights(self, panel: dict, funding: Optional[pd.DataFrame]) -> pd.DataFrame: ...


@dataclass
class Fold:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp


@dataclass
class WalkForwardResult:
    folds: List[Fold]
    backtest: BacktestResult
    oos_equity: pd.Series
    summary: dict


def make_folds(index: pd.DatetimeIndex, train: str = "365D", test: str = "90D",
               embargo: str = "24h", expanding: bool = False) -> List[Fold]:
    tr, te, em = pd.Timedelta(train), pd.Timedelta(test), pd.Timedelta(embargo)
    folds, start = [], index[0]
    while True:
        train_start = index[0] if expanding else start
        train_end = start + tr
        test_start = train_end + em
        test_end = test_start + te
        if test_start >= index[-1]:
            break
        folds.append(Fold(train_start, train_end, test_start, min(test_end, index[-1] + pd.Timedelta(hours=1))))
        start += te
    return folds


def walk_forward(strategy: Strategy, panel: dict, funding: Optional[pd.DataFrame] = None,
                 train: str = "365D", test: str = "90D", embargo: str = "24h",
                 expanding: bool = False, config: Optional[BacktestConfig] = None,
                 n_trials: int = 1, cash_rate: Optional[pd.Series] = None) -> WalkForwardResult:
    idx = panel["close"].index
    folds = make_folds(idx, train, test, embargo, expanding)
    if not folds:
        raise ValueError("History too short for even one train+test fold")

    pieces = []
    for f in folds:
        train_panel = {k: v[(v.index >= f.train_start) & (v.index < f.train_end)] for k, v in panel.items()}
        train_fund = funding[(funding.index >= f.train_start) & (funding.index < f.train_end)] if funding is not None else None
        strategy.fit(train_panel, train_fund)

        upto = {k: v[v.index < f.test_end] for k, v in panel.items()}
        upto_fund = funding[funding.index < f.test_end] if funding is not None else None
        w = strategy.weights(upto, upto_fund)
        pieces.append(w[(w.index >= f.test_start) & (w.index < f.test_end)])

    weights = pd.concat(pieces).reindex(index=idx, columns=panel["close"].columns).fillna(0.0)
    bt = run_backtest(panel, weights, funding, config, cash_rate=cash_rate)

    oos_start = folds[0].test_start
    oos = bt.equity[bt.equity.index >= oos_start]
    summ = metrics.summary(oos, bt.weights[bt.weights.index >= oos_start], n_trials=n_trials)
    summ.update({"assumed_funding_share": bt.assumed_funding_share,
                 "liquidated_at": bt.liquidated_at, "folds": len(folds)})
    return WalkForwardResult(folds, bt, oos, summ)
