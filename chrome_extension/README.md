# Binansquare Coin Card Poster (Chrome extension)

Local-only bridge so the background posting pipelines (`main_news.py`,
`main_hot_movers.py`) can post through the real Binance Square **web composer**
(the only place a RichTextCoinInfoCard — the price/sparkline widget — can be
attached; the official API only accepts plain text). Runs inside your actual,
already-logged-in Chrome, not a separate automated browser, since Binance's
bot-detection blocks tools like Playwright outright.

## What it does

- Polls `http://127.0.0.1:8765` every ~30s. That server only runs for the ~90s a
  pipeline is actively trying to post — the rest of the time this request just
  fails silently (normal, not an error).
- When a job is waiting, opens a **background** tab (doesn't steal focus) on your
  Binance Square profile, types the post, attaches the coin card if requested,
  submits, and reports success/failure back to the same local server.
- Never talks to anything except `127.0.0.1:8765` and `binance.com`.

## One-time setup

1. Open `chrome://extensions` in Chrome.
2. Turn on **Developer mode** (top-right toggle).
3. Click **Load unpacked**, select this folder (`chrome_extension/`).
4. Make sure you're logged into Binance Square in that same Chrome profile.

That's it — no further action needed. Leave Chrome running for the pipelines to
be able to use this path; if Chrome is closed or the extension is disabled, the
pipelines just fall back to posting without a card (see
`src/square_extension_bridge.py`).

## Updating the code

Whenever `background.js` changes, go back to `chrome://extensions` and click the
reload icon on this extension's card to pick up the new version.

## Security note

This extension only executes DOM actions on `binance.com` tabs it opens itself,
and only in response to a job explicitly created by your own local pipeline
(`127.0.0.1:8765`, not reachable from outside your machine). It never reads or
sends your password — you're already logged in; it reuses that session the same
way any browser tab you open yourself would.
