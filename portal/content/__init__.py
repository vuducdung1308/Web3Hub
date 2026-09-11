"""Auto-content pipelines that post to Binance Square: news rewrites, hot-movers
recaps, and auto technical-analysis signal posts.

Consolidated here from the standalone /Users/aaa/Binansquare scripts (main_news.py,
main_hot_movers.py, main_signals_auto.py + their scheduler_*.py) so everything the
portal posts publicly lives in one repo, one process, one .env. Vendored modules keep
their original names and structure; only import paths and a few data-file locations
were adjusted (see each file's docstring/comments for what changed).

Entry points: portal.content.pipelines.run_news / run_hot_movers / run_signals_auto.
Scheduling lives in portal.poller (three more asyncio loops next to the existing
price/signal/auto loops), gated by ContentSettings.enabled.
"""
