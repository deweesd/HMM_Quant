"""
quant/data/update.py
────────────────────
Backfill or incrementally update the store.

    python -m quant.data.update                       # all assets, incremental
    python -m quant.data.update --assets BTC,ETH
    python -m quant.data.update --since 2023-01-01    # cap how far back a fresh backfill goes
    python -m quant.data.update --report              # quality report only, no fetching
"""

import argparse
import logging
import sys
import time
from typing import Dict, Optional

import pandas as pd

from quant.data import quality, store
from quant.data.sources import fetch_funding_range, fetch_ohlcv_range, make_exchange
from quant.data.universe import UNIVERSE, Asset, get_asset

logger = logging.getLogger(__name__)

# Hyperliquid's funding history starts in May 2023; asking earlier is harmless.
FUNDING_HISTORY_START = "2023-05-01"


def _start(dataset: str, symbol: str, default: str) -> pd.Timestamp:
    last = store.last_timestamp(dataset, symbol)
    if last is None:
        return pd.Timestamp(default, tz="UTC")
    return last + pd.Timedelta(hours=1) if dataset == store.OHLCV else last + pd.Timedelta(milliseconds=1)


HOLE_MIN_HOURS = 24


def find_holes(index: pd.DatetimeIndex, min_hours: float = HOLE_MIN_HOURS) -> list:
    """(first_missing_bar, next_present_bar) for every gap of at least `min_hours`."""
    if len(index) < 2:
        return []
    gaps = index[1:] - index[:-1]
    mask = gaps >= pd.Timedelta(hours=min_hours + 1)
    return [(a + pd.Timedelta(hours=1), b) for a, b in zip(index[:-1][mask], index[1:][mask])]


def fill_holes(asset: Asset, ex) -> int:
    """Fill holes in the stored series from the asset's fallback sources, in order."""
    added = 0
    for ex_id, sym in asset.fallbacks:
        holes = find_holes(store.read(store.OHLCV, asset.symbol).index)
        for a, b in holes:
            px = fetch_ohlcv_range(ex(ex_id), sym, "1h", since=a, until=b)
            if px.empty:
                continue
            px["available_at"] = px.index + pd.Timedelta(hours=1)
            px["source"] = ex_id
            added += store.upsert(store.OHLCV, asset.symbol, px)
            logger.info("Filled %s hole %s → %s from %s: %d bars", asset.symbol,
                        a.strftime("%Y-%m-%d"), b.strftime("%Y-%m-%d"), ex_id, len(px))
    return added


def update_asset(asset: Asset, since: Optional[str] = None,
                 exchanges: Optional[Dict[str, object]] = None) -> dict:
    exchanges = exchanges if exchanges is not None else {}

    def ex(eid):
        if eid not in exchanges:
            exchanges[eid] = make_exchange(eid)
        return exchanges[eid]

    t0 = time.perf_counter()
    added_px = 0
    stored = store.read(store.OHLCV, asset.symbol).index
    for ex_id, sym, seg_start, seg_end in asset.price_segments():
        lo = pd.Timestamp(seg_start, tz="UTC")
        if since:
            lo = max(lo, pd.Timestamp(since, tz="UTC"))
        hi = pd.Timestamp(seg_end, tz="UTC") if seg_end else None
        # Resume after the last bar already stored inside this segment.
        inside = stored[(stored >= lo) & ((stored < hi) if hi is not None else True)]
        start = inside[-1] + pd.Timedelta(hours=1) if len(inside) else lo
        if hi is not None and start >= hi - pd.Timedelta(hours=1):
            continue                                    # segment already complete
        px = fetch_ohlcv_range(ex(ex_id), sym, "1h", since=start, until=hi)
        px["available_at"] = px.index + pd.Timedelta(hours=1)
        px["source"] = ex_id
        added_px += store.upsert(store.OHLCV, asset.symbol, px)
    added_px += fill_holes(asset, ex)

    first_f = max(pd.Timestamp(FUNDING_HISTORY_START, tz="UTC"),
                  pd.Timestamp(since, tz="UTC")) if since else pd.Timestamp(FUNDING_HISTORY_START, tz="UTC")
    fr = fetch_funding_range(ex(asset.funding_exchange), asset.funding_symbol,
                             since=_start(store.FUNDING, asset.symbol, str(first_f)))
    fr["available_at"] = fr.index
    added_f = store.upsert(store.FUNDING, asset.symbol, fr)

    out = {"asset": asset.symbol, "ohlcv_added": added_px, "funding_added": added_f,
           "seconds": round(time.perf_counter() - t0, 1)}
    logger.info("Updated %s", out)
    return out


def report(symbols) -> pd.DataFrame:
    rows = []
    for s in symbols:
        r = {"asset": s, **quality.ohlcv_report(store.read(store.OHLCV, s))}
        f = quality.funding_report(store.read(store.FUNDING, s))
        r.update({"funding_start": f.get("start"), "funding_rows": f.get("rows", 0),
                  "funding_ann_pct": f.get("annualised_pct")})
        rows.append(r)
    return pd.DataFrame(rows).set_index("asset")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--assets", help="comma-separated symbols (default: whole universe)")
    p.add_argument("--since", help="earliest date for a fresh backfill (YYYY-MM-DD)")
    p.add_argument("--report", action="store_true", help="print the quality report without fetching")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    assets = [get_asset(s) for s in args.assets.split(",")] if args.assets else list(UNIVERSE)

    failed = []
    if not args.report:
        exchanges: Dict[str, object] = {}
        for a in assets:
            try:
                update_asset(a, since=args.since, exchanges=exchanges)
            except Exception as exc:
                logger.error("Update failed for %s: %s", a.symbol, exc)
                failed.append(a.symbol)

    print(f"\nStore: {store.data_dir()}")
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(report([a.symbol for a in assets]))
    if failed:
        print(f"\nFAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
