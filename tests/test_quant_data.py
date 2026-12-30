"""Tests for quant/data — fetch pagination, store, point-in-time reads, quality."""
import pandas as pd
import pytest

from quant.data import quality, store
from quant.data.sources import fetch_funding_range, fetch_ohlcv_range, timeframe_ms
from quant.data.universe import SYMBOLS, UNIVERSE, get_asset
from quant.data.update import update_asset

H = 3_600_000
T0 = int(pd.Timestamp("2024-01-01", tz="UTC").value // 1_000_000)


class FakeExchange:
    """Serves hourly bars on [first, last] and hourly funding; records calls."""

    def __init__(self, first=T0, n=1000, holes=(), funding_n=200):
        self.bars = [[first + i * H, 100 + i, 101 + i, 99 + i, 100.5 + i, 10.0]
                     for i in range(n) if i not in set(holes)]
        self.funding = [{"timestamp": first + i * H + 123, "fundingRate": 1e-5 * (i % 3 - 1)}
                        for i in range(funding_n)]
        self.calls = 0

    def fetch_ohlcv(self, symbol, timeframe, since=None, limit=300):
        self.calls += 1
        return [b for b in self.bars if b[0] >= since][:limit]

    def fetch_funding_rate_history(self, symbol, since=None, limit=500):
        self.calls += 1
        return [f for f in self.funding if f["timestamp"] >= since][:limit]


@pytest.fixture(autouse=True)
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_DATA_DIR", str(tmp_path))


# ── universe ──────────────────────────────────────────────────────────────────

def test_universe_is_the_agreed_ten():
    assert SYMBOLS == ("BTC", "ETH", "BNB", "XRP", "SOL", "TRX", "DOGE", "LINK", "ADA", "LTC")
    assert all(a.funding_symbol.endswith("/USDC:USDC") for a in UNIVERSE)
    assert get_asset("bnb").price_exchange == "okx"          # Binance.US only for pre-2023 history
    with pytest.raises(KeyError):
        get_asset("HYPE")


# ── fetchers ──────────────────────────────────────────────────────────────────

def test_ohlcv_paginates_across_pages_and_returns_only_closed_bars():
    ex = FakeExchange(n=1000)
    now = T0 + 999 * H + H // 2          # last bar (999) still open
    df = fetch_ohlcv_range(ex, "X", "1h", since=T0, limit=300, now_ms=now)
    assert len(df) == 999
    assert df.index.is_monotonic_increasing and not df.index.duplicated().any()
    assert ex.calls >= 4
    assert str(df.index.tz) == "UTC"


def test_ohlcv_skips_empty_windows_before_listing():
    ex = FakeExchange(first=T0 + 2000 * H, n=50)
    df = fetch_ohlcv_range(ex, "X", "1h", since=T0, limit=300, now_ms=T0 + 3000 * H)
    assert len(df) == 50
    assert df.index[0] == pd.Timestamp(T0 + 2000 * H, unit="ms", tz="UTC")


def test_ohlcv_keeps_exchange_holes_as_missing_not_filled():
    ex = FakeExchange(n=100, holes=range(40, 45))
    df = fetch_ohlcv_range(ex, "X", "1h", since=T0, now_ms=T0 + 200 * H)
    assert len(df) == 95
    assert quality.ohlcv_report(df)["longest_gap_h"] == 6.0


def test_ohlcv_respects_until():
    ex = FakeExchange(n=500)
    df = fetch_ohlcv_range(ex, "X", "1h", since=T0, until=T0 + 100 * H, now_ms=T0 + 1000 * H)
    assert len(df) == 100


def test_funding_paginates_and_floors_to_the_hour():
    ex = FakeExchange(funding_n=1200)
    df = fetch_funding_range(ex, "X", since=T0, limit=500, now_ms=T0 + 5000 * H)
    assert len(df) == 1200
    assert (df.index.minute == 0).all() and (df.index.second == 0).all()


def test_retries_transient_errors_then_succeeds():
    import ccxt
    import quant.data.sources as src
    ex = FakeExchange(n=10)
    real, fails = ex.fetch_ohlcv, {"n": 2}

    def flaky(*a, **k):
        if fails["n"]:
            fails["n"] -= 1
            raise ccxt.NetworkError("blip")
        return real(*a, **k)

    ex.fetch_ohlcv = flaky
    df = src.fetch_ohlcv_range(ex, "X", "1h", since=T0, now_ms=T0 + 50 * H, sleep=lambda s: None)
    assert len(df) == 10 and fails["n"] == 0


def test_does_not_retry_a_bad_symbol():
    import ccxt
    ex = FakeExchange(n=10)

    def bad(*a, **k):
        bad.calls += 1
        raise ccxt.BadSymbol("nope")
    bad.calls = 0

    ex.fetch_ohlcv = bad
    with pytest.raises(ccxt.BadSymbol):
        fetch_ohlcv_range(ex, "X", "1h", since=T0, now_ms=T0 + 50 * H, sleep=lambda s: None)
    assert bad.calls == 1


def test_timeframe_ms():
    assert timeframe_ms("1h") == H and timeframe_ms("4h") == 4 * H and timeframe_ms("1d") == 24 * H


# ── store ─────────────────────────────────────────────────────────────────────

def _frame(start, n):
    idx = pd.date_range(start, periods=n, freq="h", tz="UTC", name="timestamp")
    df = pd.DataFrame({"close": range(n)}, index=idx, dtype="float64")
    df["available_at"] = idx + pd.Timedelta(hours=1)
    return df


def test_store_roundtrip_and_upsert_does_not_duplicate():
    assert store.upsert(store.OHLCV, "BTC", _frame("2024-01-01", 10)) == 10
    assert store.upsert(store.OHLCV, "BTC", _frame("2024-01-01 05:00", 10)) == 5
    df = store.read(store.OHLCV, "BTC")
    assert len(df) == 15 and not df.index.duplicated().any()
    assert store.last_timestamp(store.OHLCV, "BTC") == pd.Timestamp("2024-01-01 14:00", tz="UTC")


def test_read_missing_returns_empty():
    assert store.read(store.OHLCV, "NOPE").empty
    assert store.last_timestamp(store.OHLCV, "NOPE") is None


def test_load_panel_as_of_is_point_in_time():
    store.upsert(store.OHLCV, "BTC", _frame("2024-01-01", 10))
    store.upsert(store.OHLCV, "ETH", _frame("2024-01-01 03:00", 10))
    cut = pd.Timestamp("2024-01-01 05:00", tz="UTC")
    panel = store.load_panel(["BTC", "ETH"], as_of=cut)
    # A bar opening at 04:00 closes (becomes available) at 05:00; 05:00's bar is not yet known.
    assert panel.index.max() == pd.Timestamp("2024-01-01 04:00", tz="UTC")
    assert list(panel.columns) == ["BTC", "ETH"]


# ── update (end to end with fakes) ────────────────────────────────────────────

def test_update_asset_backfills_then_increments(monkeypatch):
    import quant.data.sources as src
    now = {"ms": T0 + 500 * H}
    monkeypatch.setattr(src, "_now_ms", lambda: now["ms"])
    fake = FakeExchange(n=2000, funding_n=2000)
    exchanges = {"coinbase": fake, "hyperliquid": fake}
    asset = get_asset("BTC")

    first = update_asset(asset, since="2024-01-01", exchanges=exchanges)
    assert first["ohlcv_added"] == 500
    now["ms"] += 24 * H
    second = update_asset(asset, since="2024-01-01", exchanges=exchanges)
    assert second["ohlcv_added"] == 24
    df = store.read(store.OHLCV, "BTC")
    assert (df["available_at"] == df.index + pd.Timedelta(hours=1)).all()
    assert not df.index.duplicated().any()
    assert not store.read(store.FUNDING, "BTC").index.duplicated().any()


# ── quality ───────────────────────────────────────────────────────────────────

def test_quality_flags_bad_bars():
    idx = pd.date_range("2024-01-01", periods=4, freq="h", tz="UTC")
    df = pd.DataFrame({"open": [10, 10, 10, 10], "high": [11, 9, 21, 11], "low": [9, 9, 9, 9],
                       "close": [10, 10, 20, 10], "volume": [1, 0, 1, 1]}, index=idx, dtype="float64")
    r = quality.ohlcv_report(df)
    assert r["bad_ohlc"] == 1 and r["zero_volume_pct"] == 25.0 and r["extreme_moves"] == 2
    assert r["coverage_pct"] == 100.0


# ── fallback hole filling ─────────────────────────────────────────────────────

def test_find_holes_reports_only_long_gaps():
    from quant.data.update import find_holes
    idx = pd.date_range("2024-01-01", periods=100, freq="h", tz="UTC")
    idx = idx.delete(list(range(10, 15)) + list(range(50, 80)))      # 5h and 30h holes
    holes = find_holes(idx, min_hours=24)
    t = pd.Timestamp("2024-01-01", tz="UTC")
    assert holes == [(t + pd.Timedelta(hours=50),
                      t + pd.Timedelta(hours=80))]


def test_update_fills_primary_holes_from_fallback_and_tags_source(monkeypatch):
    import quant.data.sources as src
    from quant.data.universe import Asset
    monkeypatch.setattr(src, "_now_ms", lambda: T0 + 300 * H)
    primary = FakeExchange(n=300, holes=range(100, 200))
    backup = FakeExchange(n=300)
    asset = Asset("ZZZ", "prim", "Z/USD", "2024-01-01", fallbacks=(("back", "Z/USDT"),))
    out = update_asset(asset, exchanges={"prim": primary, "back": backup, "hyperliquid": backup})
    df = store.read(store.OHLCV, "ZZZ")
    assert len(df) == 300 and out["ohlcv_added"] == 300     # bar 299 closes exactly at "now"
    assert (df["source"].iloc[100:200] == "back").all()
    assert (df["source"].iloc[:100] == "prim").all()


# ── cleaning ──────────────────────────────────────────────────────────────────

def _bars(closes, opens=None, lows=None, highs=None, vols=None):
    n = len(closes)
    idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    o = opens or [closes[0]] + closes[:-1]
    df = pd.DataFrame({"open": o, "close": closes}, index=idx, dtype="float64")
    df["low"] = lows or df[["open", "close"]].min(axis=1)
    df["high"] = highs or df[["open", "close"]].max(axis=1)
    df["volume"] = vols or [100.0] * n
    return df


def test_clean_drops_spike_candle_that_reverts():
    closes = [100.0] * 10 + [320.0] + [100.0] * 10
    opens = [100.0] * 21                         # next bar reopens at the old level
    d, rep = quality.clean_ohlcv(_bars(closes, opens=opens))
    assert rep["spike_bars"] == 1 and len(d) == 20 and d["close"].max() == 100.0


def test_clean_keeps_a_genuine_large_move_that_holds():
    closes = [100.0] * 10 + [140.0] * 10         # +40% and it stays there
    d, rep = quality.clean_ohlcv(_bars(closes))
    assert rep["spike_bars"] == 0 and len(d) == 20


def test_clean_clips_flash_crash_wick():
    closes = [300.0] * 5
    lows = [300.0, 300.0, 0.10, 300.0, 300.0]
    d, rep = quality.clean_ohlcv(_bars(closes, lows=lows))
    assert rep["clipped_wicks"] == 1 and d["low"].min() == pytest.approx(150.0)


def test_clean_drops_volume_anomaly_candle():
    n = 24 * 10
    closes = [100.0] * n + [91.0] + [100.0] * 5
    opens = [100.0] * (n + 6)
    vols = [100.0] * n + [100_000.0] + [100.0] * 5
    d, rep = quality.clean_ohlcv(_bars(closes, opens=opens, vols=vols))
    assert rep["spike_bars"] == 1


def test_clean_drops_bar_with_nonsense_open_after_outage():
    closes = [1180.0] * 5 + [1178.0] + [1180.0] * 5
    opens = [1180.0] * 5 + [0.06] + [1180.0] * 5
    d, rep = quality.clean_ohlcv(_bars(closes, opens=opens, lows=[1180.0] * 5 + [0.06] + [1180.0] * 5))
    assert rep["spike_bars"] == 1 and d["open"].min() > 1000


# ── dated source segments ─────────────────────────────────────────────────────

def test_segments_switch_source_by_date_and_resume_incrementally(monkeypatch):
    import quant.data.sources as src
    from quant.data.universe import Asset
    now = {"ms": T0 + 300 * H}
    monkeypatch.setattr(src, "_now_ms", lambda: now["ms"])
    old, new = FakeExchange(n=2000), FakeExchange(n=2000)
    cut = pd.Timestamp(T0 + 100 * H, unit="ms", tz="UTC")
    asset = Asset("SEG", "new", "S/USDT", "2024-01-01",
                  segments=(("old", "S/USD", "2024-01-01", str(cut)), ("new", "S/USDT", str(cut), None)))
    ex = {"old": old, "new": new, "hyperliquid": new}
    update_asset(asset, exchanges=ex)
    df = store.read(store.OHLCV, "SEG")
    assert len(df) == 300 and not df.index.duplicated().any()
    assert (df.loc[df.index < cut, "source"] == "old").all()
    assert (df.loc[df.index >= cut, "source"] == "new").all()
    calls_old = old.calls
    now["ms"] += 10 * H
    out = update_asset(asset, exchanges=ex)
    assert out["ohlcv_added"] == 10 and old.calls == calls_old      # closed segment not re-fetched


def test_bnb_uses_okx_after_2023():
    from quant.data.universe import get_asset
    segs = get_asset("BNB").price_segments()
    assert segs[0][:2] == ("binanceus", "BNB/USD") and segs[-1][:2] == ("okx", "BNB/USDT")
    assert segs[-1][3] is None
