"""The auto-content pipelines, adapted from Binansquare's main_news.py /
main_hot_movers.py / main_signals_auto.py into plain functions the portal's own
poller can call on a timer (see portal/poller.py's _news_loop / _hot_movers_loop /
_signals_auto_loop). Logic is unchanged from the originals; only wiring differs:

  - settings come from ContentSettings (this package) instead of Binansquare's own
    Settings, plus PortalSettings for Telegram. The signal engine is the portal's own
    (portal/engine), shared with the rest of the portal.
  - image/dedupe/state files live under data/content/ instead of Binansquare's data/.
  - each run_*() returns a one-line status string instead of printing to a console
    that nothing is watching.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from uuid import uuid4

from . import approval, signal_tracker
from .ai_rewriter import rewrite_news_item
from .binance_square_client import BinanceSquareClient, BinanceSquareError
from .chart_generator import generate_signal_chart
from .coin_tags import extract_cashtags
from .cost_tracker import record_image_cost
from .hot_movers import fetch_hot_movers
from .hot_movers_writer import generate_hot_movers_post
from .image_style import compose_prompt, safe_brief
from .image_generator import (
    generate_cover_image,
    generate_cover_image_gemini,
    generate_cover_image_pollinations,
)
from .news_fetcher import fetch_hot_news
from .settings import ContentSettings
from .signal_writer import generate_signal_post
from .square_extension_bridge import post_with_coin_card_via_extension
from .state import load_posted_urls, mark_posted, next_rotation_index, record_published_post, DATA_DIR
from .text_utils import ensure_tokens
from .trending_hashtags import fetch_trending_hashtags, fetch_trending_topics, pick_relevant_hashtags
from .trending_topics_writer import generate_trending_topic_post
from .watermark import add_watermark
from ..engine.price_data import fetch_klines
from ..engine.signal_engine import compute_entry_signal

log = logging.getLogger("portal.content")

IMAGES_DIR = DATA_DIR / "images"
DEDUPE_FILE = DATA_DIR / "signals_auto_posted.json"
TOPIC_DEDUPE_FILE = DATA_DIR / "trending_topics_posted.json"


def _telegram_notify(telegram, title: str, body: str) -> None:
    if telegram is None or not telegram.enabled:
        return
    try:
        telegram.send(f"{title}\n\n{body}")
    except Exception:
        log.exception("content pipeline telegram notify failed")


def _with_trending_hashtags(post_text: str, limit: int = 2) -> str:
    """Append up to `limit` Square trending hashtags that are actually relevant to this
    post's coin(s) — never a random popular-but-unrelated one. Best-effort: any failure
    (network, parsing) just skips the hashtags, never blocks posting."""
    try:
        tags = pick_relevant_hashtags(post_text, fetch_trending_hashtags(), limit=limit)
    except Exception:
        log.warning("trending hashtags lookup failed", exc_info=True)
        tags = []
    return f"{post_text}\n\n{' '.join(tags)}" if tags else post_text


MAX_NEWS_CASHTAGS = 2  # Square rejects posts with too many $cashtags — see hot_movers_writer.py


def _with_hot_coin_tag(cfg: ContentSettings, post_text: str) -> str:
    """Append one $CASHTAG for a currently-hot coin (top 24h gainer), rotating through
    the list on each call (next_rotation_index) so consecutive news posts don't all tag
    the same top mover — independent of whether the article itself is about that coin
    (a reach/discovery tag, same idea as _with_trending_hashtags). Skipped if the post
    already carries MAX_NEWS_CASHTAGS cashtags of its own, to stay under Square's
    (informally observed) cashtag-spam limit. Best-effort: any failure just skips it."""
    try:
        if len(extract_cashtags(post_text, limit=MAX_NEWS_CASHTAGS + 1)) >= MAX_NEWS_CASHTAGS:
            return post_text
        movers = fetch_hot_movers(top_n=cfg.hot_movers_top_n, min_volume_usd=cfg.hot_movers_min_volume_usd)
        gainers = movers["gainers"]
        if not gainers:
            return post_text
        idx = next_rotation_index("news_hot_coin", len(gainers))
        tag = f"${gainers[idx].base}"
    except Exception:
        log.warning("hot-coin tag lookup failed", exc_info=True)
        return post_text
    return ensure_tokens(post_text, [tag])


def _make_cover_image(cfg: ContentSettings, prompt: str) -> Path | None:
    """Cover image for a post, or None. A refusal/empty answer from the model gets one retry with a plainer
    brief (the usual cause is a real company name or an odd scene in the first one)."""
    if not (cfg.generate_images and prompt):
        return None
    path = _make_cover_image_once(cfg, prompt)
    if path is None and cfg.image_provider != "pollinations":
        path = _make_cover_image_once(cfg, safe_brief(prompt))
        if path:
            log.info("cover image: the plainer retry brief worked")
    return path


def make_cover_image(cfg: ContentSettings, brief: str) -> Path | None:
    """Public entry used by the Telegram 'redraw image' button."""
    return _make_cover_image(cfg, brief)


def _make_cover_image_once(cfg: ContentSettings, prompt: str) -> Path | None:
    out_path = IMAGES_DIR / f"{uuid4().hex}.png"
    prompt = compose_prompt(prompt, style=cfg.image_style, provider=cfg.image_provider, language=cfg.content_language,
                            ratio=cfg.gemini_image_aspect_ratio, mascot=cfg.image_mascot)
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
        log.warning("cover image generation failed (%s)", exc)
        return None


def _publish(
    cfg: ContentSettings, post_text: str, *, image_paths: list[str] | None, coin_symbol: str | None,
    square_api_key: str | None = None, use_extension: bool = True, meta: dict | None = None,
) -> tuple[bool, str]:
    """Prefer the Chrome-extension path (real price/sparkline card) when enabled;
    fall back to the OpenAPI (no card) on any failure/timeout. Returns (posted, note).

    `square_api_key` defaults to the primary account; pass BINANCE_SQUARE_OPENAPI_KEY_2
    for a second account. `use_extension=False` skips the extension entirely — it's
    tied to whichever account is logged into the local Chrome (the primary one), so a
    second account always posts through the API.

    `meta` ({kind, pipeline, title, source_url}) is what lets the approval gate save a draft
    instead of publishing: when approval is required the post is queued and the note starts
    with approval.QUEUED (callers must treat that as "not posted, not failed")."""
    if meta is not None and approval.required(cfg):
        acc2 = bool(square_api_key) and square_api_key == cfg.binance_square_api_key_2 != cfg.binance_square_api_key
        item = {"account": 2 if acc2 else 1, "mode": "publish", "label": "acc2" if acc2 else "acc1",
                "images": [str(p) for p in (image_paths or [])], "coin_symbol": coin_symbol,
                "use_extension": use_extension}
        d = approval.queue(kind=meta["kind"], pipeline=meta["pipeline"], title=meta["title"], text=post_text,
                           items=[item], source_url=meta.get("source_url", ""), image_prompt=meta.get("image_prompt", ""))
        if d is None:
            return False, "not posted: approval is required but Telegram is not available"
        return False, f"{approval.QUEUED} (draft {d['id']})"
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

    if approval.required(cfg) and approval.too_many_pending("news"):
        return "skipped: the previous news draft is still waiting for approval"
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
        post_text = _with_trending_hashtags(f"{rewritten.title}\n\n{rewritten.body}")
        post_text = _with_hot_coin_tag(cfg, post_text)

        if cfg.dry_run:
            results.append(f"[DRY RUN] {rewritten.title}")
            continue

        cover = _make_cover_image(cfg, rewritten.image_prompt)
        first_coin = (extract_cashtags(post_text, limit=1) or [None])[0]
        first_coin = first_coin.lstrip("$") if first_coin else None
        posted, note = _publish(
            cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=first_coin,
            meta={"kind": "news", "pipeline": "news", "title": rewritten.title, "source_url": item.url,
                  "image_prompt": rewritten.image_prompt},
        )
        if approval.is_queued(note):
            mark_posted(item.url)               # drafted: never write the same article twice
            results.append(f"{rewritten.title} -> {note}")
            continue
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
_TOPIC_LOCK = threading.Lock()


def _try_trending_topic(cfg: ContentSettings, telegram, **kwargs) -> Optional[str]:
    """Serialized: acc1 and acc2 loops can fire within seconds of each other, and both
    read the shared topic dedupe before either writes it — without this they pick the
    same hashtag."""
    if not cfg.trending_topics_enabled:
        return None  # switched off in the portal config -> straight to the top gainers/losers post
    with _TOPIC_LOCK:
        return _try_trending_topic_locked(cfg, telegram, **kwargs)


def _try_trending_topic_locked(
    cfg: ContentSettings, telegram, *, square_api_key: str, use_extension: bool, account_label: str,
    attach_image: bool = True, include_stocks: bool = False, fallback_cashtags: list[str] | None = None,
    only_topic: dict | None = None, pipeline: str = "",
) -> Optional[str]:
    """Try to write+post about ONE fresh (not posted-today), crypto-relevant trending
    hashtag for this account slot. Returns a result note if it produced a post attempt
    (success, failure, or a [DRY RUN] line) — the caller returns that note as-is. Returns
    None only when every scanned candidate was either already posted today (shared
    dedupe across both accounts — a topic used by acc1 isn't retried by acc2 either) or
    not crypto-relevant; the caller's hot_movers content is the fallback for None.

    `attach_image=False` (used for acc2, per user request) skips cover-image generation
    entirely for this post type — trending-topic posts go out as text-only on that
    account. `include_stocks`/`fallback_cashtags` (also acc2-only, per user request) let
    a relevant tokenized-stock cashtag count as "relevant" too, and guarantee SOME
    cashtag (falling back to e.g. $BTC/$ETH) when nothing relevant is found at all."""
    from datetime import datetime, timezone

    api_key = cfg.gemini_api_key if cfg.trending_topics_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return None  # no key configured for this pipeline -> silently fall back

    dedupe = _load_dedupe(TOPIC_DEDUPE_FILE)
    topics = fetch_trending_topics(limit=cfg.trending_topics_scan_limit)
    candidates = [t for t in topics if not _recently_posted(t["hashtag"], dedupe, cfg.trending_topics_dedupe_hours)]
    if only_topic is not None:          # owner asked for this exact hashtag: skip the dedupe window
        candidates = [only_topic]

    for topic in candidates:
        post = generate_trending_topic_post(
            topic["hashtag"], topic, provider=cfg.trending_topics_text_provider,
            api_key=api_key, model=cfg.trending_topics_text_model, language=cfg.content_language,
            include_stocks=include_stocks, fallback_cashtags=fallback_cashtags,
        )
        if not post.relevant and only_topic is not None:
            return f"{topic['hashtag']} was judged not crypto-related, so no post was written"
        if not post.relevant:
            # Don't re-evaluate this one again today; try the next candidate now.
            dedupe[topic["hashtag"]] = datetime.now(timezone.utc).isoformat()
            continue

        if cfg.dry_run:
            _save_dedupe(dedupe, TOPIC_DEDUPE_FILE)
            return f"[DRY RUN]{account_label} trending {topic['hashtag']}: {post.title}"

        cover = _make_cover_image(cfg, post.image_prompt) if attach_image else None
        first_coin = (extract_cashtags(post.body, limit=1) or [None])[0]
        first_coin = first_coin.lstrip("$") if first_coin else None
        # Title first, like news / hot movers: the style guide puts the 🚨 label + hook in the
        # title, so posting only the body dropped the post's first line.
        post_text = f"{post.title}\n\n{post.body}" if post.title else post.body
        posted, note = _publish(
            cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=first_coin,
            square_api_key=square_api_key, use_extension=use_extension,
            meta={"kind": "trending", "pipeline": pipeline or ("hot_movers_acc2" if account_label else "hot_movers"),
                  "title": post.title, "source_url": f"trending-topic-{topic['hashtag']}{account_label}",
                  "image_prompt": post.image_prompt if attach_image else ""},
        )
        if approval.is_queued(note):
            dedupe[topic["hashtag"]] = datetime.now(timezone.utc).isoformat()   # drafted: do not pick it again
            _save_dedupe(dedupe, TOPIC_DEDUPE_FILE)
            return f"trending {topic['hashtag']} -> {note}"
        if posted:
            dedupe[topic["hashtag"]] = datetime.now(timezone.utc).isoformat()
            record_published_post(
                post_id=None, share_link=None, title=post.title,
                source_url=f"trending-topic-{topic['hashtag']}{account_label}", had_cover_image=cover is not None,
            )
            _telegram_notify(telegram, f"🔥 New post{account_label}: {post.title}", post.body)
        else:
            _telegram_notify(telegram, f"⚠️ Trending-topic post failed{account_label}: {post.title}", note)
        _save_dedupe(dedupe, TOPIC_DEDUPE_FILE)
        return f"trending {topic['hashtag']} -> {note}"

    _save_dedupe(dedupe, TOPIC_DEDUPE_FILE)
    return None


def run_hot_movers(cfg: ContentSettings, telegram=None) -> str:
    """Each scheduled slot tries a fresh trending-topic post FIRST (_try_trending_topic)
    — only when every trending candidate is already posted-today or not crypto-relevant
    does this slot fall back to the classic Top gainers/losers post below."""
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    if approval.required(cfg) and approval.too_many_pending("hot_movers"):
        return "skipped: the previous hot_movers draft is still waiting for approval"

    trending_note = _try_trending_topic(
        cfg, telegram, square_api_key=cfg.binance_square_api_key, use_extension=True, account_label="",
        pipeline="hot_movers",
    )
    if trending_note is not None:
        return trending_note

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
    post_text = _with_trending_hashtags(f"{post.title}\n\n{post.body}")

    if cfg.dry_run:
        return f"[DRY RUN] {post.title}"

    cover = _make_cover_image(cfg, post.image_prompt)
    first_coin = movers["gainers"][0].base
    posted, note = _publish(
        cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=first_coin,
        meta={"kind": "hot_movers", "pipeline": "hot_movers", "title": post.title, "source_url": "binance-24hr-ticker",
              "image_prompt": post.image_prompt},
    )
    if approval.is_queued(note):
        return f"{post.title} -> {note}"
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
    """Same fallback content as run_hot_movers (a fresh Top gainers/losers snapshot
    generated at call time — NOT the same post mirrored from the primary account's own
    schedule, since the two run on independent intervals and would drift apart) but
    published to the SECOND Square account only, via the API (no Chrome-extension card
    — that path is tied to whichever account is logged into the local Chrome). Also
    tries a fresh trending-topic post first, same as run_hot_movers, sharing the same
    per-hashtag dedupe so the two accounts never cover the same trending topic twice."""
    if not cfg.binance_square_api_key_2 and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY_2 not set"
    if approval.required(cfg) and approval.too_many_pending("hot_movers_acc2"):
        return "skipped: the previous hot_movers (acc2) draft is still waiting for approval"

    trending_note = _try_trending_topic(
        cfg, telegram, square_api_key=cfg.binance_square_api_key_2, use_extension=False, account_label=" (acc2)",
        attach_image=False, include_stocks=True, fallback_cashtags=["$BTC", "$ETH"], pipeline="hot_movers_acc2",
    )
    if trending_note is not None:
        return trending_note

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
    post_text = _with_trending_hashtags(f"{post.title}\n\n{post.body}")

    if cfg.dry_run:
        return f"[DRY RUN] (acc2) {post.title}"

    cover = _make_cover_image(cfg, post.image_prompt)
    posted, note = _publish(
        cfg, post_text, image_paths=[str(cover)] if cover else None, coin_symbol=None,
        square_api_key=cfg.binance_square_api_key_2, use_extension=False,
        meta={"kind": "hot_movers", "pipeline": "hot_movers_acc2", "title": post.title,
              "source_url": "binance-24hr-ticker-acc2", "image_prompt": post.image_prompt},
    )
    if approval.is_queued(note):
        return f"acc2: {post.title} -> {note}"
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
def _load_dedupe(path: Path = DEDUPE_FILE) -> dict[str, str]:
    import json
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (ValueError, OSError):
        return {}


def _save_dedupe(state: dict[str, str], path: Path = DEDUPE_FILE) -> None:
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2))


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


def _post_to_square(key: str, label: str, post_text: str, image_paths: list, post, kind: str) -> tuple[bool, Optional[str], str]:
    """Post to one Binance Square account. Never raises — returns
    (ok, share_link_or_None, one_line_note) for the caller to fold in."""
    client = BinanceSquareClient(key)
    try:
        result = (
            client.post_images(text=post_text, image_paths=[str(p) for p in image_paths])
            if image_paths else client.post_text(text=post_text)
        )
        record_published_post(
            post_id=result.id, share_link=result.share_link, title=post.title,
            source_url=f"signals-auto-{kind}-{label}", had_cover_image=bool(image_paths),
        )
        return True, result.share_link, f"{label}: posted id={result.id} link={result.share_link}"
    except BinanceSquareError as exc:
        return False, None, f"{label}: post failed: {exc}"


def _make_pnl_card(cfg: ContentSettings, symbol: str, direction: str, entry_price: float) -> Optional[Path]:
    """Illustrative PnL card for acc1 only — see pnl_card.py's own module docstring for
    why the numbers are simulated and why the on-image disclosure banner is mandatory.
    Requires PNL_CARD_ENABLED plus a referral code + display name in .env; a photo is
    optional (pnl_card.py generates a background/avatar when none is set). Silently
    skipped (never blocks the real post) if required config is missing or rendering
    fails for any reason."""
    if not (cfg.pnl_card_enabled and cfg.pnl_card_referral_code and cfg.pnl_card_display_name):
        return None
    try:
        from .pnl_card import generate_pnl_card
        out_path = IMAGES_DIR / f"{uuid4().hex}_pnl.png"
        result = generate_pnl_card(
            photo_path=cfg.pnl_card_photo_path or None, display_name=cfg.pnl_card_display_name,
            referral_code=cfg.pnl_card_referral_code, symbol=symbol, direction=direction,
            entry_price=entry_price, out_path=out_path, qr_url=cfg.pnl_card_qr_url or None,
            language=cfg.content_language, leverage=cfg.pnl_card_leverage, margin_usdt=cfg.pnl_card_margin_usdt,
        )
        return result.path
    except Exception:
        log.warning("PnL card render failed — posting without it", exc_info=True)
        return None


def _finalize_and_post(
    cfg: ContentSettings, post, make_chart, kind: str, chosen: str, telegram,
    *, direction: Optional[str] = None, entry_price: Optional[float] = None, call: Optional[dict] = None,
) -> str:
    """Shared tail for both the scheduled signals-auto scan and an instant watchlist
    post: render the chart, publish (to the primary account, and to the second one too
    if BINANCE_SQUARE_OPENAPI_KEY_2 is set — signals_auto is the only pipeline mirrored),
    dedupe, log, notify. `dedupe` is re-read/written here (not passed in) so a scheduled
    pass and a watchlist-triggered post can never race past the same symbol's dedupe
    window against a stale in-memory copy.

    `direction`/`entry_price` (only set for kind="signal") drive the optional acc1-only
    PnL card — a SECOND image appended after the technical chart, acc2 never gets it."""
    from datetime import datetime, timezone

    # Both "signal" and "market-read" posts are fully self-contained in post.body
    # (header/levels/reason baked in by signal_writer.py) — post.title is for
    # internal logs/notifications only, never part of the posted text.
    post_text = _with_trending_hashtags(post.body)

    if cfg.dry_run:
        accounts = "acc1+acc2" if (cfg.binance_square_api_key_2 and cfg.signals_auto_acc2_enabled) else "acc1"
        return f"[DRY RUN] ({kind}, {accounts}) {chosen}: {post.title}"

    chart_path = None
    try:
        chart_path = make_chart(IMAGES_DIR / f"{uuid4().hex}.png")
    except Exception as exc:
        log.warning("chart render failed (%s) — posting without one", exc)

    acc1_images = [chart_path] if chart_path else []
    if kind == "signal" and direction and entry_price:
        pnl_card_path = _make_pnl_card(cfg, chosen, direction, entry_price)
        if pnl_card_path:
            acc1_images.append(pnl_card_path)

    acc2_on = bool(cfg.binance_square_api_key_2 and cfg.signals_auto_acc2_enabled)
    if approval.required(cfg):
        items = [{"account": 1, "mode": "square", "label": "acc1", "images": [str(p) for p in acc1_images]}]
        if acc2_on:
            items.append({"account": 2, "mode": "square", "label": "acc2", "images": [str(chart_path)] if chart_path else []})
        d = approval.queue(kind="signal", pipeline="signals_auto", title=post.title, text=post_text, items=items,
                           source_url=f"signals-auto-{kind}", call=call)
        if d is None:
            return f"{kind} {chosen} -> not posted: approval is required but Telegram is not available"
        dedupe = _load_dedupe()
        dedupe[chosen] = datetime.now(timezone.utc).isoformat()   # drafted: do not draft this coin again soon
        _save_dedupe(dedupe)
        return f"{kind} {chosen} -> {approval.QUEUED} (draft {d['id']})"

    results = [_post_to_square(cfg.binance_square_api_key, "acc1", post_text, acc1_images, post, kind)]
    if acc2_on:
        acc2_images = [chart_path] if chart_path else []
        results.append(_post_to_square(cfg.binance_square_api_key_2, "acc2", post_text, acc2_images, post, kind))
    summary = "; ".join(note for _, _, note in results)
    ok = [(link, note) for posted, link, note in results if posted]

    if ok:
        if call:      # remember the call: TP/SL and daily follow-ups are written from this record
            reached = [{"account": n, "label": f"acc{n}", "link": link}
                       for n, (posted, link, _) in zip((1, 2), results) if posted]
            signal_tracker.register({**call, "id": uuid4().hex[:8]}, reached)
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
    if approval.required(cfg) and approval.too_many_pending("signals_auto"):
        return "skipped: signal drafts are still waiting for approval"

    post = generate_signal_post(
        signal, provider=cfg.signal_text_provider, api_key=api_key,
        model=cfg.signal_text_model, language=cfg.content_language,
    )
    make_chart = lambda p: generate_signal_chart(signal, candles, p)  # noqa: E731
    return _finalize_and_post(
        cfg, post, make_chart, "signal", signal.symbol, telegram,
        direction=signal.direction, entry_price=signal.entry,
        call=signal_tracker.call_from_signal(signal),
    )


def run_signals_auto(cfg: ContentSettings, telegram=None) -> str:
    if not cfg.binance_square_api_key and not cfg.dry_run:
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    api_key = cfg.gemini_api_key if cfg.signal_text_provider == "gemini" else cfg.openai_api_key
    if not api_key:
        return f"skipped: no API key for signal_text_provider={cfg.signal_text_provider}"

    if approval.required(cfg) and approval.too_many_pending("signals_auto"):
        return "skipped: signal drafts are still waiting for approval"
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
        rank = signal.adx_value          # TradeSignal has no "confidence": prefer the strongest trend
        if best is None or rank > best[0]:
            best = (rank, symbol, signal)

    if best is not None:
        _, symbol, signal = best
        candles = candle_cache[symbol]
        post = generate_signal_post(signal, provider=provider, api_key=api_key, model=model, language=lang)
        make_chart = lambda p: generate_signal_chart(signal, candles, p)  # noqa: E731
        return _finalize_and_post(
            cfg, post, make_chart, "signal", symbol, telegram,
            direction=signal.direction, entry_price=signal.entry,
            call=signal_tracker.call_from_signal(signal),
        )

    # No entry qualifies this pass -> post nothing (paused at the user's request: only
    # post a real LONG/SHORT entry, never the old "market read" no-trade filler). The
    # scan itself still runs on schedule so a real entry is still caught promptly.
    return "no entry signal this pass — nothing to post (market-read fallback disabled)"


# ------------------------------------------------------------ owner-requested topic
def run_topic(cfg: ContentSettings, telegram=None, *, hashtag: str, account: int = 1) -> str:
    """Write (and, per the approval setting, draft or publish) a post about ONE hashtag the
    owner named — used by the Telegram `/post #Tag` command. Skips the dedupe window but
    still lets the writer refuse a hashtag that is not about crypto."""
    tag = "#" + hashtag.lstrip("#")
    key = cfg.binance_square_api_key_2 if account == 2 else cfg.binance_square_api_key
    if not key and not cfg.dry_run:
        return f"skipped: no Square API key for account {account}"
    stats = {}
    try:
        stats = next((t for t in fetch_trending_topics(limit=50) if t["hashtag"].lower() == tag.lower()), {})
    except Exception:
        log.warning("trending lookup for %s failed", tag, exc_info=True)
    topic = {**stats, "hashtag": stats.get("hashtag", tag)}
    kw = dict(square_api_key=key, use_extension=account == 1, account_label="" if account == 1 else " (acc2)",
              only_topic=topic, pipeline="manual")
    if account == 2:
        kw.update(attach_image=False, include_stocks=True, fallback_cashtags=["$BTC", "$ETH"])
    note = _try_trending_topic(cfg, telegram, **kw)
    return note or f"{tag}: nothing written"


# ----------------------------------------------------- publishing an approved draft
def execute_draft(cfg: ContentSettings, draft: dict) -> tuple[bool, str]:
    """Publish a draft the owner approved. Returns (all_ok, one-line summary with links).
    Never raises. Uses a copy of the settings with the gate off so it cannot queue itself again."""
    import dataclasses
    from types import SimpleNamespace

    cfg2 = dataclasses.replace(cfg, approval_required=False)
    text, notes, all_ok = draft["text"], [], True
    for it in draft["items"]:
        key = cfg.binance_square_api_key_2 if it["account"] == 2 else cfg.binance_square_api_key
        label = it.get("label", f"acc{it['account']}")
        if it.get("done"):
            notes.append(f"{label}: already posted")
            continue
        if not key:
            notes.append(f"{label}: no Square API key"); all_ok = False
            continue
        images = [p for p in it.get("images", []) if Path(p).exists()]
        try:
            if it["mode"] == "square":
                ok, link, note = _post_to_square(key, label, text, images, SimpleNamespace(title=draft["title"]), draft["kind"])
                it["link"] = link
            else:
                ok, note = _publish(cfg2, text, image_paths=images or None, coin_symbol=it.get("coin_symbol"),
                                    square_api_key=key, use_extension=it.get("use_extension", False))
                if ok:
                    record_published_post(post_id=None, share_link=None, title=draft["title"],
                                          source_url=draft.get("source_url", ""), had_cover_image=bool(images))
                note = f"{label}: {note}"
        except Exception as exc:
            log.exception("publishing draft %s failed", draft.get("id"))
            ok, note = False, f"{label}: error {exc}"
        all_ok = all_ok and ok
        it["done"] = bool(ok)               # the caller saves the draft: a retry only redoes what failed
        notes.append(note)
    if draft.get("call"):                   # a trade call went out: remember it so TP/SL/daily updates can follow
        reached = [{"account": it["account"], "label": it.get("label", f"acc{it['account']}"), "link": it.get("link")}
                   for it in draft["items"] if it.get("done")]
        try:
            signal_tracker.register({**draft["call"], "id": draft["id"]}, reached)
        except Exception:
            log.exception("could not track call of draft %s", draft.get("id"))
    return all_ok, "; ".join(notes)


def run_signal_updates(cfg: ContentSettings, telegram=None) -> str:
    """Scheduled: TP/SL events and the daily round-up for the calls already posted."""
    return signal_tracker.run(cfg, telegram)
