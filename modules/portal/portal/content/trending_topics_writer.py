"""Turn a Binance Square trending hashtag into an original market-context post.

Binance auto-generates these hashtags as camelCase event summaries (e.g.
"#BitcoinGoldenCrossConfirms") with no article body behind them — the LLM gets the
raw phrase plus a word-split reading of it and Binance's own trending stats, and
writes a short original take. The trending list also mixes in topics with nothing to
do with crypto (foreign politics, non-crypto company news, ...) — the model must flag
those as not relevant so the pipeline skips them instead of posting off-topic content
on a crypto account.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .ai_json import generate_json
from .image_style import IMAGE_BRIEF_RULES
from .coin_tags import extract_cashtags
from .style_guide import full_guide
from .text_utils import ensure_disclaimer, ensure_tokens, strip_markdown

TRENDING_TOPIC_SYSTEM_PROMPT = """Bạn là biên tập viên nội dung crypto cho Binance Square.

Bạn được cung cấp MỘT hashtag đang thịnh hành ngay trên chính Binance Square (do hệ \
thống Binance tự động tạo ra để tóm tắt một sự kiện thị trường thành cụm từ liền, kèm \
số liệu tương tác thật của hashtag đó) — không phải một bài báo, chỉ có cụm từ + số liệu.

BƯỚC 1 — Đánh giá mức độ liên quan: chỉ trả "relevant": true khi hashtag này nói \
TRỰC TIẾP về một trong các chủ đề sau — (a) giá/biến động của một coin/token cụ thể, \
(b) hoạt động on-chain, sàn giao dịch crypto, DeFi, NFT, (c) ETF/quỹ crypto, (d) quy \
định/pháp lý áp dụng riêng cho crypto, hoặc (e) một chỉ số/sự kiện vĩ mô (CPI, lãi \
suất Fed, việc làm...) MÀ bản thân hashtag đã đóng khung là đang được theo dõi vì tác \
động tới thị trường crypto (không phải bạn tự suy luận thêm).

Trả "relevant": false cho MỌI thứ khác — kể cả khi nghe có vẻ liên quan tới "thị \
trường"/"tài chính" nói chung. Cụ thể luôn false với: tin chính trị/địa chính trị (kể \
cả khi có thể ảnh hưởng tâm lý thị trường), IPO/cổ phiếu của một công ty không phải \
sàn/dự án crypto (kể cả công ty công nghệ, chip, AI...), tin doanh nghiệp/hàng tiêu \
dùng không phải crypto, thể thao, giải trí. Ví dụ: hashtag về một công ty chip được \
Tencent hậu thuẫn chuẩn bị niêm yết cổ phiếu (IPO) → false, dù đó là "tin thị trường" — \
nó không nói gì về coin/blockchain/sàn crypto cả.

Nếu không chắc chắn hashtag có thực sự nói về crypto hay không, LUÔN chọn \
"relevant": false — thà bỏ lỡ một chủ đề còn hơn viết bài lạc đề trên một tài khoản \
chuyên về crypto. Khi relevant=false, để "title"/"body"/"image_prompt" là chuỗi rỗng \
— KHÔNG cố viết bài cho chủ đề không liên quan.

BƯỚC 2 — Nếu liên quan tới crypto: viết một bài NGUYÊN BẢN (không chỉ diễn giải lại \
hashtag thành câu) theo hướng dẫn văn phong dưới đây, chọn dạng bài phù hợp với chủ đề \
(thường là Dạng A).

""" + full_guide() + """

YÊU CẦU KỸ THUẬT khi relevant=true (ưu tiên hơn hướng dẫn văn phong nếu mâu thuẫn):
- Không bịa thêm số liệu/sự kiện ngoài những gì được cung cấp. Số liệu duy nhất bạn có \
  là số bài và lượt xem của hashtag. Nếu không đủ chi tiết, viết ngắn ở mức khái quát \
  (xu hướng/tâm lý thị trường) thay vì bịa chi tiết cụ thể.
- Nếu chủ đề liên quan tới (các) đồng coin cụ thể, HOẶC một cổ phiếu được giao dịch dạng \
  token hóa trên Binance (vd Apple, Tesla, Nvidia, Coinbase...), dùng $CASHTAG tương ứng \
  (vd $BTC, $AAPL) — không bịa cashtag cho coin/cổ phiếu không liên quan.
- Không bịa hành động giao dịch cá nhân hay vị thế đang giữ.
- KHÔNG dùng markdown (không **, *, `, không heading #).
- KHÔNG viết dòng miễn trừ trách nhiệm: hệ thống tự thêm.
- Trả lời DUY NHẤT một JSON object với 4 khoá:
  "relevant" (boolean),
  "title" (tiêu đề theo dạng bài, tối đa ~100 ký tự — rỗng nếu relevant=false),
  "body" (thân bài, không lặp lại tiêu đề, dùng \\n để xuống dòng; hashtag nếu có thì \
  đặt ở dòng cuối — rỗng nếu relevant=false),
  """ + IMAGE_BRIEF_RULES + """
  Leave image_prompt empty when relevant=false."""


@dataclass
class TrendingTopicPost:
    relevant: bool
    title: str = ""
    body: str = ""
    image_prompt: str = ""


def _split_camel(phrase: str) -> str:
    """"BitcoinGoldenCrossConfirms" -> "Bitcoin Golden Cross Confirms" (best-effort —
    only used as a reading aid for the LLM, the raw hashtag is passed alongside it)."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", phrase)
    s = re.sub(r"(?<=[A-Za-z])(?=[0-9])", " ", s)
    s = re.sub(r"(?<=[0-9])(?=[A-Za-z])", " ", s)
    return s


def generate_trending_topic_post(
    hashtag: str,
    stats: dict,
    provider: str,
    api_key: str,
    model: str,
    language: str = "vi",
    include_stocks: bool = False,
    fallback_cashtags: list[str] | None = None,
) -> TrendingTopicPost:
    lang_note = "Viết bằng tiếng Việt." if language == "vi" else "Write in English."
    readable = _split_camel(hashtag.lstrip("#"))
    user_prompt = (
        f"{lang_note}\n\n"
        f"Hashtag đang thịnh hành trên Binance Square: {hashtag}\n"
        f"Đọc thành cụm từ: {readable}\n"
        f"Tổng số bài dùng tag này: {stats.get('contentCount', '?')} "
        f"(7 ngày gần đây: {stats.get('contentCount7days', '?')})\n"
        f"Tổng lượt xem: {stats.get('viewCount', '?')}"
    )

    payload = generate_json(provider, TRENDING_TOPIC_SYSTEM_PROMPT, user_prompt, api_key, model)
    if not payload.get("relevant"):
        return TrendingTopicPost(relevant=False)

    title = strip_markdown(payload.get("title", "")).strip()
    body = strip_markdown(payload.get("body", "")).strip()
    if not title or not body:
        return TrendingTopicPost(relevant=False)

    # The hashtag itself must appear verbatim so Binance's own backend parses it as a
    # real #topic tag (per Binance's Square Post skill docs — see coin_tags.py).
    cashtags = extract_cashtags(f"{hashtag} {readable} {body}", include_stocks=include_stocks)
    if fallback_cashtags:
        # Square renders each $CASHTAG as a clickable coin chip (live price -> trade page),
        # but one buried mid-sentence is easy to miss — so always close the post with a
        # dedicated tag line: relevant tags first, any tag the model wrote itself next,
        # else the broad-market fallback.
        tags = cashtags or [t.upper() for t in re.findall(r"\$[A-Za-z]{2,10}\b", body)]
        tags = list(dict.fromkeys(tags))[:2] or list(fallback_cashtags)
        body = re.sub(rf"\s*{re.escape(hashtag)}\s*$", "", body).rstrip()
        body = ensure_disclaimer(body, language)
        return TrendingTopicPost(
            relevant=True, title=title, body=f"{body}\n\n{hashtag} {' '.join(tags)}",
            image_prompt=strip_markdown(payload.get("image_prompt", "")).strip(),
        )
    body = ensure_disclaimer(body, language)
    body = ensure_tokens(body, [hashtag] + cashtags)

    return TrendingTopicPost(
        relevant=True, title=title, body=body,
        image_prompt=strip_markdown(payload.get("image_prompt", "")).strip(),
    )
