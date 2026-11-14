# Web3Hub

One repo for my web3 / crypto tools, managed from one portal.

Each tool lives in `modules/<id>/` and describes itself in `module.json`
(id, name, kind, run command, outputs). The portal reads these files and shows
one card per module.

| Module | Kind | What it does |
|---|---|---|
| `portal` | service | Signals, auto-trade, Square auto-posting, Telegram alerts (FastAPI) |
| `follow` | extension | Chrome side-panel: follow / unfollow on X and Binance Square |
| `smf` | job | Kaito Smart Followers crawl → Excel |

**Running copy:** the live portal still runs from `~/Portal_Crypto_trade_assisstance` (LaunchAgent).
`modules/portal` is a code copy — never start it with the live `.env` while the original runs,
or posts and trades will be duplicated.
NFT contracts are intentionally NOT part of this repo.
