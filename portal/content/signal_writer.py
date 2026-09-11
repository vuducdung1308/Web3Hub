"""Turn a computed TradeSignal into a Binance Square post.

Numbers (entry/TP/SL) are formatted directly from the signal in code — the AI model
only writes the narrative context around them, so it can never mis-state a price.

Vendored from /Users/aaa/Binansquare/src/signal_writer.py — unchanged except the
signal_engine import below, which now comes straight from BOT_ROOT (see
portal/content/pipelines.py, which puts it on sys.path) instead of a sibling module.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import _bot_path  # noqa: F401  (side effect: BOT_ROOT on sys.path)
from .ai_json import generate_json
from .text_utils import ensure_tokens, strip_markdown
from src.signal_engine import ExitEvent, TradeSignal

SIGNAL_SYSTEM_PROMPT = """You are a technical-analysis editor for Binance Square crypto content.
You receive ALREADY-COMPUTED technical signal data (EMA trend, RSI, MACD, ADX) for one coin.

Task: write content that earns a read past the first line, per Binance Square's own creator
formula — "Call the move + Your take + Show your trade": state the trade, then give at least
~50 words of real reasoning so the reader understands the decision in 30 seconds. Posts that
are pure hype/emoji with zero reasoning get scrolled past, and posts whose confident tone
doesn't match the actual modest numbers shown get scrolled past too. Match your tone to the
data: an ordinary, moderate setup should read as ordinary and moderate, not as a huge
opportunity. The "intro" is the 3-second hook — it must state the actual trade immediately,
not build up to it.

Requirements:
- "intro": ONE short sentence stating the trade (direction + coin) up front — plain and
  factual, no hype adjectives, no emoji, no "🚀🔥".
- "reasons": an array of 2-3 sentences, each ONE specific, concrete reason for the setup —
  together with the intro these must total at least ~50 words of real substance (this is
  the "your take" the reader is actually here for, not a number dump). Each stands alone as
  its own numbered-list item. Use ONLY the numbers/facts provided, never invent any other
  figures. In particular: EMA50/EMA200 are trend-average LINES, not the current price — never
  call them "the current price".
- Do NOT state specific Take-profit/Stop-loss numbers anywhere — those are appended by the
  system right after your text as their own block, don't repeat them.
- Write the ENTIRE response in the language specified in the user message below — do not
  default to any other language.
- NO markdown (no **, no *, no # headings, no backticks), no emoji anywhere in intro/reasons.
- Reply with ONLY a JSON object with 3 keys: "title" (short, includes the coin name), "intro"
  (the one sentence above), and "reasons" (the array of 2-3 sentences above)."""


# One functional icon per section/line (like the reference layout) — NOT hype-spam.
# Flip to False for a plain-text version if Square's ranking ever penalises it.
ICONS_ON = True

_ICON = {
    "header": "📊",
    "bias": "🧭",
    "setup": "🎯",
    "confidence": "⭐",
    "levels": "📍",
    "invalidation": "🛑",
    "target": "🎯",
    "indicators": "📊",
    "ema": "📈",
    "adx": "💪",
    "rsi": "⚡",
    "macd": "〰️",
    "atr": "📏",
    "volume": "🔊",
    "caveat": "⚠️",
}


def _ic(key: str) -> str:
    return f"{_ICON[key]} " if ICONS_ON else ""


@dataclass
class SignalPost:
    title: str
    body: str


def _decimals_for(value: float) -> int:
    if value >= 100:
        return 2
    if value >= 1:
        return 4
    return 6


def _format_price(value: float, decimals: int) -> str:
    return f"{value:,.{decimals}f}"


def _format_ratio(value: float) -> str:
    return f"{round(value, 1):g}"  # "2" not "2.0004"; keeps a real "2.5" as "2.5"


def _fmt_small(value: float) -> str:
    """Sign + enough decimals to avoid scientific notation on tiny (cheap-coin) values."""
    a = abs(value)
    if a >= 1:
        return f"{value:+.2f}"
    if a >= 0.01:
        return f"{value:+.4f}"
    if a >= 0.0001:
        return f"{value:+.6f}"
    return f"{value:+.8f}"


def _as_reason_list(raw) -> list[str]:
    """The cheap models sometimes return "reasons" as a single string instead of a
    list — don't iterate it into characters."""
    if isinstance(raw, str):
        raw = [raw]
    return [strip_markdown(r).strip() for r in (raw or []) if str(r).strip()][:3]


def _base_symbol(symbol: str) -> str:
    return symbol[:-4] if symbol.endswith("USDT") else symbol


_LABELS = {
    "vi": {
        "trade_setup_header": "THIẾT LẬP GIAO DỊCH",
        "pair": "Cặp",
        "direction": "Hướng",
        "adx": "ADX(14): {value:.1f} (>=25 = xu hướng đủ mạnh)",
        "entry": "Điểm vào lệnh",
        "tp1": "Chốt lời 1 (R:R {rr}:1)",
        "tp2": "Chốt lời 2 (R:R {rr}:1)",
        "sl": "Cắt lỗ",
        "cta": "Bạn nghĩ sao về setup này? Để lại ý kiến bên dưới.",
        "signal_disclaimer": (
            "Đây là tín hiệu được tạo tự động từ chỉ báo kỹ thuật, không đảm bảo lợi nhuận "
            "và không phải lời khuyên đầu tư. Luôn tự quản lý rủi ro và DYOR."
        ),
        "exit_disclaimer": (
            "Đây là cảnh báo tự động từ chỉ báo kỹ thuật, không đảm bảo lợi nhuận và không "
            "phải lời khuyên đầu tư. Luôn tự quản lý rủi ro và DYOR."
        ),
        "original_entry": "Giá vào lệnh ban đầu",
        "current_price": "Giá hiện tại",
        "rsi_now": "RSI(14) hiện tại",
        "exit_reasons": {
            "tp1_hit": (
                "ĐÃ ĐẠT CHỐT LỜI 1 (TP1)",
                "Gợi ý: có thể chốt một phần lợi nhuận tại đây và dời điểm cắt lỗ về giá vào lệnh "
                "(breakeven) cho phần còn lại, tiếp tục hướng tới Chốt lời 2.",
            ),
            "tp2_hit": (
                "ĐÃ ĐẠT CHỐT LỜI 2 (TP2)",
                "Thiết lập đã hoàn thành mục tiêu lợi nhuận đề ra. Lệnh được coi là đóng hoàn toàn.",
            ),
            "sl_hit": (
                "ĐÃ CHẠM ĐIỂM CẮT LỖ (SL)",
                "Khuyến nghị đóng vị thế tại đây để giới hạn rủi ro theo đúng kế hoạch ban đầu.",
            ),
            "technical_reversal": (
                "TÍN HIỆU KỸ THUẬT ĐẢO CHIỀU",
                "Động lượng đang đảo chiều bất lợi cho vị thế dù chưa chạm SL/TP. Cân nhắc thoát "
                "sớm hoặc siết chặt quản lý rủi ro.",
            ),
        },
    },
    "en": {
        "trade_setup_header": "TRADE SETUP",
        "pair": "Pair",
        "direction": "Direction",
        "adx": "ADX(14): {value:.1f} (>=25 = trend strong enough)",
        "entry": "Entry",
        "tp1": "Take-profit 1 (R:R {rr}:1)",
        "tp2": "Take-profit 2 (R:R {rr}:1)",
        "sl": "Stop-loss",
        "cta": "What's your read on this setup? Drop your take below.",
        "signal_disclaimer": (
            "This signal was generated automatically from technical indicators. It does not "
            "guarantee profit and is not investment advice. Always manage your own risk and DYOR."
        ),
        "exit_disclaimer": (
            "This is an automated alert from technical indicators. It does not guarantee "
            "profit and is not investment advice. Always manage your own risk and DYOR."
        ),
        "original_entry": "Original entry price",
        "current_price": "Current price",
        "rsi_now": "Current RSI(14)",
        "exit_reasons": {
            "tp1_hit": (
                "TAKE-PROFIT 1 (TP1) HIT",
                "Suggestion: consider booking partial profit here and moving your stop-loss to "
                "breakeven (entry price) for the remainder, still targeting TP2.",
            ),
            "tp2_hit": (
                "TAKE-PROFIT 2 (TP2) HIT",
                "The setup has reached its profit target. The position is considered fully closed.",
            ),
            "sl_hit": (
                "STOP-LOSS (SL) HIT",
                "Recommend closing the position here to keep risk in line with the original plan.",
            ),
            "technical_reversal": (
                "TECHNICAL REVERSAL SIGNAL",
                "Momentum is turning against the position even though SL/TP hasn't been hit. "
                "Consider exiting early or tightening risk management.",
            ),
        },
    },
}


def _labels(language: str) -> dict:
    return _LABELS.get(language, _LABELS["vi"])


_TA = {
    "vi": {
        "ta_header": "PHÂN TÍCH KỸ THUẬT",
        "bias": "Thiên hướng",
        "setup": "Kiểu setup",
        "confidence": "Độ tin cậy",
        "setup_names": {
            "long_pullback": "mua theo nhịp điều chỉnh (pullback) trong xu hướng tăng",
            "long_breakout": "mua theo đà tiếp diễn / phá đỉnh",
            "short_pullback": "bán theo nhịp hồi trong xu hướng giảm",
        },
        "levels_header": "MỨC GIÁ CHÍNH",
        "entry": "Điểm vào",
        "invalidation": "Ngưỡng vô hiệu (SL)",
        "invalidation_note": "nến {tf} đóng {dir_word} mức này làm suy yếu kịch bản · cách {dist:.2f}%",
        "below": "dưới",
        "above": "trên",
        "target": "Mục tiêu",
        "ind_header": "CHỈ BÁO",
        "aligned": "xếp lớp",
        "align_long": "tăng",
        "align_short": "giảm",
        "align_mixed": "hỗn hợp",
        "adx_note": "xu hướng đủ mạnh, vùng 25–35",
        "adx_note_weak": "sát mép dưới vùng giao dịch",
        "rsi_word": "RSI(14)",
        "macd_bull": "tăng, trên đường signal",
        "macd_bear": "giảm, dưới đường signal",
        "atr_line": "ATR(14): {pct:.2f}% giá",
        "vol_line": "Khối lượng: {ratio:.2f}x trung bình 20 nến",
        "caveat": "Nến {tf} đóng vượt qua ngưỡng vô hiệu làm suy yếu kịch bản này.",
        "mr_header": "GÓC NHÌN THỊ TRƯỜNG",
        "mr_no_setup": "chưa có — đang theo dõi",
        "mr_bias": {"up-leaning": "nghiêng tăng", "down-leaning": "nghiêng giảm", "mixed": "chưa rõ"},
        "mr_levels_header": "MỨC GIÁ ĐANG THEO DÕI",
        "mr_price": "Giá",
        "mr_resistance": "Kháng cự (đỉnh 20 nến)",
        "mr_support": "Hỗ trợ (đáy 20 nến)",
        "mr_watch_header": "ĐIỀU GÌ SẼ TẠO RA SETUP",
        "mr_caveat": "Không mở vị thế nào ở đây — đây chỉ là góc nhìn về biểu đồ hiện tại.",
        "mr_watch": {
            "range": "ADX {adx:.1f} — thị trường đang đi ngang. Cần vượt 25 (và EMA50 giữ trên EMA200) thì mới tính tới lệnh theo xu hướng.",
            "extended": "ADX {adx:.1f} đã cao — xu hướng có vẻ căng/kéo dài. Nên chờ nó hạ về vùng 25–35 thay vì đuổi giá ở đây.",
            "up_stretched": "Xu hướng tăng, ADX trong vùng, nhưng RSI {rsi:.1f} hơi căng. Một nhịp điều chỉnh đưa RSI về 40–55 mà giá vẫn giữ trên EMA50 sẽ là setup mua theo nhịp.",
            "up_weak": "Xu hướng tăng nhưng RSI {rsi:.1f} còn yếu. RSI hồi lại trên 40 (vẫn dưới 60) kèm giá trên EMA50 sẽ hoàn tất setup mua theo nhịp.",
            "up_ready": "Xu hướng tăng, ADX trong vùng, RSI ở giữa. Đóng nến trên {high} mà RSI vẫn dưới 70 là setup phá đỉnh; nhịp chỉnh về RSI ~40 giữ trên EMA50 là setup mua theo nhịp.",
            "down": "EMA xếp lớp giảm. Hệ thống hiện chỉ giao dịch chiều mua, nên không có setup để chờ ở đây — coin này chỉ mang tính tham khảo bối cảnh.",
            "mixed": "EMA 20/50/200 đan xen — chưa có xu hướng rõ. Chờ chúng xếp lớp một chiều thì mới có gì để giao dịch.",
        },
    },
    "en": {
        "ta_header": "TECHNICAL ANALYSIS",
        "bias": "Bias",
        "setup": "Setup",
        "confidence": "Confidence",
        "setup_names": {
            "long_pullback": "trend pullback / dip-buy continuation",
            "long_breakout": "trend continuation / breakout",
            "short_pullback": "counter-bounce short within a downtrend",
        },
        "levels_header": "KEY LEVELS",
        "entry": "Entry",
        "invalidation": "Invalidation (SL)",
        "invalidation_note": "a {tf} close {dir_word} it weakens the thesis · {dist:.2f}% away",
        "below": "below",
        "above": "above",
        "target": "Target",
        "ind_header": "INDICATORS",
        "aligned": "aligned",
        "align_long": "long",
        "align_short": "short",
        "align_mixed": "mixed",
        "adx_note": "trend strong enough, band 25–35",
        "adx_note_weak": "near the lower edge of the tradeable band",
        "rsi_word": "RSI(14)",
        "macd_bull": "bullish, above signal",
        "macd_bear": "bearish, below signal",
        "atr_line": "ATR(14): {pct:.2f}% of price",
        "vol_line": "Volume: {ratio:.2f}x its 20-candle average",
        "caveat": "A {tf} close beyond the invalidation level weakens this scenario.",
        "mr_header": "MARKET READ",
        "mr_no_setup": "none active — watching",
        "mr_bias": {"up-leaning": "up-leaning", "down-leaning": "down-leaning", "mixed": "mixed"},
        "mr_levels_header": "LEVELS IN PLAY",
        "mr_price": "Price",
        "mr_resistance": "Resistance (20-bar high)",
        "mr_support": "Support (20-bar low)",
        "mr_watch_header": "WHAT WOULD SET UP A TRADE",
        "mr_caveat": "No position is being taken here — this is a read of the current chart.",
        "mr_watch": {
            "range": "ADX at {adx:.1f} — the market is ranging. It needs to clear 25 (with EMA50 holding above EMA200) before any trend entry is on the table.",
            "extended": "ADX at {adx:.1f} is already high — the trend looks extended. Better to wait for it to cool back toward 25–35 than to chase in here.",
            "up_stretched": "Trend is up and ADX is in range, but RSI at {rsi:.1f} is stretched. A pullback that cools RSI to 40–55 while price stays above EMA50 would be a dip-buy setup.",
            "up_weak": "Trend is up but RSI at {rsi:.1f} is soft. It recovering back above 40 (still under 60) with price above EMA50 would complete a pullback-buy setup.",
            "up_ready": "Trend is up, ADX in range, RSI mid-band. A close above {high} with RSI still under 70 is a breakout entry; a dip to RSI ~40 holding above EMA50 is a pullback entry.",
            "down": "EMAs are stacked short. This system only trades longs right now, so there is no setup to wait for here — this coin is flagged for context only.",
            "mixed": "EMA 20/50/200 are tangled — no clean trend yet. Wait for them to stack in one direction before there is anything to trade.",
        },
    },
}


def _ta(language: str) -> dict:
    return _TA.get(language, _TA["en"])


def _align_words(e20: float, e50: float, e200: float, T: dict) -> str:
    if e20 and e50 and e200 and e20 > e50 > e200:
        return T["align_long"]
    if e20 and e50 and e200 and e20 < e50 < e200:
        return T["align_short"]
    return T["align_mixed"]


def _ema_alignment(signal: TradeSignal, T: dict) -> str:
    return _align_words(signal.ema_ultrafast, signal.ema_fast, signal.ema_slow, T)


def _format_analysis_block(signal: TradeSignal, language: str) -> str:
    T = _ta(language)
    d = _decimals_for(signal.entry)
    risk = abs(signal.entry - signal.stop_loss)
    rr1 = abs(signal.take_profit_1 - signal.entry) / risk if risk else 0
    rr2 = abs(signal.take_profit_2 - signal.entry) / risk if risk else 0
    dist_pct = (risk / signal.entry * 100) if signal.entry else 0.0
    is_long = signal.direction == "LONG"
    dir_word = T["below"] if is_long else T["above"]

    macd_desc = T["macd_bull"] if signal.macd_histogram > 0 else T["macd_bear"]
    adx_note = T["adx_note"] if signal.adx_value >= 27 else T["adx_note_weak"]

    levels = (
        f"{_ic('levels')}{T['levels_header']}\n"
        f"{T['entry']}: {_format_price(signal.entry, d)}\n"
        f"{_ic('invalidation')}{T['invalidation']}: {_format_price(signal.stop_loss, d)}  "
        f"({T['invalidation_note'].format(tf=signal.timeframe, dir_word=dir_word, dist=dist_pct)})\n"
        f"{_ic('target')}{T['target']} 1 ({_format_ratio(rr1)}R): {_format_price(signal.take_profit_1, d)}\n"
        f"{_ic('target')}{T['target']} 2 ({_format_ratio(rr2)}R): {_format_price(signal.take_profit_2, d)}"
    )

    e20 = _format_price(signal.ema_ultrafast, d) if signal.ema_ultrafast else "-"
    indicators = (
        f"{_ic('indicators')}{T['ind_header']}\n"
        f"{_ic('ema')}EMA 20/50/200: {e20} / {_format_price(signal.ema_fast, d)} / {_format_price(signal.ema_slow, d)}  "
        f"({T['aligned']} {_ema_alignment(signal, T)})\n"
        f"{_ic('adx')}ADX(14): {signal.adx_value:.1f}  ({adx_note})\n"
        f"{_ic('rsi')}{T['rsi_word']}: {signal.rsi_value:.1f}\n"
        f"{_ic('macd')}MACD histogram: {_fmt_small(signal.macd_histogram)}  ({macd_desc})\n"
        f"{_ic('atr')}{T['atr_line'].format(pct=signal.atr_pct * 100)}\n"
        f"{_ic('volume')}{T['vol_line'].format(ratio=signal.volume_ratio)}"
    )
    return f"{levels}\n\n{indicators}"


_SETUP_DESCRIPTIONS = {
    "vi": {
        "long_pullback": (
            "xu hướng tăng (EMA50 > EMA200)",
            "RSI(14) vừa hồi phục qua vùng 40 sau một nhịp điều chỉnh, chưa vào vùng quá mua — đây là kiểu vào lệnh mua theo nhịp pullback trong xu hướng tăng",
            "MACD vừa cắt lên trên đường signal, xác nhận động lượng tăng quay lại",
        ),
        "long_breakout": (
            "xu hướng tăng (EMA50 > EMA200)",
            "giá vừa phá đỉnh 20-nến gần nhất, RSI(14) đang ở vùng khoẻ (50-70, chưa quá mua) — đây là kiểu vào lệnh theo đà tiếp diễn xu hướng, không chờ pullback",
            "MACD đang dương và nằm trên đường signal, xác nhận động lượng tăng đang chủ động",
        ),
        "short_pullback": (
            "xu hướng giảm (EMA50 < EMA200)",
            "RSI(14) vừa giảm qua vùng 60 sau một nhịp hồi tăng, chưa vào vùng quá bán — đây là kiểu vào lệnh bán theo nhịp hồi trong xu hướng giảm",
            "MACD vừa cắt xuống dưới đường signal, xác nhận động lượng giảm quay lại",
        ),
    },
    "en": {
        "long_pullback": (
            "uptrend (EMA50 > EMA200)",
            "RSI(14) just recovered back above 40 after a pullback, not yet overbought — this is a "
            "dip-buy entry within an established uptrend",
            "MACD just crossed above its signal line, confirming bullish momentum returning",
        ),
        "long_breakout": (
            "uptrend (EMA50 > EMA200)",
            "price just broke the most recent 20-candle high, RSI(14) sits in a healthy zone "
            "(50-70, not overbought) — this is a trend-continuation entry, not waiting for a pullback",
            "MACD is positive and above its signal line, confirming active bullish momentum",
        ),
        "short_pullback": (
            "downtrend (EMA50 < EMA200)",
            "RSI(14) just dropped back below 60 after a relief rally, not yet oversold — this is a "
            "short entry on a bounce within an established downtrend",
            "MACD just crossed below its signal line, confirming bearish momentum returning",
        ),
    },
}


def generate_signal_post(
    signal: TradeSignal,
    provider: str,
    api_key: str,
    model: str,
    language: str = "vi",
) -> SignalPost:
    lang_note = "Viết bằng tiếng Việt." if language == "vi" else "Write in English."
    decimals = _decimals_for(signal.entry)
    trend_desc, rsi_desc, macd_desc = _SETUP_DESCRIPTIONS.get(language, _SETUP_DESCRIPTIONS["vi"])[signal.setup]
    user_prompt = (
        f"{lang_note}\n\n"
        f"Coin: {signal.symbol}\n"
        f"Timeframe: {signal.timeframe}\n"
        f"Signal direction: {signal.direction}\n"
        f"Setup type: {trend_desc}\n"
        f"Current price: {_format_price(signal.entry, decimals)}\n"
        f"EMA50 (trend line, not price): {_format_price(signal.ema_fast, decimals)} | "
        f"EMA200 (trend line, not price): {_format_price(signal.ema_slow, decimals)}\n"
        f"Current RSI(14): {signal.rsi_value:.1f} — {rsi_desc}\n"
        f"MACD: {macd_desc}.\n"
        f"ADX(14): {signal.adx_value:.1f} — measures trend STRENGTH (not direction); "
        f"above 25 means strong enough to trade, below that the market is considered choppy."
    )

    payload = generate_json(provider, SIGNAL_SYSTEM_PROMPT, user_prompt, api_key, model)

    title = strip_markdown(payload["title"]).strip()
    intro = strip_markdown(payload.get("intro", "")).strip()
    reasons = _as_reason_list(payload.get("reasons"))
    numbered_reasons = "\n".join(f"{i + 1}) {r}" for i, r in enumerate(reasons))
    context_body = f"{intro}\n\n{numbered_reasons}" if numbered_reasons else intro

    L = _labels(language)
    T = _ta(language)
    base = _base_symbol(signal.symbol)
    header = (
        f"{_ic('header')}{T['ta_header']} — {base} ({signal.timeframe})\n"
        f"{_ic('bias')}{T['bias']}: {signal.direction}\n"
        f"{_ic('setup')}{T['setup']}: {T['setup_names'].get(signal.setup, signal.setup)}\n"
        f"{_ic('confidence')}{T['confidence']}: {signal.confidence}/100"
    )
    caveat = f"{_ic('caveat')}{T['caveat'].format(tf=signal.timeframe)}"

    body = (
        f"{header}\n\n"
        f"{context_body}\n\n"
        f"{_format_analysis_block(signal, language)}\n\n"
        f"{caveat}\n"
        f"{L['signal_disclaimer']}\n\n"
        f"{L['cta']}"
    )
    body = ensure_tokens(body, [f"${base}"])

    return SignalPost(title=title, body=body)


MARKET_READ_SYSTEM_PROMPT = """You are a technical-analysis editor for Binance Square.
You receive the CURRENT indicator readout for one major coin. There is NO trade setup
right now — your job is an honest read of where the chart stands, not a call to action.

Per Binance Square's creator formula ("break down BTC's price action" is a valid topic):
give at least ~50 words of real judgment so a reader gets the picture in 30 seconds.

Requirements:
- "intro": ONE plain sentence stating the coin and its current lean (e.g. "BTC is
  range-bound on the 1h" / "ETH's 1h trend leans up but momentum is cooling"). No hype,
  no emoji.
- "reasons": 2-3 short standalone sentences on the current picture — what the EMA
  stack, ADX, RSI and MACD are actually saying together, and whether price is near a
  level that matters. Use ONLY the numbers provided. EMA20/50/200 are trend LINES, not
  the price. Do NOT invent an entry, target or stop — there is no trade here.
- Write in the language given below. NO markdown, no emoji.
- Reply with ONLY a JSON object: "title" (short, includes the coin), "intro", "reasons"."""


def _mr_watch_key(snap) -> str:
    if snap.adx < 25:
        return "range"
    if snap.adx >= 35:
        return "extended"
    if snap.bias == "up-leaning":
        if snap.rsi > 60:
            return "up_stretched"
        if snap.rsi < 40:
            return "up_weak"
        return "up_ready"
    if snap.bias == "down-leaning":
        return "down"
    return "mixed"


def generate_market_read_post(
    snap, provider: str, api_key: str, model: str, language: str = "vi"
) -> SignalPost:
    """A 'no trade right now, here's the read' post for a major coin — used as the
    fallback content when no entry signal fired anywhere. `snap` is a
    signal_engine.MarketSnapshot."""
    lang_note = "Viết bằng tiếng Việt." if language == "vi" else "Write in English."
    d = _decimals_for(snap.price)
    T = _ta(language)
    base = _base_symbol(snap.symbol)

    user_prompt = (
        f"{lang_note}\n\n"
        f"Coin: {snap.symbol}\nTimeframe: {snap.timeframe}\n"
        f"Current price: {_format_price(snap.price, d)}\n"
        f"EMA20 / EMA50 / EMA200 (trend lines): {_format_price(snap.ema20, d)} / "
        f"{_format_price(snap.ema50, d)} / {_format_price(snap.ema200, d)} — stacked {snap.bias}\n"
        f"RSI(14): {snap.rsi:.1f}\nADX(14): {snap.adx:.1f} (trend strength; <25 = range, 25-35 = tradeable, >35 = extended)\n"
        f"MACD histogram: {_fmt_small(snap.macd_histogram)}\n"
        f"ATR(14): {snap.atr_pct * 100:.2f}% of price\n"
        f"20-bar high (resistance): {_format_price(snap.recent_high, d)} | "
        f"20-bar low (support): {_format_price(snap.recent_low, d)}\n"
        f"There is NO valid entry setup right now — write a read, not a call."
    )
    payload = generate_json(provider, MARKET_READ_SYSTEM_PROMPT, user_prompt, api_key, model)
    title = strip_markdown(payload["title"]).strip()
    intro = strip_markdown(payload.get("intro", "")).strip()
    reasons = _as_reason_list(payload.get("reasons"))
    numbered = "\n".join(f"{i + 1}) {r}" for i, r in enumerate(reasons))
    context_body = f"{intro}\n\n{numbered}" if numbered else intro

    L = _labels(language)
    header = (
        f"{_ic('header')}{T['mr_header']} — {base} ({snap.timeframe})\n"
        f"{_ic('bias')}{T['bias']}: {T['mr_bias'].get(snap.bias, snap.bias)}\n"
        f"{_ic('setup')}{T['setup']}: {T['mr_no_setup']}"
    )
    levels = (
        f"{_ic('levels')}{T['mr_levels_header']}\n"
        f"{T['mr_price']}: {_format_price(snap.price, d)}\n"
        f"{_ic('target')}{T['mr_resistance']}: {_format_price(snap.recent_high, d)}\n"
        f"{_ic('invalidation')}{T['mr_support']}: {_format_price(snap.recent_low, d)}\n"
        f"{_ic('ema')}EMA50 / EMA200: {_format_price(snap.ema50, d)} / {_format_price(snap.ema200, d)}"
    )
    e20 = _format_price(snap.ema20, d) if snap.ema20 else "-"
    macd_desc = T["macd_bull"] if snap.macd_histogram > 0 else T["macd_bear"]
    if snap.adx < 25:
        adx_note = "below 25 — range, not a trend" if language != "vi" else "dưới 25 — đi ngang, chưa thành xu hướng"
    elif snap.adx >= 35:
        adx_note = "above 35 — trend may be extended" if language != "vi" else "trên 35 — xu hướng có thể đã căng"
    else:
        adx_note = T["adx_note"]
    indicators = (
        f"{_ic('indicators')}{T['ind_header']}\n"
        f"{_ic('ema')}EMA 20/50/200: {e20} / {_format_price(snap.ema50, d)} / {_format_price(snap.ema200, d)}  "
        f"({T['aligned']} {_align_words(snap.ema20, snap.ema50, snap.ema200, T)})\n"
        f"{_ic('adx')}ADX(14): {snap.adx:.1f}  ({adx_note})\n"
        f"{_ic('rsi')}{T['rsi_word']}: {snap.rsi:.1f}\n"
        f"{_ic('macd')}MACD histogram: {_fmt_small(snap.macd_histogram)}  ({macd_desc})\n"
        f"{_ic('atr')}{T['atr_line'].format(pct=snap.atr_pct * 100)}\n"
        f"{_ic('volume')}{T['vol_line'].format(ratio=snap.volume_ratio)}"
    )
    mr_disclaimer = (
        "Phân tích kỹ thuật tự động, không phải tín hiệu và không phải lời khuyên đầu tư. Hãy tự nghiên cứu." if language == "vi"
        else "Automated technical read, not a signal and not investment advice. Do your own research."
    )
    watch = (
        f"{_ic('rsi')}{T['mr_watch_header']}\n"
        + T["mr_watch"][_mr_watch_key(snap)].format(adx=snap.adx, rsi=snap.rsi, high=_format_price(snap.recent_high, d))
    )
    body = (
        f"{header}\n\n{context_body}\n\n{levels}\n\n{indicators}\n\n{watch}\n\n"
        f"{_ic('caveat')}{T['mr_caveat']}\n{mr_disclaimer}\n\n{L['cta']}"
    )
    body = ensure_tokens(body, [f"${base}"])
    return SignalPost(title=title, body=body)


def format_exit_alert_post(exit_event: ExitEvent, position: dict, language: str = "vi") -> SignalPost:
    """Deterministic, no AI call — this reports a factual event (a price level was
    crossed, or momentum reversed), not something that benefits from creative writing,
    and needs to be fast/reliable/cheap since it's time-sensitive."""
    L = _labels(language)
    decimals = _decimals_for(position["entry"])
    headline, advice = L["exit_reasons"][exit_event.reason]
    base = _base_symbol(exit_event.symbol)

    body = (
        f"{headline} — {exit_event.symbol} ({exit_event.direction})\n\n"
        f"{L['original_entry']}: {_format_price(position['entry'], decimals)}\n"
        f"{L['current_price']}: {_format_price(exit_event.price, decimals)}\n"
        f"{L['rsi_now']}: {exit_event.rsi_value:.1f}\n\n"
        f"{advice}\n\n"
        f"{L['exit_disclaimer']}\n\n"
        f"${base}"
    )
    title = f"{exit_event.symbol}: {headline}"
    return SignalPost(title=title, body=body)
