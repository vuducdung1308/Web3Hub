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
    approval_required: bool  # every post waits for the owner's OK in Telegram before it goes to Square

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
    image_style: str  # "cartoon" (headline + characters + callouts) | "plain" (the writer's prompt as is)
    image_mascot: str  # optional recurring character description, e.g. "a small green frog in a Bitcoin shirt"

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

    # Trending-topics: NOT a separate schedule — run_hot_movers / run_hot_movers_acc2
    # each try this FIRST on their own interval (writes a post ABOUT a Binance Square
    # trending hashtag itself, see trending_hashtags.py / trending_topics_writer.py) and
    # only fall back to a Top gainers/losers post when every candidate is already
    # posted-today (shared dedupe across both accounts) or not crypto-relevant.
    trending_topics_scan_limit: int
    trending_topics_dedupe_hours: int
    trending_topics_text_provider: str
    trending_topics_text_model: str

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

    # Illustrative PnL card (pnl_card.py) — acc1-only, appended as a SECOND image after
    # the technical chart on real entry-signal posts. Off unless a real photo + referral
    # code are configured. The numbers are simulated (see pnl_card.py's own docstring
    # for why); the on-image "simulated" banner is mandatory and not configurable here.
    pnl_card_enabled: bool = False
    pnl_card_photo_path: str = ""
    pnl_card_referral_code: str = ""
    pnl_card_display_name: str = ""
    pnl_card_leverage: int = 10
    pnl_card_margin_usdt: float = 10.0
    pnl_card_qr_url: str = ""

    # Switches added with the in-portal config page (portal/content/runtime_config.py):
    # the trending-topic posts have their own on/off (they run inside the hot-movers ticks),
    # and the second account can be left out of the signals mirror without removing its key.
    trending_topics_enabled: bool = True
    signals_auto_acc2_enabled: bool = True

    # Follow-up posts on trade calls already published (signal_tracker.py): TP/SL events and a daily round-up.
    signal_updates_enabled: bool = True
    signal_updates_interval_minutes: int = 15
    signal_update_hour: int = 9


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
        approval_required=_bool(os.environ.get("CONTENT_APPROVAL_REQUIRED"), default=True),
        generate_images=_bool(os.environ.get("GENERATE_IMAGES"), default=True),
        image_provider=os.environ.get("IMAGE_PROVIDER", "pollinations").strip().lower(),
        openai_image_model=os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-1"),
        openai_image_size=os.environ.get("OPENAI_IMAGE_SIZE", "1536x1024"),
        gemini_image_model=os.environ.get("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image"),
        gemini_image_aspect_ratio=os.environ.get("GEMINI_IMAGE_ASPECT_RATIO", "16:9"),
        pollinations_image_width=int(os.environ.get("POLLINATIONS_IMAGE_WIDTH", "1344")),
        pollinations_image_height=int(os.environ.get("POLLINATIONS_IMAGE_HEIGHT", "768")),
        watermark_text=os.environ.get("WATERMARK_TEXT", ""),
        image_style=os.environ.get("CONTENT_IMAGE_STYLE", "cartoon").strip().lower(),
        image_mascot=os.environ.get("CONTENT_IMAGE_MASCOT", "").strip(),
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
        trending_topics_scan_limit=int(os.environ.get("TRENDING_TOPICS_SCAN_LIMIT", "15")),
        trending_topics_dedupe_hours=int(os.environ.get("TRENDING_TOPICS_DEDUPE_HOURS", "24")),
        trending_topics_text_provider=os.environ.get("TRENDING_TOPICS_TEXT_PROVIDER", "gemini").strip().lower(),
        trending_topics_text_model=os.environ.get("TRENDING_TOPICS_TEXT_MODEL", "gemini-2.5-flash-lite"),
        signals_auto_enabled=_bool(os.environ.get("CONTENT_SIGNALS_AUTO_ENABLED"), default=True),
        signals_auto_interval_minutes=int(os.environ.get("SIGNALS_AUTO_INTERVAL_MINUTES", "60")),
        signals_auto_top_n=int(os.environ.get("SIGNALS_AUTO_TOP_N", "15")),
        signals_auto_min_volume_usd=float(os.environ.get("SIGNALS_AUTO_MIN_VOLUME_USD", "5000000")),
        signals_auto_dedupe_hours=int(os.environ.get("SIGNALS_AUTO_DEDUPE_HOURS", "4")),
        signals_auto_majors=_csv(
            os.environ.get("SIGNALS_AUTO_MAJORS", ""), "BTC,ETH,BNB,SOL,XRP,DOGE,ADA,TRX,LINK,AVAX"
        ),
        signal_timeframe=os.environ.get("SIGNAL_TIMEFRAME", "1h"),
        signal_text_provider=os.environ.get("SIGNAL_TEXT_PROVIDER", "gemini").strip().lower(),
        signal_text_model=os.environ.get("SIGNAL_TEXT_MODEL", "gemini-2.5-flash-lite"),
        pnl_card_enabled=_bool(os.environ.get("PNL_CARD_ENABLED"), default=False),
        pnl_card_photo_path=os.environ.get("PNL_CARD_PHOTO_PATH", ""),
        pnl_card_referral_code=os.environ.get("PNL_CARD_REFERRAL_CODE", ""),
        pnl_card_display_name=os.environ.get("PNL_CARD_DISPLAY_NAME", ""),
        pnl_card_leverage=int(os.environ.get("PNL_CARD_LEVERAGE", "10")),
        pnl_card_margin_usdt=float(os.environ.get("PNL_CARD_MARGIN_USDT", "10")),
        pnl_card_qr_url=os.environ.get("PNL_CARD_QR_URL", ""),
        trending_topics_enabled=_bool(os.environ.get("CONTENT_TRENDING_TOPICS_ENABLED"), default=True),
        signals_auto_acc2_enabled=_bool(os.environ.get("CONTENT_SIGNALS_AUTO_ACC2_ENABLED"), default=True),
        signal_updates_enabled=_bool(os.environ.get("CONTENT_SIGNAL_UPDATES_ENABLED"), default=True),
        signal_updates_interval_minutes=int(os.environ.get("SIGNAL_UPDATES_INTERVAL_MINUTES", "15")),
        signal_update_hour=int(os.environ.get("SIGNAL_UPDATE_HOUR", "9")),
    )
