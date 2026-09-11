# Auto-content pipelines (news / hot movers / signals-auto → Binance Square)

Three pipelines that write and publish posts to Binance Square on a timer, consolidated
into this repo from the standalone `/Users/aaa/Binansquare` scripts
(`main_news.py` + `scheduler.py`, `main_hot_movers.py` + `scheduler_hot_movers.py`,
`main_signals_auto.py` + `scheduler_signals_auto.py`) — same logic, same prompts, now
one process (the portal's own), one `.env`, one set of logs.

Off by default. Nothing posts, no LLM is called, until you set `CONTENT_ENABLED=1`.

## What each pipeline does

| Pipeline | Cadence | Source | Writer | Image |
|---|---|---|---|---|
| **news** | `NEWS_INTERVAL_HOURS` (default 2h) | Binance's own announcements (listings/delistings, no key) + CryptoPanic (needs a key) + RSS (CoinDesk/Cointelegraph/Decrypt) | LLM rewrite, never copy-pastes the source | AI cover image |
| **hot_movers** | `HOT_MOVERS_INTERVAL_HOURS` (default 4h) | Binance's real 24h ticker — top gainers/losers above a volume floor | LLM writes a short "call the move" intro; the gainer/loser numbers themselves are deterministic, not AI-generated | AI cover image |
| **signals_auto** | `SIGNALS_AUTO_INTERVAL_MINUTES` (default 30m) | Scans the biggest current movers + a majors fallback list with the **same `signal_engine.compute_entry_signal`** the rest of the portal uses; posts the highest-confidence entry, or a compact "market read" on the most actionable major if nothing qualifies | LLM writes only a <=2-line reason for either post kind — every price (entry/SL/TP, or price/resistance/support) is formatted from the signal in code, the model can never mis-state one | Rendered candlestick chart (matplotlib/mplfinance), not AI-generated |

All three publish through the **Binance Square Creator OpenAPI** (`BINANCE_SQUARE_OPENAPI_KEY`,
100 posts/day cap). If `SQUARE_EXTENSION_ENABLED=1` and the Chrome extension in
`chrome_extension/` is loaded in your real Chrome (already logged in to Square), news and
hot_movers prefer posting through it instead — it attaches a real price/sparkline card the
API can't. signals_auto only ever posts through the API (its own chart image is the visual).

**signals_auto has a second, event-driven trigger.** In addition to its own 30-min scan of
the biggest movers, a fresh entry signal on the *portal's own watchlist* (the same fixed
coin list Telegram/trading watch — `portal/poller.py`'s signal loop) posts to Square
immediately, without waiting for the next scheduled pass (`portal/content/pipelines.py`
`post_signal_now`, fired from `_process_symbol`). Both triggers share one dedupe file keyed
by symbol (`SIGNALS_AUTO_DEDUPE_HOURS`), so the same coin never posts twice within that
window regardless of which one found it first.

**Optional second Binance Square account.** Set `BINANCE_SQUARE_OPENAPI_KEY_2` (a
separate key from that other account's own Creator Center) to mirror every signals_auto
post (both trigger paths) to it as well. news/hot_movers are NOT mirrored — they stay on
the primary account only. The two
accounts post independently (`portal/content/pipelines.py` `_post_to_square`): a failure
on one never blocks the other, each is logged/notified on its own, and the second
account has its own separate 100-posts/day quota. Leave it blank for the original
single-account behavior. There's no second Chrome-extension login path — signals_auto
always posts through the API for both accounts.

Text format for an entry-signal post (`generate_signal_post`) — compact, since the attached
chart already shows RSI/ADX/MACD/ATR/Volume/confidence:
```
📈 BIG LONG NOW - VETUSDT
📍 KEY LEVELS
Entry: 0.008336
🛑 SL: 0.008002
🎯 TP1: 0.009005
🎯 TP2: 0.009339

<=2-line AI reason (names the specific indicator(s) behind the call)

<disclaimer>

$VET
```
`generate_market_read_post` (the no-trade fallback when nothing qualifies) uses the same
compact grammar — Price/Resistance/Support instead of Entry/SL/TP (there is no trade),
~10 lines total, same `generate_market_chart` chart image as before:
```
🧭 MARKET READ - SOLUSDT
📍 LEVELS
Price: 99.3100
🎯 Resistance: 101.9500
🛑 Support: 98.5000

<=2-line AI reason (states the bias/lean + one concrete indicator reading)

<disclaimer>

$SOL
```

## Turning it on

1. In `.env`:
   ```bash
   CONTENT_ENABLED=1
   CONTENT_DRY_RUN=1        # keep this while you review — see below
   OPENAI_API_KEY=...       # or leave blank if every *_TEXT_PROVIDER below is gemini
   GEMINI_API_KEY=...
   BINANCE_SQUARE_OPENAPI_KEY=...   # https://www.binance.com/square/creator-center/home
   CRYPTOPANIC_API_KEY=             # optional
   ```
2. Restart. The log prints `Auto-content -> Binance Square: ENABLED ['news', 'hot_movers',
   'signals_auto']  (dry_run=True, ...)` and each pipeline's first pass fires a short time
   after startup (staggered 20s/40s/60s so they don't collide). With `CONTENT_DRY_RUN=1`
   nothing is posted — the log line for each pass starts with `[DRY RUN]` and shows the
   title it would have posted.
3. Once a dry-run pass looks right for all three, set `CONTENT_DRY_RUN=0` and restart —
   this is the only switch that makes any of this post for real.

Each pipeline can also be switched off individually without touching the others:
`CONTENT_NEWS_ENABLED`, `CONTENT_HOT_MOVERS_ENABLED`, `CONTENT_SIGNALS_AUTO_ENABLED`
(all default `true` once `CONTENT_ENABLED=1`).

## Where things live

- Code: `portal/content/` — vendored modules keep their original names
  (`news_fetcher.py`, `ai_rewriter.py`, `hot_movers.py`, `hot_movers_writer.py`,
  `signal_writer.py`, `chart_generator.py`, `image_generator.py`, `binance_square_client.py`,
  `square_extension_bridge.py`, `coin_tags.py`, `text_utils.py`, `watermark.py`,
  `cost_tracker.py`, `state.py`, `ai_json.py`); `pipelines.py` has the three `run_*()`
  entry points; `settings.py` loads `ContentSettings` from `.env`; `_bot_path.py` puts
  `BOT_ROOT` on `sys.path` so `signal_writer.py`/`chart_generator.py` can import the bot's
  own `src.signal_engine` / `src.price_data` / `src.indicators` — the exact same engine
  the rest of the portal already uses for signals.
- Scheduling: three more `asyncio` loops in `portal/poller.py` (`_news_loop`,
  `_hot_movers_loop`, `_signals_auto_loop`), next to the existing price/signal/auto loops
  — no separate process, no APScheduler, no extra LaunchAgent.
- Data: `data/content/` — `posted_urls.json` (news dedup), `published_posts.json`
  (permanent history of everything posted), `signals_auto_posted.json` (per-symbol
  dedupe for signals_auto), `image_costs.json` (rough per-image cost estimate),
  `images/` (generated cover/chart PNGs). All gitignored.

## Config reference (in addition to `PORTAL_*`/`TRADE_*`)

| Var | Default | Meaning |
|---|---|---|
| `CONTENT_ENABLED` | `false` | Master switch for all three loops. |
| `CONTENT_DRY_RUN` | `true` | Generate + log, never actually post. Flip to `false` only after reviewing a dry-run pass. |
| `CONTENT_NEWS_ENABLED` / `CONTENT_HOT_MOVERS_ENABLED` / `CONTENT_SIGNALS_AUTO_ENABLED` | `true` | Per-pipeline switch. |
| `CONTENT_LANGUAGE` | `en` | Post language (also used for the signals-auto TA post). |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` | *(none)* | Whichever a pipeline's `*_TEXT_PROVIDER` needs. |
| `BINANCE_SQUARE_OPENAPI_KEY` | *(none)* | Required unless `CONTENT_DRY_RUN=1`. Get one at the Square Creator Center — posting-only, can't touch account assets or trading. |
| `BINANCE_SQUARE_OPENAPI_KEY_2` | *(none)* | Optional second account, mirrored for signals_auto posts only (not news/hot_movers). Own key, own 100-posts/day quota. |
| `CRYPTOPANIC_API_KEY` | *(none)* | Optional extra news source; RSS + Binance announcements work without it. |
| `SQUARE_EXTENSION_ENABLED` | `false` | Prefer the Chrome-extension posting path (news/hot_movers only) for a real coin card. |
| `GENERATE_IMAGES` / `IMAGE_PROVIDER` | `true` / `pollinations` | `pollinations` is free; `openai`/`gemini` need their own key + cost money per image (see `data/content/image_costs.json`). |
| `WATERMARK_TEXT` | *(none)* | Stamped on generated cover images. |
| `NEWS_INTERVAL_HOURS`, `NEWS_POSTS_PER_RUN`, `NEWS_TEXT_PROVIDER`, `NEWS_TEXT_MODEL` | `2`, `1`, `gemini`, `gemini-2.5-flash-lite` | News pipeline. |
| `HOT_MOVERS_INTERVAL_HOURS`, `HOT_MOVERS_TOP_N`, `HOT_MOVERS_MIN_VOLUME_USD`, `HOT_MOVERS_TEXT_PROVIDER`, `HOT_MOVERS_TEXT_MODEL` | `4`, `5`, `5000000`, `gemini`, `gemini-2.5-flash-lite` | Hot-movers pipeline. |
| `SIGNAL_TIMEFRAME`, `SIGNAL_TEXT_PROVIDER`, `SIGNAL_TEXT_MODEL` | `1h`, `gemini`, `gemini-2.5-flash-lite` | Signals-auto text/model. |
| `SIGNALS_AUTO_INTERVAL_MINUTES`, `SIGNALS_AUTO_TOP_N`, `SIGNALS_AUTO_MIN_VOLUME_USD`, `SIGNALS_AUTO_DEDUPE_HOURS`, `SIGNALS_AUTO_MAJORS` | `30`, `15`, `5000000`, `4`, `BTC,ETH,BNB,SOL,XRP,DOGE,ADA,TRX,LINK,AVAX` | Signals-auto scan universe + dedupe. |

## Migrating from the standalone Binansquare scripts

These three pipelines used to run as five separate `launchctl` agents in
`/Users/aaa/Binansquare` (`com.binansquare.news`, `.hotmovers`, `.signalsauto` posted to
Square; `.signals` and `.watch` still do NOT post to Square — draft-only signals and
Telegram-only exit alerts respectively, and were left running there, untouched).

Once you've confirmed the portal's version posts correctly (a real live pass, not just
dry-run), retire the old ones so nothing posts twice:

```bash
launchctl bootout gui/$(id -u)/com.binansquare.news
launchctl bootout gui/$(id -u)/com.binansquare.hotmovers
launchctl bootout gui/$(id -u)/com.binansquare.signalsauto
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.binansquare.news.plist  # if you ever want it back
```
Remove the three `.plist` files from `~/Library/LaunchAgents/` once you're confident you
won't need to roll back, so they stop reloading on login.

## What this does NOT do

- Does not touch trading, orders, or account balance — `BINANCE_SQUARE_OPENAPI_KEY` can
  only publish posts, per Binance's own docs.
- Does not post anything while `CONTENT_DRY_RUN=1` or `CONTENT_ENABLED=0`.
- Does not replace `main_signals.py` / `watch_positions.py` in Binansquare — those stay
  a separate, human-in-the-loop draft flow and Telegram-only exit watch, unchanged.
