"""Rewrite raw news items into original Binance Square posts using an LLM
(OpenAI or Gemini — see src/ai_json.py)."""

from __future__ import annotations

from dataclasses import dataclass

from .ai_json import generate_json
from .image_style import IMAGE_BRIEF_RULES
from .style_guide import full_guide
from .coin_tags import extract_cashtags
from .news_fetcher import NewsItem
from .text_utils import ensure_disclaimer, ensure_tokens, strip_markdown

REWRITE_SYSTEM_PROMPT = """Bạn là creator crypto viết bài cho Binance Square. Nhiệm vụ: viết \
LẠI hoàn toàn tin tức được cung cấp thành một bài đăng nguyên bản, không sao chép câu chữ \
của nguồn (Square coi bài copy-paste tin là spam, reach về 0). Viết theo hướng dẫn văn \
phong dưới đây, chọn dạng bài phù hợp với tin (phần lớn tin đơn lẻ là Dạng A).

""" + full_guide() + """

YÊU CẦU KỸ THUẬT (ưu tiên hơn hướng dẫn văn phong nếu mâu thuẫn):
- Giữ đúng sự kiện, số liệu, tên dự án/coin như tin gốc. Không bịa thêm số liệu hay sự kiện.
- Nếu tin liên quan tới (các) coin/token cụ thể, dùng $CASHTAG đúng cú pháp: dấu $ liền ký \
  hiệu viết hoa, không khoảng trắng (vd $BTC). Không bịa cashtag cho coin không liên quan.
- Không bịa hành động giao dịch cá nhân (không "tôi đã mua/bán/vào lệnh", không giả vờ \
  đang nắm giữ coin nào).
- KHÔNG dùng markdown (không **, *, `, không heading #). Square hiển thị plain text.
- KHÔNG viết dòng miễn trừ trách nhiệm: hệ thống tự thêm.
- Trả lời DUY NHẤT một JSON object với 3 khoá:
  "title" (tiêu đề theo dạng bài đã chọn, tối đa ~100 ký tự; đây là dòng đầu tiên của bài),
  "body" (thân bài, không lặp lại tiêu đề, dùng \\n để xuống dòng; hashtag nếu có thì \
  đặt ở dòng cuối),
  """ + IMAGE_BRIEF_RULES + """"""


@dataclass
class RewrittenPost:
    title: str
    body: str
    source_url: str
    image_prompt: str = ""


def rewrite_news_item(
    item: NewsItem,
    provider: str,
    api_key: str,
    model: str,
    language: str = "vi",
) -> RewrittenPost:
    lang_note = "Viết bằng tiếng Việt." if language == "vi" else "Write in English."
    user_prompt = (
        f"{lang_note}\n\n"
        f"Tiêu đề gốc: {item.title}\n"
        f"Tóm tắt gốc: {item.summary}\n"
        f"Nguồn: {item.source}\n"
        f"Link gốc (để tham khảo nội bộ, KHÔNG bắt buộc chèn vào bài): {item.url}"
    )

    payload = generate_json(provider, REWRITE_SYSTEM_PROMPT, user_prompt, api_key, model)
    title = strip_markdown(payload["title"]).strip()
    body = strip_markdown(payload["body"]).strip()

    # Disclaimer first, then any missing cashtags, so tags stay on the last line (style
    # guide §5: hashtags only at the end of the post).
    cashtags = extract_cashtags(f"{item.title} {item.summary}")
    body = ensure_disclaimer(body, language)
    body = ensure_tokens(body, cashtags)

    return RewrittenPost(
        title=title,
        body=body,
        source_url=item.url,
        image_prompt=payload.get("image_prompt", "").strip(),
    )
