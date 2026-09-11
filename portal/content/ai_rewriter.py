"""Rewrite raw news items into original Binance Square posts using an LLM
(OpenAI or Gemini — see src/ai_json.py)."""

from __future__ import annotations

from dataclasses import dataclass

from .ai_json import generate_json
from .coin_tags import extract_cashtags
from .news_fetcher import NewsItem
from .text_utils import ensure_tokens, strip_markdown

REWRITE_SYSTEM_PROMPT = """Bạn là biên tập viên nội dung crypto cho Binance Square.
Nhiệm vụ: viết LẠI hoàn toàn tin tức được cung cấp bằng văn phong riêng, không sao chép \
nguyên văn câu chữ từ nguồn gốc (tránh đạo văn / vi phạm bản quyền — Square coi bài đăng \
trùng lặp/copy-paste tin là spam, bị giảm reach về 0).

Theo đúng công thức chính thức của Binance Square cho nội dung tin tức/sự kiện: \
"Sự kiện là gì + Nhận định của bạn + (Gợi ý giao dịch nếu phù hợp)". Phần "nhận định" là \
điều khiến người đọc dừng lại và nhớ tới bạn — không phải việc tóm tắt lại sự kiện.

Yêu cầu:
- Viết TOÀN BỘ nội dung (title, body, mọi thứ) bằng đúng ngôn ngữ được chỉ định trong \
  tin nhắn người dùng bên dưới — không mặc định dùng ngôn ngữ khác.
- Giữ đúng sự kiện, số liệu, tên dự án/coin như tin gốc. Không bịa thêm số liệu.
- Câu/đoạn ĐẦU TIÊN phải nêu thẳng sự kiện, đủ sức hút để giữ chân người đọc trong 3 giây \
  đầu — không mào đầu vòng vo.
- Sau đó, bắt buộc có một đoạn NHẬN ĐỊNH/PHÂN TÍCH TÁC ĐỘNG dài tối thiểu ~50 từ: sự kiện \
  này có ý nghĩa gì, tại sao nó quan trọng, có thể ảnh hưởng thế nào tới (các) đồng coin/thị \
  trường liên quan. Đây là phân tích khách quan dựa trên chính sự kiện được cung cấp — \
  KHÔNG được bịa ra hành động giao dịch cá nhân không có thật (không viết "tôi đã mua/bán/vào \
  lệnh...", không giả vờ đang nắm giữ hay vừa giao dịch coin nào) — chỉ nhận định về Ý NGHĨA \
  của sự kiện, không phải một vị thế thật.
- Văn phong ngắn gọn, dễ hiểu, hấp dẫn nhà đầu tư crypto. KHÔNG spam emoji, KHÔNG dùng từ \
  giật gân kiểu "BREAKING"/"KHẨN CẤP".
- Nếu tin liên quan đến (các) đồng coin/token cụ thể, chèn $CASHTAG tương ứng (vd $BTC, \
  $ETH) một cách tự nhiên trong bài — đúng cú pháp: dấu $ liền ký hiệu viết hoa, không \
  khoảng trắng ở giữa. Không bịa cashtag cho coin không liên quan tới tin.
- Không đưa ra lời khuyên đầu tư. Luôn kết thúc bằng một dòng miễn trừ trách nhiệm ngắn \
  (nêu rõ đây không phải lời khuyên đầu tư), viết bằng ĐÚNG ngôn ngữ được yêu cầu bên dưới \
  — không viết cố định bằng tiếng Việt nếu bài yêu cầu ngôn ngữ khác.
- KHÔNG dùng bất kỳ cú pháp markdown nào (không **in đậm**, không *in nghiêng*, không \
  `code`, không heading #). Binance Square hiển thị bài dạng plain text nên các ký tự đó \
  sẽ hiện nguyên văn. Muốn nhấn mạnh thì viết in hoa hoặc xuống dòng, không dùng ký hiệu.
- Trả lời DUY NHẤT một JSON object với 3 khoá:
  "title" (ngắn gọn, tối đa ~80 ký tự, có tính hút người đọc),
  "body" (nội dung bài viết — sự kiện rồi tới nhận định, có thể nhiều đoạn, dùng \\n để \
  xuống dòng),
  "image_prompt" (mô tả BẰNG TIẾNG ANH cho một ảnh cover minh hoạ chủ đề bài viết, phong \
  cách digital art / editorial illustration, KHÔNG chứa chữ/số trong ảnh, KHÔNG vẽ logo \
  hay thương hiệu thật (Binance, biểu tượng Bitcoin/Ethereum chính thức...), KHÔNG vẽ \
  khuôn mặt người có thật)."""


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

    cashtags = extract_cashtags(f"{item.title} {item.summary}")
    body = ensure_tokens(body, cashtags)

    return RewrittenPost(
        title=title,
        body=body,
        source_url=item.url,
        image_prompt=payload.get("image_prompt", "").strip(),
    )
