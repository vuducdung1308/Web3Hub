"""Detect which crypto token (or, optionally, tokenized stock) a post is about, to
attach a $CASHTAG to it.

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

# Large-cap stocks Binance also lists as tokenized equities (bstock) — same $CASHTAG
# mechanism, opt-in via extract_cashtags(include_stocks=True) since most pipelines here
# are crypto-only and shouldn't suddenly start tagging stocks. Best-effort list (not a
# live Binance catalog) — adjust if Binance's actual bstock lineup differs.
_STOCK_NAME_TO_SYMBOL = {
    "apple": "AAPL",
    "tesla": "TSLA",
    "nvidia": "NVDA",
    "alphabet": "GOOGL",
    "amazon": "AMZN",
    "microsoft": "MSFT",
    "meta platforms": "META",
    "netflix": "NFLX",
    "coinbase": "COIN",
    "microstrategy": "MSTR",
    "advanced micro devices": "AMD",
}
_STOCK_TICKERS = ["AAPL", "TSLA", "NVDA", "GOOGL", "AMZN", "MSFT", "META", "NFLX", "COIN", "MSTR", "AMD"]

_STOCK_TICKER_PATTERNS = [(re.compile(rf"\b{re.escape(t)}\b"), t) for t in _STOCK_TICKERS]
_STOCK_NAME_PATTERNS = [
    (re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE), symbol) for name, symbol in _STOCK_NAME_TO_SYMBOL.items()
]


def extract_cashtags(text: str, limit: int = 2, include_stocks: bool = False) -> list[str]:
    """Return up to `limit` $CASHTAGS (e.g. ["$BTC"]) detected in text, in order found.
    Pass include_stocks=True to also detect the tokenized-stock names/tickers above."""
    name_patterns = _NAME_PATTERNS + (_STOCK_NAME_PATTERNS if include_stocks else [])
    ticker_patterns = _TICKER_PATTERNS + (_STOCK_TICKER_PATTERNS if include_stocks else [])
    found: list[str] = []
    for pattern, symbol in name_patterns:
        if pattern.search(text) and symbol not in found:
            found.append(symbol)
    for pattern, symbol in ticker_patterns:
        if pattern.search(text) and symbol not in found:
            found.append(symbol)
    return [f"${s}" for s in found[:limit]]
