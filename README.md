# Web3Hub

One repo for my web3 / crypto tools, managed from one portal.

**Setup from scratch (Vietnamese): [SETUP.md](SETUP.md).**

Each tool lives in `modules/<id>/` and describes itself in `module.json`
(id, name, kind, run command, outputs). The portal reads these files and shows
one card per module at `http://127.0.0.1:8777/hub`.

| Module | Kind | What it does |
|---|---|---|
| `portal` | service | Signals, scorecard, auto-trade, Square auto-posting, Telegram bot (FastAPI, port 8777) |
| `content` | tool | Card for the portal's `/content` page (Square auto-post settings) |
| `smf` | tool | Kaito Smart Followers scan → Excel, and follow runs on X (Chrome extension + `/smf`) |
| `follow` | extension | Chrome side panel: follow / unfollow / comment on X and Binance Square |

**This folder is the live install.** The LaunchAgent `com.binance-agent-os.signal-portal`
runs `modules/portal` from here, and its `data/` is the live data. Never start a second
copy of the portal with the same `.env`, or posts and trades will be duplicated.
NFT contracts are intentionally NOT part of this repo.
