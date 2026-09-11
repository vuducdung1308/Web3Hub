"""The three auto-content pipelines, adapted from Binansquare's main_news.py /
main_hot_movers.py / main_signals_auto.py into plain functions the portal's own
poller can call on a timer (see portal/poller.py's _news_loop / _hot_movers_loop /
_signals_auto_loop). Logic is unchanged from the originals; only wiring differs:

  - settings come from ContentSettings (this package) instead of Binansquare's own
    Settings, plus PortalSettings for Telegram (BOT_ROOT already on sys.path via
    ._bot_path, so `from src...` below resolves the same bot code the rest of the
    portal already uses for signals).
  - image/dedupe/state files live under data/content/ instead of Binansquare's data/.
  - each run_*() returns a one-line status string instead of printing to a console
    that nothing is watching.
"""

from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from . import _bot_path  # noqa: F401  (side effect: BOT_ROOT on sys.path)
from .ai_rewriter import rewrite_news_item
from .binance_square_client import BinanceSquareClient, BinanceSquareError
from .chart_generator import generate_market_chart, generate_signal_chart
from .coin_tags import extract_cashtags
from .cost_tracker import record_image_cost
from .hot_movers import fetch_hot_movers
from .hot_movers_writer import generate_hot_movers_post
from .image_generator import (
    generate_cover_image,
    generate_cover_image_gemini,
    generate_cover_image_pollinations,
)
from .news_fetcher import fetch_hot_news
from .settings import ContentSettings
from .signal_writer import generate_market_read_post, generate_signal_post
from .square_extension_bridge import post_with_coin_card_via_extension
from .state import load_posted_urls, mark_posted, record_published_post, DATA_DIR
from .watermark import add_watermark
from src.price_data import fetch_klines
from src.signal_engine import compute_entry_signal, market_snapshot

log = logging.getLogger("portal.content")

IMAGES_DIR = DATA_DIR / "images"
DEDUPE_FILE = DATA_DIR / "signals_auto_posted.json"


def _telegram_notify(telegram, title: str, body: str) -> None:
    if telegram is None or not telegram.enabled:
        return
    try:
        telegram.send(f"{title}\n\n{body}")
    except Exception:
        log.exception("content pipeline telegram notify failed")


def _make_cover_image(cfg: ContentSettings, prompt: str) -> Path | None:
    if not (cfg.generate_images and prompt):
        return None
    out_path = IMAGES_DIR / f"{uuid4().hex}.png"
    try:
        if cfg.image_provider == "pollinations":
            path = generate_cover_image_pollinations(
                prompt=prompt, out_path=out_path,
                width=cfg.pollinations_image_width, height=cfg.pollinations_image_height,
            )
            model_used = "pollinations"
        elif cfg.image_provider == "gemini":
            path = generate_cover_image_gemini(
                prompt=prompt, api_key=cfg.gemini_api_key, model=cfg.gemini_image_model,
                out_path=out_path, aspect_ratio=cfg.gemini_image_aspect_ratio,
            )
            model_used = cfg.gemini_image_model
        else:
            from openai import OpenAI
            path = generate_cover_image(
                prompt=prompt, client=OpenAI(api_key=cfg.openai_api_key),
                model=cfg.openai_image_model, out_path=out_path, size=cfg.openai_image_size,
            )
            model_used = cfg.openai_image_model
        if cfg.watermark_text:
            add_watermark(path, cfg.watermark_text)
        record_image_cost(cfg.image_provider, model_used)
        return path
    except Exception as exc:
        log.warning("cover image generation failed (%s) — posting without one", exc)
        return None


def _publish(
    cfg: ContentSettings, post_text: str, *, image_paths: list[str] | None, coin_symbol: str | None,
    square_api_key: str | None = None, use_extension: bool = True,
) -> tuple[bool, str]:
    """Prefer the Chrome-extension path (real price/sparkline card) when enabled;
    fall back to the OpenAPI (no card) on any failure/timeout. Returns (posted, note).

    `square_api_key` defaults to the primary account; pass BINANCE_SQUARE_OPENAPI_KEY_2
    for a second account. `use_extension=False` skips the extension entirely — it's
    tied to whichever account is logged into the local Chrome (the primary one), so a
    second account always posts through the API."""
    if use_extension and cfg.square_extension_enabled:
        try:
            post_with_coin_card_via_extension(post_text, coin_symbol=coin_symbol)
            return True, f"posted via Chrome extension (card {coin_symbol})"
        except Exception as exc:
            log.warning("extension post failed (%s) — falling back to API", exc)

    client = BinanceSquareClient(square_api_key or cfg.binance_square_api_key)
    try:
        if image_paths:
            result = client.post_images(text=post_text, image_paths=image_paths)
        else:
            result = client.post_text(text=post_text)
        return True, f"posted via API id={result.id} link={result.share_link}"
    except BinanceSquareError as exc:
        return False, f"post failed: {exc}"


# --------------------------------------------------------------------- news
def run_news(cfg: ContentSettings, telegram=None) -> str:
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    api_key = cfg.gemini_api_key if cfg.news_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for news_text_provider={cfg.news_text_provider}"

    posted_urls = load_posted_urls()
    items = [i for i in fetch_hot_news(cryptopanic_api_key=cfg.cryptopanic_api_key, limit=20) if i.url not in posted_urls]
    if not items:
        return "no fresh news items"

    results = []
    for item in items[: cfg.news_posts_per_run]:
        rewritten = rewrite_news_item(
            item, provider=cfg.news_text_provider, api_key=api_key,
            model=cfg.news_text_model, language=cfg.content_language,
        )
        post_text = f"{rewritten.title}\n\n{rewritten.body}"

        if cfg.dry_run:
            results.append(f"[DRY RUN] {rewritten.title}")
            continue

        cover = _make_cover_image(cfg, rewritten.image_prompt)
        first_coin = (extract_cashtags(post_text, limit=1) or [None])[0]
        first_coin = first_coin.lstrip("$") if first_coin else None
        posted, note = _publish(
            cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=first_coin
        )
        if posted:
            mark_posted(item.url)
            record_published_post(
                post_id=None, share_link=None, title=rewritten.title,
                source_url=item.url, had_cover_image=cover is not None,
            )
            _telegram_notify(telegram, f"📰 New post: {rewritten.title}", rewritten.body)
        else:
            _telegram_notify(telegram, f"⚠️ News post failed: {rewritten.title}", note)
        results.append(f"{rewritten.title} -> {note}")
    return "; ".join(results)


# --------------------------------------------------------------- hot movers
def run_hot_movers(cfg: ContentSettings, telegram=None) -> str:
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    api_key = cfg.gemini_api_key if cfg.hot_movers_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for hot_movers_text_provider={cfg.hot_movers_text_provider}"

    movers = fetch_hot_movers(top_n=cfg.hot_movers_top_n, min_volume_usd=cfg.hot_movers_min_volume_usd)
    if not movers["gainers"]:
        return "not enough volume data"

    post = generate_hot_movers_post(
        movers, provider=cfg.hot_movers_text_provider, api_key=api_key,
        model=cfg.hot_movers_text_model, language=cfg.content_language,
    )
    post_text = f"{post.title}\n\n{post.body}"

    if cfg.dry_run:
        return f"[DRY RUN] {post.title}"

    cover = _make_cover_image(cfg, post.image_prompt)
    first_coin = movers["gainers"][0].base
    posted, note = _publish(cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=first_coin)
    if posted:
        record_published_post(
            post_id=None, share_link=None, title=post.title,
            source_url="binance-24hr-ticker", had_cover_image=cover is not None,
        )
        _telegram_notify(telegram, f"📈 New post: {post.title}", post.body)
    else:
        _telegram_notify(telegram, f"⚠️ Hot-movers post failed: {post.title}", note)
    return f"{post.title} -> {note}"


def run_hot_movers_acc2(cfg: ContentSettings, telegram=None) -> str:
    """Same content as run_hot_movers (a fresh Top gainers/losers snapshot generated at
    call time — NOT the same post mirrored from the primary account's own schedule,
    since the two run on independent intervals and would drift apart) but published
    to the SECOND Square account only, via the API (no Chrome-extension card — that
    path is tied to whichever account is logged into the local Chrome)."""
    if not cfg.binance_square_api_key_2 and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY_2 not set"
    api_key = cfg.gemini_api_key if cfg.hot_movers_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for hot_movers_text_provider={cfg.hot_movers_text_provider}"

    movers = fetch_hot_movers(top_n=cfg.hot_movers_top_n, min_volume_usd=cfg.hot_movers_min_volume_usd)
    if not movers["gainers"]:
        return "not enough volume data"

    post = generate_hot_movers_post(
        movers, provider=cfg.hot_movers_text_provider, api_key=api_key,
        model=cfg.hot_movers_text_model, language=cfg.content_language,
    )
    post_text = f"{post.title}\n\n{post.body}"

    if cfg.dry_run:
        return f"[DRY RUN] (acc2) {post.title}"

    cover = _make_cover_image(cfg, post.image_prompt)
    posted, note = _publish(
        cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=None,
        square_api_key=cfg.binance_square_api_key_2, use_extension=False,
    )
    if posted:
        record_published_post(
            post_id=None, share_link=None, title=post.title,
            source_url="binance-24hr-ticker-acc2", had_cover_image=cover is not None,
        )
        _telegram_notify(telegram, "📣 Square hot_movers (acc2)", note)
    else:
        _telegram_notify(telegram, f"⚠️ hot_movers (acc2) failed: {post.title}", note)
    return f"acc2: {post.title} -> {note}"


# ------------------------------------------------------------- signals-auto
def _load_dedupe() -> dict[str, str]:
    import json
    if not DEDUPE_FILE.exists():
        return {}
    try:
        return json.loads(DEDUPE_FILE.read_text())
    except (ValueError, OSError):
        return {}


def _save_dedupe(state: dict[str, str]) -> None:
    import json
    DEDUPE_FILE.parent.mkdir(parents=True, exist_ok=True)
    DEDUPE_FILE.write_text(json.dumps(state, indent=2))


def _recently_posted(symbol: str, state: dict[str, str], hours: int) -> bool:
    from datetime import datetime, timedelta, timezone
    ts = state.get(symbol)
    if not ts:
        return False
    try:
        posted_at = datetime.fromisoformat(ts)
    except ValueError:
        return False
    return datetime.now(timezone.utc) - posted_at < timedelta(hours=hours)


def _post_to_square(key: str, label: str, post_text: str, chart_path, post, kind: str) -> tuple[bool, Optional[str], str]:
    """Post to one Binance Square account. Never raises — returns
    (ok, share_link_or_None, one_line_note) for the caller to fold in."""
    client = BinanceSquareClient(key)
    try:
        result = (
            client.post_images(text=post_text, image_paths=[str(chart_path)])
            if chart_path else client.post_text(text=post_text)
        )
        record_published_post(
            post_id=result.id, share_link=result.share_link, title=post.title,
            source_url=f"signals-auto-{kind}-{label}", had_cover_image=chart_path is not None,
        )
        return True, result.share_link, f"{label}: posted id={result.id} link={result.share_link}"
    except BinanceSquareError as exc:
        return False, None, f"{label}: post failed: {exc}"


def _finalize_and_post(cfg: ContentSettings, post, make_chart, kind: str, chosen: str, telegram) -> str:
    """Shared tail for both the scheduled signals-auto scan and an instant watchlist
    post: render the chart, publish (to the primary account, and to the second one too
    if BINANCE_SQUARE_OPENAPI_KEY_2 is set — signals_auto is the only pipeline mirrored),
    dedupe, log, notify. `dedupe` is re-read/written here (not passed in) so a scheduled
    pass and a watchlist-triggered post can never race past the same symbol's dedupe
    window against a stale in-memory copy."""
    from datetime import datetime, timezone

    # Both "signal" and "market-read" posts are fully self-contained in post.body
    # (header/levels/reason baked in by signal_writer.py) — post.title is for
    # internal logs/notifications only, never part of the posted text.
    post_text = post.body

    if cfg.dry_run:
        accounts = "acc1+acc2" if cfg.binance_square_api_key_2 else "acc1"
        return f"[DRY RUN] ({kind}, {accounts}) {chosen}: {post.title}"

    chart_path = None
    try:
        chart_path = make_chart(IMAGES_DIR / f"{uuid4().hex}.png")
    except Exception as exc:
        log.warning("chart render failed (%s) — posting without one", exc)

    results = [_post_to_square(cfg.binance_square_api_key, "acc1", post_text, chart_path, post, kind)]
    if cfg.binance_square_api_key_2:
        results.append(_post_to_square(cfg.binance_square_api_key_2, "acc2", post_text, chart_path, post, kind))
    summary = "; ".join(note for _, _, note in results)
    ok = [(link, note) for posted, link, note in results if posted]

    if ok:
        dedupe = _load_dedupe()
        dedupe[chosen] = datetime.now(timezone.utc).isoformat()
        _save_dedupe(dedupe)
        # Confirmation only — link(s), not the full post text (that's what's on Square).
        links = "\n".join(link for link, _ in ok if link) or "posted (no link returned)"
        _telegram_notify(telegram, f"📣 Square {kind}: {chosen}", links)
    else:
        _telegram_notify(telegram, f"⚠️ {kind} failed: {post.title}", summary)

    return f"{kind} {chosen} -> {summary}"


def post_signal_now(cfg: ContentSettings, signal, candles, telegram=None) -> str:
    """Post ONE already-detected entry signal to Square right away — used when the
    portal's own watchlist (not the movers scan) fires a fresh entry, so Square isn't
    limited to the signals-auto pipeline's 30-min cadence. Shares the same dedupe file
    as run_signals_auto, keyed by symbol, so the two never double-post the same coin
    within SIGNALS_AUTO_DEDUPE_HOURS."""
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    api_key = cfg.gemini_api_key if cfg.signal_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for signal_text_provider={cfg.signal_text_provider}"

    dedupe = _load_dedupe()
    if _recently_posted(signal.symbol, dedupe, cfg.signals_auto_dedupe_hours):
        return f"skipped: {signal.symbol} posted within the last {cfg.signals_auto_dedupe_hours}h"

    post = generate_signal_post(
        signal, provider=cfg.signal_text_provider, api_key=api_key,
        model=cfg.signal_text_model, language=cfg.content_language,
    )
    make_chart = lambda p: generate_signal_chart(signal, candles, p)  # noqa: E731
    return _finalize_and_post(cfg, post, make_chart, "signal", signal.symbol, telegram)


def run_signals_auto(cfg: ContentSettings, telegram=None) -> str:
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    api_key = cfg.gemini_api_key if cfg.signal_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for signal_text_provider={cfg.signal_text_provider}"

    tf = cfg.signal_timeframe
    dedupe = _load_dedupe()
    lang, provider, model = cfg.content_language, cfg.signal_text_provider, cfg.signal_text_model

    movers = fetch_hot_movers(top_n=cfg.signals_auto_top_n, min_volume_usd=cfg.signals_auto_min_volume_usd)
    mover_syms = [m.symbol for m in movers["gainers"] + movers["losers"]]
    major_syms = [f"{b}USDT" for b in cfg.signals_auto_majors]
    scan: list[str] = []
    for s in mover_syms + major_syms:
        if s not in scan:
            scan.append(s)

    candle_cache: dict[str, list] = {}
    best = None  # (confidence, symbol, signal)
    for symbol in scan:
        if _recently_posted(symbol, dedupe, cfg.signals_auto_dedupe_hours):
            continue
        try:
            candles = fetch_klines(symbol, interval=tf, limit=300)
        except Exception as exc:
            log.info("signals-auto: %s klines failed (%s)", symbol, exc)
            continue
        candle_cache[symbol] = candles
        signal = compute_entry_signal(symbol, tf, candles)
        if signal is None:
            continue
        if best is None or signal.confidence > best[0]:
            best = (signal.confidence, symbol, signal)

    if best is not None:
        _, symbol, signal = best
        candles = candle_cache[symbol]
        post = generate_signal_post(signal, provider=provider, api_key=api_key, model=model, language=lang)
        make_chart = lambda p: generate_signal_chart(signal, candles, p)  # noqa: E731
        return _finalize_and_post(cfg, post, make_chart, "signal", symbol, telegram)

    # No entry qualifies this pass -> a short (~10-line) "market read" on the most
    # actionable major instead, so a quiet pass still posts something. Same compact
    # visual grammar as the entry-signal format, just Price/Resistance/Support instead
    # of Entry/SL/TP (there is no trade).
    mr_best = None  # (score, symbol, snap, candles)
    for symbol in major_syms:
        if _recently_posted(symbol, dedupe, cfg.signals_auto_dedupe_hours):
            continue
        candles = candle_cache.get(symbol)
        if candles is None:
            try:
                candles = fetch_klines(symbol, interval=tf, limit=300)
            except Exception as exc:
                log.info("signals-auto: %s klines failed (%s)", symbol, exc)
                continue
        snap = market_snapshot(symbol, tf, candles)
        if snap is None:
            continue
        score = -abs(snap.adx - 30)  # closest to the tradeable 25-35 ADX band
        if mr_best is None or score > mr_best[0]:
            mr_best = (score, symbol, snap, candles)
    if mr_best is None:
        return "no entry signal and every major posted recently — nothing to post"

    _, symbol, snap, candles = mr_best
    post = generate_market_read_post(snap, provider=provider, api_key=api_key, model=model, language=lang)
    make_chart = lambda p: generate_market_chart(snap, candles, p)  # noqa: E731
    return _finalize_and_post(cfg, post, make_chart, "market-read", symbol, telegram)
