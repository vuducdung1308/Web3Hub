"""Env-driven config for the auto-content pipelines (news / hot-movers / signals-auto)
that post to Binance Square.

Consolidated from /Users/aaa/Binansquare/src/config.py — trimmed to just the content
fields (trading-account keys and Telegram stay on the portal's own PortalSettings,
loaded separately) and given its own CONTENT_ prefix where a name would otherwise be
ambiguous next to the portal's existing settings.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _csv(value: str, default: str) -> list[str]:
    return [c.strip().upper() for c in (value or default).split(",") if c.strip()]


@dataclass(frozen=True)
class ContentSettings:
    # Master switches
    enabled: bool  # if False, none of the three loops start regardless of the below
    dry_run: bool  # print/log only, never actually post — independent of trading's own
    square_extension_enabled: bool

    # Providers / keys
    openai_api_key: str
    gemini_api_key: str
    binance_square_api_key: str
    # Optional second Binance Square account, mirrored for signals_auto ONLY (both the
    # scheduled scan and the instant watchlist-triggered post) — news/hot_movers stay
    # on the primary account. Blank = no mirroring, unchanged single-account behavior.
    binance_square_api_key_2: str
    cryptopanic_api_key: str
    content_language: str

    # Images
    generate_images: bool
    image_provider: str  # "openai" | "gemini" | "pollinations"
    openai_image_model: str
    openai_image_size: str
    gemini_image_model: str
    gemini_image_aspect_ratio: str
    pollinations_image_width: int
    pollinations_image_height: int
    watermark_text: str

    # News pipeline
    news_enabled: bool
    news_interval_hours: int
    news_posts_per_run: int
    news_text_provider: str
    news_text_model: str

    # Hot-movers pipeline (primary account)
    hot_movers_enabled: bool
    hot_movers_interval_hours: int
    hot_movers_top_n: int
    hot_movers_min_volume_usd: float
    hot_movers_text_provider: str
    hot_movers_text_model: str

    # Hot-movers on the SECOND account (binance_square_api_key_2) — its own schedule,
    # same top_n/min_volume/provider/model as above. Only starts if both this is true
    # AND binance_square_api_key_2 is set. Posts via the API only (no Chrome-extension
    # path — that's tied to whichever account is logged into the local Chrome).
    hot_movers_2_enabled: bool
    hot_movers_2_interval_hours: int

    # Signals-auto pipeline (uses the same signal_engine as the rest of the portal)
    signals_auto_enabled: bool
    signals_auto_interval_minutes: int
    signals_auto_top_n: int
    signals_auto_min_volume_usd: float
    signals_auto_dedupe_hours: int
    signals_auto_majors: list[str] = field(default_factory=list)
    signal_timeframe: str = "1h"
    signal_text_provider: str = "gemini"
    signal_text_model: str = "gemini-2.5-flash-lite"


def load_content_settings() -> ContentSettings:
    return ContentSettings(
        enabled=_bool(os.environ.get("CONTENT_ENABLED"), default=False),
        dry_run=_bool(os.environ.get("CONTENT_DRY_RUN"), default=True),
        square_extension_enabled=_bool(os.environ.get("SQUARE_EXTENSION_ENABLED"), default=False),
        openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
        binance_square_api_key=os.environ.get("BINANCE_SQUARE_OPENAPI_KEY", ""),
        binance_square_api_key_2=os.environ.get("BINANCE_SQUARE_OPENAPI_KEY_2", ""),
        cryptopanic_api_key=os.environ.get("CRYPTOPANIC_API_KEY", ""),
        content_language=os.environ.get("CONTENT_LANGUAGE", "en"),
        generate_images=_bool(os.environ.get("GENERATE_IMAGES"), default=True),
        image_provider=os.environ.get("IMAGE_PROVIDER", "pollinations").strip().lower(),
        openai_image_model=os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-1"),
        openai_image_size=os.environ.get("OPENAI_IMAGE_SIZE", "1536x1024"),
        gemini_image_model=os.environ.get("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image"),
        gemini_image_aspect_ratio=os.environ.get("GEMINI_IMAGE_ASPECT_RATIO", "16:9"),
        pollinations_image_width=int(os.environ.get("POLLINATIONS_IMAGE_WIDTH", "1344")),
        pollinations_image_height=int(os.environ.get("POLLINATIONS_IMAGE_HEIGHT", "768")),
        watermark_text=os.environ.get("WATERMARK_TEXT", ""),
        news_enabled=_bool(os.environ.get("CONTENT_NEWS_ENABLED"), default=True),
        news_interval_hours=int(os.environ.get("NEWS_INTERVAL_HOURS", "2")),
        news_posts_per_run=int(os.environ.get("NEWS_POSTS_PER_RUN", "1")),
        news_text_provider=os.environ.get("NEWS_TEXT_PROVIDER", "gemini").strip().lower(),
        news_text_model=os.environ.get("NEWS_TEXT_MODEL", "gemini-2.5-flash-lite"),
        hot_movers_enabled=_bool(os.environ.get("CONTENT_HOT_MOVERS_ENABLED"), default=True),
        hot_movers_interval_hours=int(os.environ.get("HOT_MOVERS_INTERVAL_HOURS", "4")),
        hot_movers_top_n=int(os.environ.get("HOT_MOVERS_TOP_N", "5")),
        hot_movers_min_volume_usd=float(os.environ.get("HOT_MOVERS_MIN_VOLUME_USD", "5000000")),
        hot_movers_text_provider=os.environ.get("HOT_MOVERS_TEXT_PROVIDER", "gemini").strip().lower(),
        hot_movers_text_model=os.environ.get("HOT_MOVERS_TEXT_MODEL", "gemini-2.5-flash-lite"),
        hot_movers_2_enabled=_bool(os.environ.get("CONTENT_HOT_MOVERS_2_ENABLED"), default=True),
        hot_movers_2_interval_hours=int(os.environ.get("HOT_MOVERS_2_INTERVAL_HOURS", "6")),
        signals_auto_enabled=_bool(os.environ.get("CONTENT_SIGNALS_AUTO_ENABLED"), default=True),
        signals_auto_interval_minutes=int(os.environ.get("SIGNALS_AUTO_INTERVAL_MINUTES", "30")),
        signals_auto_top_n=int(os.environ.get("SIGNALS_AUTO_TOP_N", "15")),
        signals_auto_min_volume_usd=float(os.environ.get("SIGNALS_AUTO_MIN_VOLUME_USD", "5000000")),
        signals_auto_dedupe_hours=int(os.environ.get("SIGNALS_AUTO_DEDUPE_HOURS", "4")),
        signals_auto_majors=_csv(
            os.environ.get("SIGNALS_AUTO_MAJORS", ""), "BTC,ETH,BNB,SOL,XRP,DOGE,ADA,TRX,LINK,AVAX"
        ),
        signal_timeframe=os.environ.get("SIGNAL_TIMEFRAME", "1h"),
        signal_text_provider=os.environ.get("SIGNAL_TEXT_PROVIDER", "gemini").strip().lower(),
        signal_text_model=os.environ.get("SIGNAL_TEXT_MODEL", "gemini-2.5-flash-lite"),
    )
