"""
quant/data/universe.py
──────────────────────
The tradeable universe and where each asset's data comes from.

Price history is spot OHLCV from a US-reachable exchange (Binance and Bybit
block US IPs). Funding comes from Hyperliquid perpetuals, whose history is the
deepest available from the US (mid-2023 onward). Spot stands in for the perp
price: funding anchors the two, and the basis is small next to trading costs.

`history_start` is the first hourly bar the price exchange serves (measured
2026-12-29). The fetcher starts there instead of probing empty windows.

`fallbacks` fill holes in the primary source (≥ 24h). Known holes:
  XRP — Coinbase delisted it during the SEC case, 2021-01 → 2023-07 (Bitstamp fills)
  BNB — Binance.US USD pairs went dark 2023-07 → 2025-02 (OKX fills)
TRX uses OKX as primary: Binance.US TRX had a 3-year hole and ~40% zero-volume bars.
USDT-quoted fallbacks are treated as USD; USDT has traded within ~1% of $1.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Asset:
    symbol: str                 # "BTC"
    price_exchange: str         # ccxt exchange id for spot OHLCV
    price_symbol: str           # ccxt market symbol on that exchange
    history_start: str          # ISO date of the first available hourly bar
    funding_exchange: str = "hyperliquid"
    funding_interval_hours: float = 1.0   # Hyperliquid pays funding hourly
    fallbacks: tuple = ()                 # ((exchange_id, symbol), ...) for holes

    @property
    def funding_symbol(self) -> str:
        return f"{self.symbol}/USDC:USDC"


UNIVERSE: tuple = (
    Asset("BTC",  "coinbase",  "BTC/USD",  "2017-01-01"),
    Asset("ETH",  "coinbase",  "ETH/USD",  "2017-01-01"),
    Asset("BNB",  "binanceus", "BNB/USD",  "2019-09-18", fallbacks=(("okx", "BNB/USDT"),)),
    Asset("XRP",  "coinbase",  "XRP/USD",  "2019-02-26", fallbacks=(("bitstamp", "XRP/USD"),)),
    Asset("SOL",  "coinbase",  "SOL/USD",  "2021-06-17"),
    Asset("TRX",  "okx",       "TRX/USDT", "2022-04-01"),
    Asset("DOGE", "coinbase",  "DOGE/USD", "2021-06-03"),
    Asset("LINK", "coinbase",  "LINK/USD", "2019-06-01"),
    Asset("ADA",  "coinbase",  "ADA/USD",  "2021-03-18"),
    Asset("LTC",  "coinbase",  "LTC/USD",  "2017-01-01"),
)

SYMBOLS: tuple = tuple(a.symbol for a in UNIVERSE)


def get_asset(symbol: str) -> Asset:
    for a in UNIVERSE:
        if a.symbol == symbol.upper():
            return a
    raise KeyError(f"{symbol!r} is not in the universe: {', '.join(SYMBOLS)}")
