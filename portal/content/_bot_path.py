"""Import-only side effect: put BOT_ROOT on sys.path so `import src.*` (signal_engine,
price_data, indicators — the bot's own modules) resolves from inside portal/content/,
same as portal/bot_bridge.py does for the rest of the portal.

`import portal.bot_bridge` would do this too, but that module also imports several
`src.*` names at MODULE level and would run bot_bridge's own optional order_flow /
backtest imports as a side effect — this file does only the sys.path insert, nothing
else, so content modules can pull in exactly what they need from `src` themselves.
"""

from __future__ import annotations

import sys

from ..settings import load_portal_settings

_bot_root = str(load_portal_settings().bot_root)
if _bot_root not in sys.path:
    sys.path.insert(0, _bot_root)
