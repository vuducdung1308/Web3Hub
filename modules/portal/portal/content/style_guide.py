"""House style for every AI-written Binance Square post.

The guide itself lives in prompts/square_style.md (edit that file, not this one) and is
spliced into each writer's system prompt:

  * full_guide()  -> free-form posts (news rewrite, trending topic): all sections,
                     including "## 3." where the model picks post type A–E.
  * core_guide()  -> fixed-format posts (hot movers intro, signal / market-read reason):
                     every section EXCEPT "## 3.", since the layout and length of those
                     posts are set by the code that wraps them.

Both add a short "how to apply" block: output language follows the user message (the
guide is written for Vietnamese but also applies to English posts), Square renders plain
text (no "##"), the disclaimer is appended by code, and each prompt's technical
requirements (JSON shape, length, parts the system prints) win over the style guide.
"""

from __future__ import annotations

import re
from pathlib import Path

GUIDE_PATH = Path(__file__).resolve().parent / "prompts" / "square_style.md"
EXAMPLES_PATH = Path(__file__).resolve().parent / "prompts" / "square_examples.md"

_SECTION_3 = re.compile(r"^## 3\..*?(?=^## 4\.)", re.MULTILINE | re.DOTALL)

_APPLY_COMMON = """\
## Cách áp dụng hướng dẫn trên
- Ngôn ngữ đầu ra theo đúng yêu cầu trong tin nhắn người dùng. Nếu là tiếng Anh: giữ \
nguyên cấu trúc, giọng văn và mọi quy tắc ở trên, dịch nhãn tiêu đề sang tương đương \
(vd "🚨BREAKING:", "SAD NEWS:") và bỏ qua quy tắc xưng hô riêng của tiếng Việt.
- Từ mơ hồ bị cấm ở phần tin chính, áp dụng cho cả tiếng Anh: "could", "may", "might", \
"potentially", "remains to be seen", "time will tell", "continues to evolve", \
"market dynamics", "a combination of factors", "investors are closely watching". Mỗi \
câu phải mang một thông tin hoặc một con số; câu độn không có thông tin thì bỏ.
- Binance Square hiển thị plain text: không dùng "##" hay bất kỳ ký hiệu markdown nào. \
Tiêu đề mục (nếu có) viết thành một dòng riêng.
- Không tự viết disclaimer: hệ thống tự thêm một dòng ngắn ở cuối bài.
- Trung thực: không bịa hành động giao dịch hay vị thế có thật ("tôi đã mua", "tôi chưa \
bán", "tôi đang giữ"...). Quan điểm cá nhân thì được, vị thế giả thì không.
- Khi hướng dẫn văn phong mâu thuẫn với YÊU CẦU KỸ THUẬT của prompt này (định dạng JSON, \
độ dài, các phần do hệ thống tự in), làm theo yêu cầu kỹ thuật."""

_APPLY_FIXED = """
- Bài này có format cố định do hệ thống dựng: bạn chỉ viết phần được giao. Không chọn \
dạng bài, không thêm tiêu đề, câu hỏi hay hashtag vào phần đó trừ khi yêu cầu kỹ thuật \
cho phép; chỉ áp dụng ngôn ngữ, giọng văn và quy tắc số liệu ở trên."""

_HEADER = "=== HƯỚNG DẪN VĂN PHONG BÀI ĐĂNG BINANCE SQUARE ===\n\n"
_FOOTER = "\n=== HẾT HƯỚNG DẪN VĂN PHONG ==="


def _raw() -> str:
    return GUIDE_PATH.read_text(encoding="utf-8").strip()


def _examples() -> str:
    return EXAMPLES_PATH.read_text(encoding="utf-8").strip()


def full_guide() -> str:
    """Free-form posts also get prompts/square_examples.md: small models (flash-lite)
    follow a worked example far better than a list of rules."""
    return _HEADER + _raw() + "\n\n" + _APPLY_COMMON + "\n\n" + _examples() + _FOOTER


def core_guide() -> str:
    core = _SECTION_3.sub("", _raw()).strip()
    return _HEADER + core + "\n\n" + _APPLY_COMMON + _APPLY_FIXED + _FOOTER
