# Auto-content pipelines (news / hot movers (+ trending topics) / signals-auto → Binance Square)

Three pipelines that write and publish posts to Binance Square on a timer, consolidated
into this repo from the standalone `/Users/aaa/Binansquare` scripts
(`main_news.py` + `scheduler.py`, `main_hot_movers.py` + `scheduler_hot_movers.py`,
`main_signals_auto.py` + `scheduler_signals_auto.py`) — same logic, same prompts, now
one process (the portal's own), one `.env`, one set of logs.

`hot_movers` is really two content sources sharing one schedule per account: on every
tick it first tries a **trending-topics** post (new, no Binansquare equivalent — see
below) and only falls back to the classic Top gainers/losers post when there's no fresh,
crypto-relevant trending hashtag left to cover.

Off by default. Nothing posts, no LLM is called, until you set `CONTENT_ENABLED=1`.

## What each pipeline does

| Pipeline | Cadence | Source | Writer | Image |
|---|---|---|---|---|
| **news** | `NEWS_INTERVAL_HOURS` (default 2h) | Binance's own announcements (listings/delistings, no key) + CryptoPanic (needs a key) + RSS (CoinDesk/Cointelegraph/Decrypt) | LLM rewrite, never copy-pastes the source | AI cover image |
| **hot_movers** — trending-topic attempt | `HOT_MOVERS_INTERVAL_HOURS` (default 4h, acc1) / `HOT_MOVERS_2_INTERVAL_HOURS` (default 6h, acc2) | Binance Square's own trending-hashtag list (`portal/content/trending_hashtags.py`'s no-key `hashtag/hot-list` call) | LLM decides per-hashtag whether it's actually crypto-relevant (the trending list also carries unrelated macro/political tags) — skips it if not, else writes an original take on the topic | AI cover image |
| **hot_movers** — fallback | same tick, only when the trending attempt above found nothing usable | Binance's real 24h ticker — top gainers/losers above a volume floor | LLM writes a short "call the move" intro; the gainer/loser numbers themselves are deterministic, not AI-generated | AI cover image |
| **signals_auto** | `SIGNALS_AUTO_INTERVAL_MINUTES` (default 60m — the scheduled scan is throttled to this cadence, but a real entry signal on the portal's own watchlist still posts instantly regardless, see below) | Scans the biggest current movers + a majors fallback list with the **same `signal_engine.compute_entry_signal`** the rest of the portal uses; posts ONLY when a real LONG/SHORT entry qualifies — the no-trade "market read" filler is disabled (paused at the user's request 2026-09-12: too much low-value posting volume) | LLM writes only a <=2-line reason naming the specific indicator(s) behind the call — every price (Entry/SL/TP) is formatted from the signal in code, the model can never mis-state one | Rendered candlestick chart (matplotlib/mplfinance), not AI-generated |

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
separate key from that other account's own Creator Center) to give it two kinds of
content, independent of the primary account:

- **signals_auto is mirrored** — every post (both trigger paths) goes to both accounts
  (`_post_to_square`, called once per configured key; a failure on one never blocks
  the other, each is logged/notified on its own).
- **hot_movers runs on its OWN schedule** — `HOT_MOVERS_2_INTERVAL_HOURS` (default 6h,
  independent of the primary account's `HOT_MOVERS_INTERVAL_HOURS` = 4h). Same
  trending-topic-first / gainers-losers-fallback behavior as the primary account
  (`run_hot_movers_acc2`, its own `_hot_movers_acc2_loop` in poller.py) — not a mirror
  of the primary account's post, since the two intervals drift apart and each tries its
  own trending candidate. Toggle with `CONTENT_HOT_MOVERS_2_ENABLED` (default on once
  the key is set).

news is never sent to the second account. Both second-account pipelines always post
through the API (no Chrome-extension card — that path is tied to whichever account is
logged into the local Chrome, the primary one) and have their own separate
100-posts/day quota. Leave `BINANCE_SQUARE_OPENAPI_KEY_2` blank for the original
single-account behavior.

**How the trending-topic attempt works.** Binance Square auto-generates a "hot hashtag"
list on its own website (e.g. `#BitcoinGoldenCrossConfirms`, `#CPIWatch`) — a live
signal for what's actually getting engagement on Square right now, no article behind
it, just the phrase + engagement stats. `trending_hashtags.fetch_trending_topics()`
pulls that list from the public (no-key) endpoint the site itself calls;
`trending_topics_writer.py` feeds each hashtag (plus a word-split reading of it, e.g.
"Bitcoin Golden Cross Confirms") to the LLM, which must first decide whether it's
actually about crypto markets at all — the trending list also mixes in tags with
nothing to do with crypto (foreign politics, non-crypto company news). Not-relevant
topics are skipped (and marked seen, so they aren't re-evaluated every run while still
trending) rather than forced into a post; `run_hot_movers`/`run_hot_movers_acc2` then
try the next trending candidate, and only fall back to the classic Top gainers/losers
post once every scanned candidate is either not relevant or already posted today.
Relevant topics get an original short take, in the same "event + take" formula as
news, with the literal hashtag kept in the body so Square's backend parses it as a
real `#topic` tag.

Dedupe is by hashtag text (`TRENDING_TOPICS_DEDUPE_HOURS`, default 24h) in ONE shared
file (`trending_topics_posted.json`) across BOTH accounts — once either account posts
about a hashtag, neither will cover it again until the window passes, so acc1 and acc2
never write near-duplicate posts about the same trending topic.

This is separate from `pick_relevant_hashtags()` (also in `trending_hashtags.py`),
which all three pipelines use to *tag* an already-written post with a matching
trending hashtag when one exists — that one never writes new content, it only adds a
hashtag line if the post already mentions that hashtag's coin/topic.

**news also tags one rotating "hot coin".** `_with_hot_coin_tag()` (`pipelines.py`)
appends a `$CASHTAG` for one of the current top-24h gainers (`fetch_hot_movers()`,
same data as the hot_movers pipeline) to every news post — regardless of whether the
article is actually about that coin, purely for reach/discovery (same idea as the
hashtag tagging above). Which gainer gets picked rotates on every call
(`state.next_rotation_index("news_hot_coin", ...)`, persisted in
`data/content/rotation_state.json` so it keeps advancing across restarts) so
consecutive news posts don't all tag the same top mover. Skipped if the post already
carries 2 of its own cashtags (`MAX_NEWS_CASHTAGS`), to stay under Square's informally
observed cashtag-spam limit — see `hot_movers_writer.py`'s own note on this.

**Illustrative PnL card, acc1 only.** `portal/content/pnl_card.py`'s `generate_pnl_card()`
renders a "position card" matching the user's OWN real Binance app share card exactly:
black background with a large stylized diamond watermark (not a photo — the earlier
photo-hero design was replaced once the user provided their actual reference card),
plain circular avatar (their real photo if `PNL_CARD_PHOTO_PATH` is set, else initials
on a yellow circle), name/timestamp, `{SYMBOL} {Perpetual/Vĩnh cửu}`, side/leverage, one
big ROI% (no dollar amount — the real reference only shows %), entry/mark price row,
and a footer with the referral code and an optional QR code (`PNL_CARD_QR_URL`). Labels
follow `CONTENT_LANGUAGE` (`vi`: Mua/Bán/Vĩnh cửu/Giá vào lệnh/Giá đánh dấu/Mã giới
thiệu, with Vietnamese comma-decimal number formatting; `en`: Long/Short/Perpetual/
Entry Price/Mark Price/Referral Code).

`_finalize_and_post` appends it as a SECOND image after the technical chart, acc1 only,
whenever `PNL_CARD_ENABLED=1` and a referral code + display name are configured (photo
and QR are optional) — off by default. The price move (and therefore the ROI%) is
**simulated** — a random ±1.5% off the actual recommended entry price, not a real
filled order, since most signals are AI-generated analysis rather than a trade the
account actually opened. Because of that, the rendered image always carries a large,
high-contrast "MÔ PHỎNG MINH HOẠ — KHÔNG PHẢI VỊ THẾ THẬT" / "SIMULATED — NOT A REAL
POSITION" banner — this is mandatory, not a cosmetic option, so the card can never be
mistaken for a genuine Binance app screenshot. `PNL_CARD_LEVERAGE`/`PNL_CARD_MARGIN_USDT`
set the (also illustrative) position size used to convert the price move into an ROI%.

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
**Paused 2026-09-12: the "market read" no-trade filler.** `run_signals_auto` used to
fall back to a compact ~10-line "market read" post (`generate_market_read_post` +
`generate_market_chart`, Price/Resistance/Support instead of Entry/SL/TP) whenever no
entry qualified that pass, so a quiet scan still posted something. At the user's
request this fallback is now disabled — when `best is None`, the function just
returns a "nothing to post" status and posts nothing. The scan itself still runs on
its full schedule (so a real entry is still caught promptly), and the instant
watchlist-triggered path (`post_signal_now`, below) was never affected — it only ever
posts real entries, never had a market-read variant. `generate_market_read_post` /
`generate_market_chart` / `signal_engine.market_snapshot` are untouched in their own
modules (not deleted) so this is a one-line revert in `run_signals_auto`
(`portal/content/pipelines.py`) if the fallback is wanted back later.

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
   'signals_auto']  (dry_run=True, ...)` and each pipeline's first pass fires a short
   time after startup (staggered so they don't collide). With `CONTENT_DRY_RUN=1`
   nothing is posted — the log line for each pass starts with `[DRY RUN]` and shows the
   title it would have posted (prefixed `trending ...` when it's the trending-topic
   attempt, otherwise the gainers/losers fallback).
3. Once a dry-run pass looks right for all three, set `CONTENT_DRY_RUN=0` and restart —
   this is the only switch that makes any of this post for real.

Each pipeline can also be switched off individually without touching the others:
`CONTENT_NEWS_ENABLED`, `CONTENT_HOT_MOVERS_ENABLED`, `CONTENT_SIGNALS_AUTO_ENABLED`
(all default `true` once `CONTENT_ENABLED=1`). There's no separate switch for the
trending-topic attempt — it's part of `hot_movers` (skip it by leaving
`TRENDING_TOPICS_TEXT_PROVIDER`'s key unset, which makes it silently fall through to
the gainers/losers post every time).

## Where things live

- Code: `portal/content/` — vendored modules keep their original names
  (`news_fetcher.py`, `ai_rewriter.py`, `hot_movers.py`, `hot_movers_writer.py`,
  `signal_writer.py`, `chart_generator.py`, `image_generator.py`, `binance_square_client.py`,
  `square_extension_bridge.py`, `coin_tags.py`, `text_utils.py`, `watermark.py`,
  `cost_tracker.py`, `state.py`, `ai_json.py`), plus two new ones for the trending-topic
  attempt (`trending_hashtags.py`, `trending_topics_writer.py`); `pipelines.py` has the
  three `run_*()` entry points (`_try_trending_topic()` is the shared helper
  `run_hot_movers`/`run_hot_movers_acc2` each call first); `settings.py` loads
  `ContentSettings` from `.env`; `runtime_config.py` layers the values saved from the
  portal's `/content` page (`data/content/config.json`) on top. `signal_writer.py` /
  `chart_generator.py` use the portal's own `portal/engine` — the exact same engine
  the rest of the portal uses for signals.
- Scheduling: three more `asyncio` loops in `portal/poller.py` (`_news_loop`,
  `_hot_movers_loop`, `_signals_auto_loop`), next to the existing price/signal/auto
  loops — no separate process, no APScheduler, no extra LaunchAgent.
- Data: `data/content/` — `posted_urls.json` (news dedup), `published_posts.json`
  (permanent history of everything posted), `signals_auto_posted.json` (per-symbol
  dedupe for signals_auto), `trending_topics_posted.json` (per-hashtag dedupe for the
  trending-topic attempt, shared by both accounts), `image_costs.json` (rough per-image
  cost estimate), `images/` (generated cover/chart PNGs). All gitignored.

## Config reference (in addition to `PORTAL_*`/`TRADE_*`)

| Var | Default | Meaning |
|---|---|---|
| `CONTENT_ENABLED` | `false` | Master switch for all three loops. |
| `CONTENT_DRY_RUN` | `true` | Generate + log, never actually post. Flip to `false` only after reviewing a dry-run pass. |
| `CONTENT_NEWS_ENABLED` / `CONTENT_HOT_MOVERS_ENABLED` / `CONTENT_SIGNALS_AUTO_ENABLED` | `true` | Per-pipeline switch (the trending-topic attempt is part of `hot_movers`, no separate switch). |
| `CONTENT_LANGUAGE` | `en` | Post language (also used for the signals-auto TA post). |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` | *(none)* | Whichever a pipeline's `*_TEXT_PROVIDER` needs. |
| `BINANCE_SQUARE_OPENAPI_KEY` | *(none)* | Required unless `CONTENT_DRY_RUN=1`. Get one at the Square Creator Center — posting-only, can't touch account assets or trading. |
| `BINANCE_SQUARE_OPENAPI_KEY_2` | *(none)* | Optional second account: mirrors signals_auto posts, plus its own hot_movers schedule below. Not news. Own key, own 100-posts/day quota. |
| `CONTENT_HOT_MOVERS_2_ENABLED` / `HOT_MOVERS_2_INTERVAL_HOURS` | `true` / `6` | Second account's own Top gainers/losers schedule, independent of the primary account's `HOT_MOVERS_INTERVAL_HOURS`. Only starts if `BINANCE_SQUARE_OPENAPI_KEY_2` is also set. |
| `CRYPTOPANIC_API_KEY` | *(none)* | Optional extra news source; RSS + Binance announcements work without it. |
| `SQUARE_EXTENSION_ENABLED` | `false` | Prefer the Chrome-extension posting path (news/hot_movers only) for a real coin card. |
| `GENERATE_IMAGES` / `IMAGE_PROVIDER` | `true` / `pollinations` | `pollinations` is free; `openai`/`gemini` need their own key + cost money per image (see `data/content/image_costs.json`). |
| `WATERMARK_TEXT` | *(none)* | Stamped on generated cover images. |
| `CONTENT_APPROVAL_REQUIRED` | `true` | Every post a pipeline writes (scheduled or commanded) is sent to your Telegram as a draft with Post / Reject buttons and only reaches Square after you approve. If Telegram is unavailable nothing is posted. Drafts expire (signals after 1 h, the rest after 12 h) and a pipeline does not write a new draft while its previous one is still waiting. Dry run bypasses it (nothing is published anyway). Switchable at /content. |
| `TELEGRAM_CONTROL_ENABLED` | `true` | The portal long-polls the bot in `TELEGRAM_BOT_TOKEN` and obeys only the chat in `TELEGRAM_CHAT_ID`. Needs the bot to be the only reader of its updates (no webhook, no other process calling getUpdates). |
| `CONTENT_IMAGE_STYLE` | `cartoon` | `cartoon`: hand-drawn infographic per post — a headline banner, characters acting out the topic and a few short callouts (for hot movers, the real tickers and % from the data). The writers return a structured brief (`HEADLINE` / `SCENE` / `LABELS`) and `portal/content/image_style.py` turns it into the final prompt. Needs a model that can spell: `gemini-3.1-flash-image` (~$0.07/image) or `gemini-3-pro-image` (~$0.13, best lettering); `gpt-image-1` also works. Pollinations cannot spell, so it only gets the scene without lettering. `plain` = the old single-scene picture. |
| `CONTENT_IMAGE_MASCOT` | *(none)* | Optional recurring character added to every cartoon, e.g. `a small green frog in a Bitcoin shirt`. |
| `NEWS_INTERVAL_HOURS`, `NEWS_POSTS_PER_RUN`, `NEWS_TEXT_PROVIDER`, `NEWS_TEXT_MODEL` | `2`, `1`, `gemini`, `gemini-2.5-flash-lite` | News pipeline. |
| `HOT_MOVERS_INTERVAL_HOURS`, `HOT_MOVERS_TOP_N`, `HOT_MOVERS_MIN_VOLUME_USD`, `HOT_MOVERS_TEXT_PROVIDER`, `HOT_MOVERS_TEXT_MODEL` | `4`, `5`, `5000000`, `gemini`, `gemini-2.5-flash-lite` | Hot-movers pipeline's own schedule (acc1) and gainers/losers-fallback text/model — also the cadence for the trending-topic attempt tried first each tick. |
| `TRENDING_TOPICS_SCAN_LIMIT`, `TRENDING_TOPICS_DEDUPE_HOURS`, `TRENDING_TOPICS_TEXT_PROVIDER`, `TRENDING_TOPICS_TEXT_MODEL` | `15`, `24`, `gemini`, `gemini-2.5-flash-lite` | How many of Square's top trending hashtags `run_hot_movers`/`run_hot_movers_acc2` scan each tick, how long (shared across both accounts) before the same hashtag can be tried again, and the writer's model. |
| `SIGNAL_TIMEFRAME`, `SIGNAL_TEXT_PROVIDER`, `SIGNAL_TEXT_MODEL` | `1h`, `gemini`, `gemini-2.5-flash-lite` | Signals-auto text/model. |
| `SIGNALS_AUTO_INTERVAL_MINUTES`, `SIGNALS_AUTO_TOP_N`, `SIGNALS_AUTO_MIN_VOLUME_USD`, `SIGNALS_AUTO_DEDUPE_HOURS`, `SIGNALS_AUTO_MAJORS` | `60`, `15`, `5000000`, `4`, `BTC,ETH,BNB,SOL,XRP,DOGE,ADA,TRX,LINK,AVAX` | Signals-auto scan universe + dedupe. Mirrored to both accounts on this ONE shared schedule (unlike hot_movers, there's no separate acc2 interval for signals_auto). |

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


## Changing settings from the portal (`/content`)

Every pipeline can be switched on/off and tuned at `http://127.0.0.1:8777/content`:
master switch, dry run, per-pipeline enable + interval + sizes, trending topics, the
mirror to account 2, the PnL card, text/image providers. Values are saved to
`data/content/config.json` and override `.env`; the poller re-reads them every ~15 s,
so no restart is needed. A pipeline that is turned on and is overdue runs on the next
tick. API keys stay in `.env` and are never shown. "reset" next to a field removes the
override. Writes are limited to localhost and need the `X-Hub-Action: content-config`
header.


## Telegram: approvals and remote commands

`portal/telegram_control.py` (started with the portal) turns the Telegram bot into an inbox and a remote.

**Drafts.** With `CONTENT_APPROVAL_REQUIRED` on, a finished post (text + image/chart) arrives in Telegram as a draft:
✅ Đăng publishes it to the account(s) it was written for, ❌ Bỏ discards it. Reply to the draft message with new
text to edit it first. Drafts live in `data/content/drafts/`; a double tap publishes once, and a retry after a partial
failure only redoes the account that failed.

**Commands** (each one asks for a ✅ Xác nhận button first; `/status`, `/drafts`, `/help` are read-only):

| Command | Does |
|---|---|
| `/post` | the hot-movers pipeline for acc1: a post on a trending Square hashtag, or top gainers/losers if none fits |
| `/post acc2` | same for account 2 |
| `/post #Hashtag [acc2]` | a post about exactly that hashtag (the writer may still refuse a non-crypto one) |
| `/post news`, `/post signals` | the news / signals pipelines now |
| `/scan @handle [depth 1-3] [max=30] [pace=slow] [ratio=40]` | scan the Kaito Top Smart Followers of an X account (plain `/scan` asks for the handle). The hub marks the job `pending_start`; the Chrome extension (>= 1.6.0) picks it up on its 30 s alarm. When it ends the bot sends the result summary and the scan's Excel file. |
| `/excel` | sends the master Excel of every saved scan (with the follow-status columns) |
| `/follow [count] [ratio]`, `/follow all [count]`, `/follow @handle [count]` | queue one follow run on X: SMFs with ratio < `ratio`, every SMF in the master Excel, or the accounts `@handle` follows (count 1–100; values are saved as the new defaults, plain `/follow` reuses them). The extension (>= 1.7.0) picks it up like a scan and the bot reports the result |
| `/smf_stop` (alias `/follow_stop`) | stop the running scan and/or follow run |
| `/pause`, `/resume` | the master Auto-posting switch |
| `/edit` (or ✏️ under a draft) | edit a draft's text: type the new text, or ask the AI to revise it ("shorter", "add a risk warning"); ↩ Hoàn tác undoes the last change |
| `/image` (or 🖼 Đổi ảnh under a draft) | change a draft's picture: 🔄 redraw from the same idea, 🎨 redraw on your request ("add a whale", "change the title to …" — the AI revises the image brief first), 📤 send your own picture (replaces), ➕ add one, 🗑 remove. Just sending a picture also attaches it to the pending draft (or asks which draft when several wait; reply to a draft to target it). ↩ Hoàn tác restores the previous picture and brief too. |
| `/status`, `/drafts`, `/help` | state of the pipelines / re-send waiting drafts / the list |

Security: updates from any chat other than `TELEGRAM_CHAT_ID` are ignored. A commanded run still goes through the
approval gate, so `/post` -> Xác nhận -> draft -> Đăng is two taps on purpose.

## Trade-call follow-ups (TP / SL / daily)

Every signal post you approve is saved in `data/content/tracked_calls.json` (entry, SL, TP1, TP2, which account(s) it went to).
A scheduled run (`signal_updates`, every 15 min) replays the 5-minute candles against those levels and drafts a post when:

- TP1 is hit (take partial profit, SL moves to entry), TP2 is hit (call closed), the stop is hit, price returns to entry after TP1
  (breakeven), or a call has hit nothing for 7 days (closed as expired);
- once a day (`SIGNAL_UPDATE_HOUR`, default 09:00) for a round-up of every open call (price, % vs entry, SL, TP1/TP2).

All numbers come from code, no AI. The drafts go to Telegram first like every other post (kind `update` / `daily`, expire after 3h / 10h).
Env: `CONTENT_SIGNAL_UPDATES_ENABLED`, `SIGNAL_UPDATES_INTERVAL_MINUTES`, `SIGNAL_UPDATE_HOUR`; also editable on the /content page.
Telegram: `/calls` lists the open calls, `/update` drafts a round-up now. A stop is assumed to hit before a target when one candle spans both.
