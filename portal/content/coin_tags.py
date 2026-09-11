"""Detect which crypto token a news item is about, to attach a $CASHTAG to the post.

Per Binance's own Square Post skill docs: "`$coin` and `#topic` text passes through
verbatim — the backend parses them." — so a correctly-formatted $CASHTAG (e.g. $BTC)
is one of the few tagging mechanisms this API is documented to actually support.
"""

from __future__ import annotations

import re

# Full coin/project names -> ticker. Matched case-insensitively as whole words/phrases.
# Deliberately excludes ambiguous short tickers (DOT, LINK, NEAR, OP, ATOM, ARB, HYPE,
# SAND, UNI, W, MANA, RUNE, ETC...) from ticker-only matching below — they're still
# reachable through their full name here, just not as a bare-ticker false-positive trap.
_NAME_TO_SYMBOL = {
    "bitcoin": "BTC",
    "ethereum": "ETH",
    "ether": "ETH",
    "binance coin": "BNB",
    "ripple": "XRP",
    "solana": "SOL",
    "cardano": "ADA",
    "dogecoin": "DOGE",
    "polkadot": "DOT",
    "polygon": "MATIC",
    "litecoin": "LTC",
    "avalanche": "AVAX",
    "chainlink": "LINK",
    "tron": "TRX",
    "shiba inu": "SHIB",
    "uniswap": "UNI",
    "cosmos": "ATOM",
    "stellar": "XLM",
    "near protocol": "NEAR",
    "aptos": "APT",
    "arbitrum": "ARB",
    "optimism": "OP",
    "sui": "SUI",
    "toncoin": "TON",
    "filecoin": "FIL",
    "internet computer": "ICP",
    "ethereum classic": "ETC",
    "bitcoin cash": "BCH",
    "algorand": "ALGO",
    "vechain": "VET",
    "hedera": "HBAR",
    "injective": "INJ",
    "pepe": "PEPE",
    "celestia": "TIA",
    "stacks": "STX",
    "immutable": "IMX",
    "fantom": "FTM",
    "the graph": "GRT",
    "aave": "AAVE",
    "maker dao": "MKR",
    "the sandbox": "SAND",
    "decentraland": "MANA",
    "axie infinity": "AXS",
    "kaspa": "KAS",
    "thorchain": "RUNE",
    "worldcoin": "WLD",
    "jupiter exchange": "JUP",
    "pyth network": "PYTH",
    "ethena": "ENA",
    "ondo finance": "ONDO",
    "wormhole": "W",
    "starknet": "STRK",
    "hyperliquid": "HYPE",
}

# Unambiguous uppercase tickers — matched case-sensitively as a whole word so we don't
# catch ordinary lowercase English words that happen to share the letters.
_SAFE_TICKERS = [
    "BTC", "ETH", "BNB", "XRP", "SOL", "ADA", "DOGE", "MATIC", "LTC", "AVAX",
    "TRX", "SHIB", "XLM", "APT", "SUI", "TON", "FIL", "ICP", "BCH", "ALGO",
    "VET", "HBAR", "INJ", "TIA", "STX", "IMX", "FTM", "GRT", "MKR", "AXS",
    "KAS", "WLD", "JUP", "PYTH", "ENA", "ONDO", "STRK", "PEPE",
]

_TICKER_PATTERNS = [(re.compile(rf"\b{re.escape(t)}\b"), t) for t in _SAFE_TICKERS]
_NAME_PATTERNS = [
    (re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE), symbol) for name, symbol in _NAME_TO_SYMBOL.items()
]


def extract_cashtags(text: str, limit: int = 2) -> list[str]:
    """Return up to `limit` $CASHTAGS (e.g. ["$BTC"]) detected in text, in order found."""
    found: list[str] = []
    for pattern, symbol in _NAME_PATTERNS:
        if pattern.search(text) and symbol not in found:
            found.append(symbol)
    for pattern, symbol in _TICKER_PATTERNS:
        if pattern.search(text) and symbol not in found:
            found.append(symbol)
    return [f"${s}" for s in found[:limit]]
