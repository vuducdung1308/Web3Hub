"""Fetch top gainers/losers/volume leaders from Binance's public 24hr ticker — a
real-price-action view of "what's hot", complementary to the article-based news feed."""

from __future__ import annotations

from dataclasses import dataclass

import requests

TICKER_URL = "https://api.binance.com/api/v3/ticker/24hr"

# Stablecoin/fiat-pegged bases: their "USDT" pair swings near 0% and would just be noise
STABLE_BASES = {"USDC", "USD1", "FDUSD", "TUSD", "DAI", "USDP", "EUR", "GBP", "AEUR", "BFUSD"}


@dataclass
class Mover:
    symbol: str
    base: str
    price_change_percent: float
    quote_volume_usd: float


def _base_symbol(symbol: str) -> str:
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def fetch_hot_movers(top_n: int = 5, min_volume_usd: float = 5_000_000) -> dict[str, list[Mover]]:
    resp = requests.get(TICKER_URL, timeout=15)
    resp.raise_for_status()
    raw = resp.json()

    movers: list[Mover] = []
    for d in raw:
        symbol = d["symbol"]
        if not symbol.endswith("USDT"):
            continue
        base = _base_symbol(symbol)
        if base in STABLE_BASES:
            continue
        quote_volume = float(d["quoteVolume"])
        if quote_volume < min_volume_usd:
            continue
        movers.append(
            Mover(
                symbol=symbol,
                base=base,
                price_change_percent=float(d["priceChangePercent"]),
                quote_volume_usd=quote_volume,
            )
        )

    return {
        "gainers": sorted(movers, key=lambda m: m.price_change_percent, reverse=True)[:top_n],
        "losers": sorted(movers, key=lambda m: m.price_change_percent)[:top_n],
        "by_volume": sorted(movers, key=lambda m: m.quote_volume_usd, reverse=True)[:top_n],
    }
