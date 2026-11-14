# Web3Hub

One repo for my web3 / crypto tools, managed from one portal.

Each tool lives in `modules/<id>/` and describes itself in `module.json`
(id, name, kind, run command, outputs). The portal reads these files and shows
one card per module.

| Module | Kind | What it does |
|---|---|---|
| `smf` | job | Kaito Smart Followers crawl → Excel |

Planned: `portal` (signals / auto-trade / Square posting), `follow` (Chrome extension).
NFT contracts are intentionally NOT part of this repo.
