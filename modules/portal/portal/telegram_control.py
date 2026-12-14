"""Telegram remote control + approval inbox for the portal.

Long-polls the bot (no public URL or webhook needed — the portal runs on a local machine) and
only ever listens to the one chat in TELEGRAM_CHAT_ID; every other chat is ignored.

  * Every post a pipeline writes arrives here as a DRAFT (text + images) with Post / Reject
    buttons; nothing reaches Square until it is approved (see content/approval.py).
    Replying to a draft message with new text edits the draft.
  * Commands do things on request — each one asks for a confirmation button first:
        /post [#hashtag] [acc2] | news | signals   write a post (drafted for approval)
        /follow [all|@handle] [count] [ratio], /follow_stop  the follow run (all = whole SMF Excel; @handle = that
                                                   user's Following list; values saved as defaults)
        /pause, /resume                            master switch of the auto pipelines
    Read-only: /status, /drafts, /help.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import requests

from .content import approval
from .content.state import DATA_DIR

log = logging.getLogger("portal.telegram")

_API = "https://api.telegram.org/bot{token}/{method}"
POLL_SECONDS = 25
STALE_COMMAND_SECONDS = 180      # a command typed while the portal was down is not run when it comes back
CONFIRM_TTL = 300

COMMANDS = [
    ("post", "Viết bài (nháp để duyệt): /post [#hashtag] [acc2] | news | signals"),
    ("edit", "Sửa bài nháp: nội dung, AI sửa, thay/thêm/bỏ ảnh"),
    ("image", "Đổi ảnh của bản nháp: vẽ lại, vẽ theo yêu cầu, hoặc gửi ảnh của bạn"),
    ("scan", "Quét SMF của một tài khoản X: /scan @handle [độ sâu] [max=N] [pace=...] [ratio=N]"),
    ("excel", "Gửi file Excel tổng của tất cả SMF đã quét"),
    ("follow", "Follow: /follow 30 1.5 (ratio), /follow all 50 (cả Excel), /follow @handle 20 (following của handle)"),
    ("smf_stop", "Dừng lượt quét hoặc follow SMF đang chạy"),
    ("status", "Trạng thái các pipeline, nháp, follow"),
    ("drafts", "Gửi lại các bản nháp đang chờ duyệt"),
    ("pause", "Tắt công tắc tổng Auto-posting"),
    ("resume", "Bật lại công tắc tổng Auto-posting"),
    ("menu", "Hiện bàn phím nút"),
    ("help", "Danh sách lệnh"),
]

# Persistent button keyboard under the message box. A tap sends the button's text as a normal message,
# so each label maps to a command (or to the hashtag prompt).
MENU = [
    ["📝 Đăng bài", "🏷 Bài theo hashtag"],
    ["🖼 Đổi ảnh", "✏️ Sửa bài"],
    ["📋 Bản nháp", "📊 Trạng thái"],
    ["🔍 Quét SMF", "👥 Follow SMF"],
    ["📑 Excel SMF", "⏹ Dừng SMF"],
    ["📌 Lệnh đang theo dõi", "🔔 Cập nhật ngay"],
    ["⏸ Tạm dừng", "▶️ Bật lại"],
]
UPLOAD_DIR = DATA_DIR / "images"
PHOTO_DEBOUNCE = 3.0           # an album arrives as several updates: wait until they all are in
PHOTO_WAIT = 300           # how long a photo that could belong to several drafts waits for you to pick one
MENU_COMMANDS = {
    "📝 Đăng bài": "/post", "✏️ Sửa bài": "/edit", "🖼 Đổi ảnh": "/image", "👥 Follow SMF": "/follow", "⏹ Dừng SMF": "/smf_stop", "🔍 Quét SMF": "/scan", "📑 Excel SMF": "/excel",
    "📌 Lệnh đang theo dõi": "/calls", "🔔 Cập nhật ngay": "/update", "📊 Trạng thái": "/status", "📋 Bản nháp": "/drafts", "⏸ Tạm dừng": "/pause", "▶️ Bật lại": "/resume",
}
EDIT_WAIT = 600

BRIEF_SYSTEM_PROMPT = (
    "You revise the brief of a cartoon-infographic cover image for a crypto social post. The brief has three parts: "
    'HEADLINE: "<3-6 words>", SCENE: <what the cartoon characters do>, LABELS: up to 3 short quoted callouts. Apply the '
    "owner's change request (it may be in any language) and return the complete revised brief in the same three-part "
    'format as ONLY a JSON object {"brief": "<revised brief>"}. Keep the HEADLINE and LABELS in the language they are '
    "already in unless the request asks otherwise. At most 3 labels, each at most 4 words. Never invent numbers or "
    "prices; no real people's faces, no real company logos.")

EDIT_SYSTEM_PROMPT = (
    "You edit a Binance Square post for its owner. Apply the owner's instruction to the post and reply with ONLY a "
    'JSON object {"text": "<the complete revised post>"}. The instruction may be written in any language: that does NOT change the post\'s language. '
    "Write the revised post in the SAME language as the original post, and only switch language when the instruction "
    "explicitly asks for a translation. Keep every #hashtag and $CASHTAG unless the instruction removes them, and keep a short "
    "not-financial-advice line. No markdown (no **, no *, no # headings, no backticks). Never invent numbers, prices or "
    "facts that are not in the original post or the instruction.")
HASHTAG_BUTTON = "🏷 Bài theo hashtag"
IMAGE_MIME_PREFIX = "image/"
HASHTAG_WAIT = 120

HELP = """Lệnh (mọi lệnh làm thay đổi gì đều hỏi xác nhận trước):

/post — pipeline tự viết bài về hashtag đang hot trên Square (không có thì top tăng/giảm), tài khoản 1
/post acc2 — như trên, tài khoản 2
/post #Hashtag [acc2] — viết bài về đúng hashtag bạn chọn
/post news — bài tin tức
/post signals — quét tín hiệu giao dịch
/image — đổi ảnh của bản nháp: vẽ lại bằng AI, vẽ theo yêu cầu của bạn, hoặc gửi ảnh bạn tự tạo
/edit — sửa bản nháp: tự gõ lại hoặc nhờ AI sửa theo yêu cầu ("ngắn hơn", "thêm cảnh báo rủi ro"...)
/scan @handle [độ sâu 1-3] [max=30] [pace=slow] [ratio=40] — quét Kaito Top Smart Followers của một tài khoản X (xong gửi file Excel). Chỉ gõ /scan thì bot hỏi handle.
/excel — gửi file Excel tổng của mọi SMF đã quét
/follow [số người] [ratio] — chạy 1 lượt follow SMF có ratio thấp, vd /follow 30 1.5
/follow all [số người] — follow cả file Excel SMF (mọi ratio), vd /follow all 50
/follow @handle [số người] — follow những người mà @handle đang follow, vd /follow @nbaluong4101992 20
(bỏ trống = dùng giá trị đã lưu; giá trị mới được lưu làm mặc định)
/smf_stop (hoặc /follow_stop) — dừng lượt quét hoặc follow đang chạy
/calls — các lệnh tín hiệu đã đăng và đang được theo dõi (giá, SL, TP)
/update — viết ngay bài cập nhật giá/SL/TP của các lệnh đang mở (bản nháp gửi về đây để duyệt). Bot cũng tự gửi bản nháp khi lệnh chạm TP1/TP2/SL, và một bản cập nhật mỗi ngày.
/pause, /resume — tắt/bật Auto-posting
/status — trạng thái
/drafts — gửi lại các bản nháp chờ duyệt

Bài viết nào cũng gửi về đây dưới dạng bản nháp (kèm ảnh): bấm ✅ Đăng để đăng lên Square, ❌ Bỏ để huỷ. Đổi ảnh: bấm 🖼 Đổi ảnh dưới bản nháp (vẽ lại / vẽ theo yêu cầu / gửi ảnh của bạn), hoặc cứ gửi ảnh vào chat — ảnh sẽ gắn vào bản nháp đang chờ.
Muốn sửa: bấm ✏️ Sửa dưới bản nháp (hoặc nút ✏️ Sửa bài), hoặc trả lời (reply) tin nháp bằng nội dung mới."""


class TelegramError(RuntimeError):
    def __init__(self, status: int, description: str) -> None:
        super().__init__(f"telegram {status}: {description}")
        self.status = status


class TelegramControl:
    def __init__(self, token: str, chat_id: str, poller: Any) -> None:
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.poller = poller
        self._offset: Optional[int] = None
        self._confirms: Dict[str, Dict[str, Any]] = {}
        self._tasks: set = set()
        self._run_lock = asyncio.Lock()
        self._follow_watch: Optional[Dict[str, Any]] = None
        self._scan_watch: Optional[Dict[str, Any]] = None
        self._await_scan = 0.0         # until when the next plain message is taken as the scan target
        self._task: Optional[asyncio.Task] = None
        self._warned_chats: set = set()
        self._await_tag = 0.0          # until when the next plain message is taken as a hashtag
        self._photos: Dict[str, Any] = {"paths": [], "caption": "", "reply_to": None, "acc2": False}   # incoming album buffer
        self._photo_task: Optional[asyncio.Task] = None
        self._drawing: set = set()      # draft ids whose image is being redrawn
        self._photo_wait: Optional[Dict[str, Any]] = None   # photo(s) received while several drafts wait: pick which one
        self._edit: Optional[Dict[str, Any]] = None   # {"id", "mode": "manual"|"ai", "expires"}: the next plain message edits that draft

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    # ------------------------------------------------------------------ raw API (blocking)
    def _call(self, method: str, *, http_timeout: int = 15, files: Optional[dict] = None, **params: Any) -> Any:
        url = _API.format(token=self.token, method=method)
        try:
            if files:
                data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()}
                r = requests.post(url, data=data, files=files, timeout=http_timeout)
            else:
                r = requests.post(url, json=params, timeout=http_timeout)
        except requests.RequestException as exc:
            raise TelegramError(0, str(exc)) from exc
        try:
            body = r.json()
        except ValueError:
            raise TelegramError(r.status_code, r.text[:120])
        if not body.get("ok"):
            raise TelegramError(r.status_code, str(body.get("description", ""))[:200])
        return body["result"]

    def send(self, text: str, markup: Optional[list] = None, reply_to: Optional[int] = None,
             keyboard: bool = False) -> int:
        params: Dict[str, Any] = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if markup:
            params["reply_markup"] = {"inline_keyboard": markup}
        elif keyboard:
            params["reply_markup"] = {"keyboard": [[{"text": b} for b in row] for row in MENU],
                                      "resize_keyboard": True, "is_persistent": True}
        if reply_to:
            params["reply_to_message_id"] = reply_to
        return self._call("sendMessage", **params)["message_id"]

    def edit(self, message_id: int, text: str, markup: Optional[list] = None) -> None:
        params: Dict[str, Any] = {"chat_id": self.chat_id, "message_id": message_id, "text": text[:4000],
                                  "disable_web_page_preview": True,
                                  "reply_markup": {"inline_keyboard": markup or []}}
        try:
            self._call("editMessageText", **params)
        except TelegramError as exc:
            if "not modified" not in str(exc):
                log.warning("edit failed: %s", exc)

    def answer(self, cb_id: str, text: str = "", alert: bool = False) -> None:
        try:
            self._call("answerCallbackQuery", callback_query_id=cb_id, text=text[:190], show_alert=alert)
        except TelegramError as exc:
            log.debug("answerCallbackQuery: %s", exc)

    def send_document(self, path: str, caption: str = "") -> None:
        p = Path(path)
        self._call("sendDocument", http_timeout=60, chat_id=self.chat_id, caption=caption[:900],
                   files={"document": (p.name, p.read_bytes())})

    def send_images(self, paths: List[str]) -> None:
        paths = [p for p in dict.fromkeys(paths) if Path(p).is_file()][:10]
        if not paths:
            return
        if len(paths) == 1:
            self._call("sendPhoto", http_timeout=40, chat_id=self.chat_id,
                       files={"photo": (Path(paths[0]).name, Path(paths[0]).read_bytes())})
            return
        files = {f"f{i}": (Path(p).name, Path(p).read_bytes()) for i, p in enumerate(paths)}
        media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(paths))]
        self._call("sendMediaGroup", http_timeout=60, chat_id=self.chat_id, media=media, files=files)

    # ------------------------------------------------------------------ drafts
    @staticmethod
    def _draft_markup(d: dict) -> list:
        row2 = [{"text": "✏️ Sửa", "callback_data": f"ed:{d['id']}"},
                {"text": "🖼 Đổi ảnh", "callback_data": f"ix:{d['id']}"}]
        if d.get("prev"):
            row2.append({"text": "↩ Hoàn tác", "callback_data": f"un:{d['id']}"})
        return [[{"text": "✅ Đăng", "callback_data": f"ap:{d['id']}"},
                 {"text": "❌ Bỏ", "callback_data": f"rj:{d['id']}"}], row2]

    @staticmethod
    def _draft_text(d: dict) -> str:
        where = "+".join(it.get("label", "?") for it in d["items"])
        hours = max(1, round((d["expires"] - time.time()) / 3600))
        no_image = bool(d.get("image_prompt")) and not any(it.get("images") for it in d["items"])
        warn = "⚠️ Chưa có ảnh minh họa (tạo ảnh bị lỗi) — bấm 🖼 Đổi ảnh để vẽ lại hoặc gửi ảnh của bạn.\n" if no_image else ""
        return (f"📝 Bản nháp #{d['id']} · {d['kind']} · {where} · hết hạn sau ~{hours}h\n{warn}\n{d['text']}\n\n"
                f"✏️ Sửa: bấm nút Sửa hoặc trả lời tin này · ✅ để đăng lên Square.")

    def notify_draft(self, d: dict) -> bool:
        """Show a draft to the owner (called from a pipeline thread). False = not delivered."""
        try:
            self.send_images([p for it in d["items"] for p in it.get("images", [])])
            d["msg_id"] = self.send(self._draft_text(d), self._draft_markup(d))
            approval.save(d)
            return True
        except Exception:
            log.exception("could not send draft %s to Telegram", d.get("id"))
            return False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if not self.enabled:
            log.info("Telegram control: OFF (no bot token / chat id)")
            return
        approval.configure(self.notify_draft)
        self._task = asyncio.create_task(self._run(), name="portal-telegram-control")
        log.info("Telegram control: ON (chat %s) — approval inbox + commands", self.chat_id)

    async def stop(self) -> None:
        approval.configure(None)
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def _spawn(self, coro: Awaitable) -> None:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _run(self) -> None:
        try:
            await asyncio.to_thread(self._call, "setMyCommands",
                                    commands=[{"command": c, "description": d[:250]} for c, d in COMMANDS])
        except Exception as exc:
            log.warning("setMyCommands failed: %s", exc)
        conflict_logged = False
        while True:
            try:
                params: Dict[str, Any] = {"timeout": POLL_SECONDS, "allowed_updates": ["message", "callback_query"]}
                if self._offset is not None:
                    params["offset"] = self._offset
                updates = await asyncio.to_thread(self._call, "getUpdates", http_timeout=POLL_SECONDS + 10, **params)
                conflict_logged = False
                for u in updates:
                    self._offset = u["update_id"] + 1
                    try:
                        await self._on_update(u)
                    except Exception:
                        log.exception("telegram update failed")
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                if exc.status == 409:
                    if not conflict_logged:
                        log.error("Telegram 409: another process is reading this bot's updates (or a webhook is set) — "
                                  "commands/approvals are paused until it stops. Use a separate bot token for the portal.")
                        conflict_logged = True
                    await asyncio.sleep(60)
                else:
                    log.warning("telegram poll error: %s", exc)
                    await asyncio.sleep(10)
            except Exception:
                log.exception("telegram poll error")
                await asyncio.sleep(5)
            try:
                await self._tick()
            except Exception:
                log.exception("telegram housekeeping failed")

    # ------------------------------------------------------------------ housekeeping
    async def _tick(self) -> None:
        now = time.time()
        for k in [k for k, v in self._confirms.items() if v["expires"] < now]:
            self._confirms.pop(k, None)
        for d in approval.expire_due():
            if d.get("msg_id"):
                await asyncio.to_thread(self.edit, d["msg_id"], f"⌛ Hết hạn, không đăng · #{d['id']}\n\n{d['text']}")
        await self._watch_follow()
        await self._watch_scan()

    async def _watch_follow(self) -> None:
        w = self._follow_watch
        if not w:
            return
        from . import smf
        snap = smf.follow_snapshot()
        if not snap or snap["id"] != w["id"]:
            self._follow_watch = None
            return
        if snap["status"] in ("done", "stopped", "stalled"):
            self._follow_watch = None
            res = snap["results"]
            by: Dict[str, List[str]] = {}
            for r in res:
                by.setdefault(r["outcome"], []).append("@" + r["handle"])
            label = {"followed": "✅ đã follow", "requested": "📨 gửi yêu cầu", "unconfirmed": "❓ bấm nhưng chưa xác nhận",
                     "already": "↺ đã follow từ trước", "skipped": "⏭ bỏ qua (ratio đổi)", "gone": "🚫 tài khoản không còn",
                     "error": "⚠️ lỗi", "blocked": "⛔ X từ chối"}
            lines = [f"👥 Lượt follow {'xong' if snap['status'] == 'done' else 'dừng'}: {snap['acted']}/{snap['batch']}"]
            for k, v in by.items():
                lines.append(f"{label.get(k, k)} ({len(v)}): {' '.join(v[:15])}")
            if snap["status"] == "stalled":
                lines.append("⚠️ Extension ngừng phản hồi giữa chừng (Chrome đóng hoặc máy ngủ?).")
            if snap.get("note"):
                lines.append(f"Ghi chú: {snap['note']}")
            await asyncio.to_thread(self.send, "\n".join(lines))
        elif not snap.get("seen") and not w["warned"] and time.time() - w["t"] > 90:
            w["warned"] = True
            await asyncio.to_thread(self.send, "⚠️ Extension chưa nhận lượt follow sau 90 giây. Chrome phải đang mở, "
                                    "đã đăng nhập X, và extension phiên bản 1.6.0 trở lên (reload ở chrome://extensions).")

    # ------------------------------------------------------------------ updates
    def _authorized(self, chat: dict) -> bool:
        if str(chat.get("id")) == self.chat_id:
            return True
        cid = chat.get("id")
        if cid not in self._warned_chats:
            self._warned_chats.add(cid)
            log.warning("telegram: ignoring a message from unauthorised chat %s", cid)
        return False

    async def _on_update(self, u: dict) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            if self._authorized((cq.get("message") or {}).get("chat") or {}):
                await self._on_callback(cq)
            else:
                await asyncio.to_thread(self.answer, cq["id"])
        elif "message" in u:
            m = u["message"]
            if not (self._authorized(m.get("chat") or {}) and not (m.get("from") or {}).get("is_bot")):
                return
            doc = m.get("document") or {}
            if m.get("photo") or str(doc.get("mime_type", "")).startswith(IMAGE_MIME_PREFIX):
                await self._on_photo(m)
            elif m.get("text"):
                await self._on_message(m)

    async def _on_message(self, m: dict) -> None:
        text = m["text"].strip()
        if time.time() - m.get("date", 0) > STALE_COMMAND_SECONDS:
            return
        reply = m.get("reply_to_message")
        if reply and not text.startswith("/"):
            d = next((x for x in approval.pending() if x.get("msg_id") == reply.get("message_id")), None)
            if d:
                await self._edit_draft(d, text, m["message_id"])
            return
        if text == HASHTAG_BUTTON:
            self._await_tag = time.time() + HASHTAG_WAIT
            await asyncio.to_thread(self.send, "Gửi hashtag bạn muốn viết bài, ví dụ: #BitcoinETF (thêm \"acc2\" nếu đăng ở tài khoản 2).")
            return
        text = MENU_COMMANDS.get(text, text)
        if not text.startswith("/"):
            if self._edit and self._edit["expires"] > time.time():
                e, self._edit = self._edit, None
                await self._apply_edit(e, text, m["message_id"])
                return
            if self._await_scan > time.time():       # the answer to the "which account?" prompt
                self._await_scan = 0.0
                await self._cmd_scan(text.split())
                return
            if self._await_tag > time.time():       # the answer to the hashtag prompt
                self._await_tag = 0.0
                tokens = text.split()
                tag = tokens[0] if tokens[0].startswith("#") else "#" + tokens[0]
                await self._cmd_post([tag] + [t for t in tokens[1:] if t.lower() in ("acc2", "2")])
            return
        self._await_tag = 0.0
        self._await_scan = 0.0
        self._edit = None
        parts = text.split()
        cmd = parts[0][1:].split("@")[0].lower()
        args = parts[1:]
        log.info("telegram command /%s %s", cmd, " ".join(args))
        handler = {"start": self._cmd_menu, "menu": self._cmd_menu, "help": self._cmd_help, "status": self._cmd_status,
                   "drafts": self._cmd_drafts, "post": self._cmd_post, "follow": self._cmd_follow,
                   "follow_stop": self._cmd_smf_stop, "smf_stop": self._cmd_smf_stop, "scan": self._cmd_scan, "excel": self._cmd_excel, "calls": self._cmd_calls, "update": self._cmd_update, "edit": self._cmd_edit, "image": self._cmd_image, "pause": self._cmd_pause, "resume": self._cmd_resume}.get(cmd)
        if handler is None:
            await asyncio.to_thread(self.send, "Lệnh không có. Gõ /help để xem danh sách.")
            return
        await handler(args)

    async def _edit_draft(self, d: dict, text: str, reply_msg: int) -> None:
        if len(text) > 3500:
            await asyncio.to_thread(self.send, "Nội dung quá dài (tối đa ~3500 ký tự).", None, reply_msg)
            return
        fresh = approval.get(d["id"])
        if not fresh or fresh["status"] != "pending":
            await asyncio.to_thread(self.send, "Bản nháp này không còn chờ duyệt.", None, reply_msg)
            return
        await self._replace_text(fresh, text)

    # ------------------------------------------------------------------ confirmation
    async def _ask(self, desc: str, action: Callable[[], Awaitable[str]]) -> None:
        token = uuid.uuid4().hex[:8]
        self._confirms[token] = {"desc": desc, "action": action, "expires": time.time() + CONFIRM_TTL}
        mid = await asyncio.to_thread(
            self.send, f"❓ Xác nhận lệnh:\n{desc}",
            [[{"text": "✅ Xác nhận", "callback_data": f"cf:{token}"}, {"text": "✖ Huỷ", "callback_data": f"cx:{token}"}]])
        self._confirms[token]["msg_id"] = mid

    async def _on_callback(self, cq: dict) -> None:
        data = cq.get("data", "")
        kind, _, arg = data.partition(":")
        mid = (cq.get("message") or {}).get("message_id")
        if kind in ("cf", "cx"):
            c = self._confirms.pop(arg, None)
            if not c or c["expires"] < time.time():
                await asyncio.to_thread(self.answer, cq["id"], "Lệnh đã hết hạn — gõ lại.", True)
                if mid:
                    await asyncio.to_thread(self.edit, mid, "⌛ Lệnh hết hạn.")
                return
            if kind == "cx":
                await asyncio.to_thread(self.answer, cq["id"], "Đã huỷ")
                await asyncio.to_thread(self.edit, mid, f"✖ Đã huỷ:\n{c['desc']}")
                return
            await asyncio.to_thread(self.answer, cq["id"], "Đang chạy…")
            await asyncio.to_thread(self.edit, mid, f"▶️ Đang chạy:\n{c['desc']}")
            self._spawn(self._run_action(c, mid))
        elif kind == "ap":
            await self._approve(cq, arg, mid)
        elif kind == "ed":
            await asyncio.to_thread(self.answer, cq["id"])
            await self._pick_edit_mode(arg)
        elif kind in ("em", "ea"):
            d = approval.get(arg)
            if not d or d["status"] != "pending":
                await asyncio.to_thread(self.answer, cq["id"], "Bản nháp không còn chờ duyệt.", True)
                return
            await asyncio.to_thread(self.answer, cq["id"])
            self._edit = {"id": arg, "mode": "manual" if kind == "em" else "ai", "expires": time.time() + EDIT_WAIT}
            await asyncio.to_thread(self.send, (
                f"✍️ Gửi NỘI DUNG MỚI của bài #{arg} (thay toàn bộ bài hiện tại)." if kind == "em" else
                f"🤖 Gửi YÊU CẦU sửa cho bài #{arg}, ví dụ: \"ngắn lại còn 3 câu\", \"thêm cảnh báo rủi ro\", "
                f"\"giọng thận trọng hơn\", \"dịch sang tiếng Việt\"."))
        elif kind == "ix":
            await asyncio.to_thread(self.answer, cq["id"])
            await self._pick_image_mode(arg)
        elif kind == "iy":
            d = approval.get(arg)
            if not d or d["status"] != "pending" or not d.get("image_prompt"):
                await asyncio.to_thread(self.answer, cq["id"], "Bản nháp này không vẽ lại được.", True)
                return
            await asyncio.to_thread(self.answer, cq["id"])
            self._edit = {"id": arg, "mode": "img_ai", "expires": time.time() + EDIT_WAIT}
            await asyncio.to_thread(self.send, (
                f"🎨 Gửi YÊU CẦU cho ảnh của bài #{arg}, ví dụ: \"thêm một con cá voi\", \"đổi tiêu đề thành Whales Are Back\", "
                f"\"tông màu tối hơn\", \"bỏ hết chữ ở nhãn\"."))
        elif kind == "pa":
            w, self._photo_wait = self._photo_wait, None
            if not w or w["expires"] < time.time():
                await asyncio.to_thread(self.answer, cq["id"], "Ảnh đã hết hạn — gửi lại.", True)
                return
            d = approval.get(arg)
            if not d or d["status"] != "pending":
                await asyncio.to_thread(self.answer, cq["id"], "Bản nháp không còn chờ duyệt.", True)
                return
            await asyncio.to_thread(self.answer, cq["id"], "Đã gắn ảnh")
            await self._change(arg, images_fn=lambda old: list(w["paths"]), reshow_images=True)
        elif kind in ("ei", "ej", "ek"):
            d = approval.get(arg)
            if not d or d["status"] != "pending":
                await asyncio.to_thread(self.answer, cq["id"], "Bản nháp không còn chờ duyệt.", True)
                return
            await asyncio.to_thread(self.answer, cq["id"])
            if kind == "ek":
                await self._change(arg, images_fn=lambda old: [], reshow_images=False)
                return
            self._edit = {"id": arg, "mode": "img_replace" if kind == "ei" else "img_add", "expires": time.time() + EDIT_WAIT}
            await asyncio.to_thread(self.send, "🖼 Gửi ảnh của bạn vào đây (có thể gửi nhiều ảnh một lần). " + (
                "Ảnh mới sẽ THAY ảnh hiện tại của bài." if kind == "ei" else "Ảnh mới sẽ được THÊM vào các ảnh hiện có."))
        elif kind == "ig":
            d = approval.get(arg)
            if not d or d["status"] != "pending" or not d.get("image_prompt"):
                await asyncio.to_thread(self.answer, cq["id"], "Không vẽ lại được bản nháp này.", True)
                return
            if arg in self._drawing:
                await asyncio.to_thread(self.answer, cq["id"], "Đang vẽ rồi, đợi chút…")
                return
            await asyncio.to_thread(self.answer, cq["id"], "Đang vẽ lại ảnh (~20 giây, ~$0.07)…")
            self._drawing.add(arg)
            self._spawn(self._redraw(arg, None))
        elif kind == "un":
            d = approval.get(arg)
            if not d or d["status"] != "pending" or not d.get("prev"):
                await asyncio.to_thread(self.answer, cq["id"], "Không có gì để hoàn tác.", True)
                return
            await asyncio.to_thread(self.answer, cq["id"], "Đã hoàn tác")
            await self._undo(arg)

    async def _run_action(self, c: dict, mid: Optional[int]) -> None:
        log.info("telegram confirmed: %s", c["desc"].splitlines()[0])
        try:
            out = await c["action"]()
            log.info("telegram result: %s", out.replace("\n", " ")[:300])
        except Exception as exc:
            log.exception("telegram action failed")
            out = f"⚠️ Lỗi: {exc}"
        await asyncio.to_thread(self.send, out, None, mid)

    # ------------------------------------------------------------------ editing a draft
    async def _cmd_edit(self, args: List[str]) -> None:
        pend = approval.pending()
        if not pend:
            await asyncio.to_thread(self.send, "Không có bản nháp nào đang chờ để sửa. Dùng 📝 Đăng bài để tạo bài mới.")
        elif len(pend) == 1:
            await self._pick_edit_mode(pend[0]["id"])
        else:
            rows = [[{"text": f"#{d['id']} · {d['kind']} · {d['title'][:30]}", "callback_data": f"ed:{d['id']}"}] for d in pend[:8]]
            await asyncio.to_thread(self.send, "Chọn bản nháp muốn sửa:", rows)

    async def _pick_edit_mode(self, draft_id: str) -> None:
        d = approval.get(draft_id)
        if not d or d["status"] != "pending":
            await asyncio.to_thread(self.send, "Bản nháp này không còn chờ duyệt.")
            return
        await asyncio.to_thread(self.send, f"✏️ Sửa bản nháp #{d['id']} ({d['kind']}): {d['title'][:60]}\nBạn muốn sửa thế nào?",
                                [[{"text": "✍️ Tự gõ lại", "callback_data": f"em:{d['id']}"},
                                  {"text": "🤖 Nhờ AI sửa", "callback_data": f"ea:{d['id']}"}]])

    def _ai_rewrite(self, text: str, instruction: str) -> str:
        from .content.ai_json import generate_json
        from .content.text_utils import strip_markdown
        cfg = self.poller.content
        key = cfg.gemini_api_key if cfg.hot_movers_text_provider == "gemini" else cfg.openai_api_key
        if not key:
            raise RuntimeError(f"no API key for {cfg.hot_movers_text_provider}")
        lang = {"vi": "Vietnamese", "en": "English"}.get(cfg.content_language, "English")
        payload = generate_json(cfg.hot_movers_text_provider, EDIT_SYSTEM_PROMPT,
                                (f"The post is written in {lang}. The revised post MUST stay in {lang} (the instruction below may be in a "
                                 f"different language — that is only how the owner talks to you), unless the instruction "
                                 f"explicitly asks for a translation.\n\nPOST:\n{text}\n\nINSTRUCTION:\n{instruction}"),
                                key, cfg.hot_movers_text_model)
        new = strip_markdown(str(payload.get("text", ""))).strip()
        if not new:
            raise RuntimeError("the model returned no text")
        return new

    async def _apply_edit(self, e: dict, text: str, reply_mid: int) -> None:
        d = approval.get(e["id"])
        if not d or d["status"] != "pending":
            await asyncio.to_thread(self.send, "Bản nháp này không còn chờ duyệt.", None, reply_mid)
            return
        if e["mode"] == "img_ai":
            if d["id"] in self._drawing:
                await asyncio.to_thread(self.send, "Đang vẽ rồi, đợi chút…", None, reply_mid)
                return
            self._drawing.add(d["id"])
            await asyncio.to_thread(self.send, "🎨 Đang vẽ lại theo yêu cầu (~20–30 giây, ~$0.07)…", None, reply_mid)
            self._spawn(self._redraw(d["id"], text))
            return
        if e["mode"] == "ai":
            await asyncio.to_thread(self.send, "🤖 Đang sửa theo yêu cầu…", None, reply_mid)
            try:
                text = await asyncio.to_thread(self._ai_rewrite, d["text"], text)
            except Exception as exc:
                log.exception("AI edit failed")
                await asyncio.to_thread(self.send, f"⚠️ AI không sửa được: {exc}. Bản nháp giữ nguyên.", None, reply_mid)
                return
        if len(text) > 3500:
            await asyncio.to_thread(self.send, "Nội dung quá dài (tối đa ~3500 ký tự), bản nháp giữ nguyên.", None, reply_mid)
            return
        await self._replace_text(d, text)

    async def _replace_text(self, d: dict, new_text: str) -> None:
        await self._change(d["id"], text=new_text)

    async def _change(self, draft_id: str, *, text: Optional[str] = None,
                      images_fn: Optional[Callable[[List[str]], List[str]]] = None, reshow_images: bool = False,
                      image_prompt: Optional[str] = None) -> None:
        """Change a pending draft's text and/or images (one undo step is kept) and show the new version."""
        fresh = approval.get(draft_id)
        if not fresh or fresh["status"] != "pending":
            return
        fresh["prev"] = {"text": fresh["text"], "images": [list(it.get("images", [])) for it in fresh["items"]],
                         "image_prompt": fresh.get("image_prompt", "")}
        if text is not None:
            fresh["text"] = text
        if image_prompt is not None:
            fresh["image_prompt"] = image_prompt
        if images_fn is not None:
            for it in fresh["items"]:
                it["images"] = images_fn(list(it.get("images", [])))
        approval.save(fresh)
        await self._reshow(fresh, images=images_fn is not None)

    async def _undo(self, draft_id: str) -> None:
        fresh = approval.get(draft_id)
        if not fresh or fresh["status"] != "pending" or not fresh.get("prev"):
            return
        prev, fresh["prev"] = fresh["prev"], None
        fresh["text"] = prev["text"]
        fresh["image_prompt"] = prev.get("image_prompt", fresh.get("image_prompt", ""))
        for it, imgs in zip(fresh["items"], prev["images"]):
            it["images"] = imgs
        approval.save(fresh)
        await self._reshow(fresh, images=True)

    async def _reshow(self, d: dict, images: bool) -> None:
        """Post the draft again as a fresh message (images first when they changed); close the old message."""
        old_mid = d.get("msg_id")
        if images:
            await asyncio.to_thread(self._safe_send_images, [p for it in d["items"] for p in it.get("images", [])])
        d["msg_id"] = await asyncio.to_thread(self.send, self._draft_text(d), self._draft_markup(d))
        approval.save(d)
        if old_mid:
            await asyncio.to_thread(self.edit, old_mid, f"✏️ Đã sửa #{d['id']} — bản mới ở tin bên dưới.")

    def _safe_send_images(self, paths: List[str]) -> None:
        try:
            self.send_images(paths)
        except Exception:
            log.exception("could not send images")

    # ------------------------------------------------------------------ photos from the owner
    def _download(self, file_id: str) -> bytes:
        info = self._call("getFile", file_id=file_id)
        r = requests.get(f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}", timeout=40)
        r.raise_for_status()
        return r.content

    def _save_upload(self, data: bytes) -> str:
        """Store an uploaded image as PNG (JPEG when large) so Square always gets a format it accepts."""
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        img = img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path = UPLOAD_DIR / f"own_{uuid.uuid4().hex[:12]}.png"
        img.save(path, "PNG")
        if path.stat().st_size > 4_000_000:
            path.unlink()
            path = path.with_suffix(".jpg")
            img.convert("RGB").save(path, "JPEG", quality=90)
        return str(path)

    # ------------------------------------------------------------------ changing a draft's picture
    async def _cmd_image(self, args: List[str]) -> None:
        pend = approval.pending()
        if not pend:
            await asyncio.to_thread(self.send, "Không có bản nháp nào đang chờ để đổi ảnh. Dùng 📝 Đăng bài để tạo bài mới.")
        elif len(pend) == 1:
            await self._pick_image_mode(pend[0]["id"])
        else:
            rows = [[{"text": f"#{d['id']} · {d['kind']} · {d['title'][:30]}", "callback_data": f"ix:{d['id']}"}] for d in pend[:8]]
            await asyncio.to_thread(self.send, "Đổi ảnh cho bản nháp nào?", rows)

    async def _pick_image_mode(self, draft_id: str) -> None:
        d = approval.get(draft_id)
        if not d or d["status"] != "pending":
            await asyncio.to_thread(self.send, "Bản nháp này không còn chờ duyệt.")
            return
        rows = []
        if d.get("image_prompt"):
            rows.append([{"text": "🔄 Vẽ lại (AI)", "callback_data": f"ig:{d['id']}"},
                         {"text": "🎨 Vẽ theo yêu cầu", "callback_data": f"iy:{d['id']}"}])
        rows.append([{"text": "📤 Gửi ảnh của tôi", "callback_data": f"ei:{d['id']}"},
                     {"text": "➕ Thêm ảnh", "callback_data": f"ej:{d['id']}"},
                     {"text": "🗑 Bỏ ảnh", "callback_data": f"ek:{d['id']}"}])
        await asyncio.to_thread(self.send, f"🖼 Đổi ảnh cho bản nháp #{d['id']} ({d['kind']}): {d['title'][:60]}\n"
                                "• Vẽ lại: AI vẽ một ảnh mới từ cùng ý tưởng (~$0.07)\n"
                                "• Vẽ theo yêu cầu: bạn mô tả điều muốn đổi, AI vẽ lại (~$0.07)\n"
                                "• Gửi ảnh của tôi: bạn tự gửi ảnh, thay ảnh hiện tại (gửi nhiều ảnh cũng được)", rows)

    def _ai_revise_brief(self, brief: str, instruction: str) -> str:
        from .content.ai_json import generate_json
        cfg = self.poller.content
        key = cfg.gemini_api_key if cfg.hot_movers_text_provider == "gemini" else cfg.openai_api_key
        if not key:
            raise RuntimeError(f"no API key for {cfg.hot_movers_text_provider}")
        payload = generate_json(cfg.hot_movers_text_provider, BRIEF_SYSTEM_PROMPT,
                                f"CURRENT BRIEF:\n{brief}\n\nCHANGE REQUEST (may be in any language):\n{instruction}",
                                key, cfg.hot_movers_text_model)
        new = str(payload.get("brief", "")).strip()
        if "SCENE" not in new.upper():
            raise RuntimeError("the model did not return a valid brief")
        return new

    async def _redraw(self, draft_id: str, request: Optional[str]) -> None:
        """Draw a new cover for a draft: from its stored brief, or from the brief revised by the owner's request."""
        from .content import pipelines
        try:
            d = approval.get(draft_id)
            if not d or d["status"] != "pending":
                return
            brief = d["image_prompt"]
            if request:
                try:
                    brief = await asyncio.to_thread(self._ai_revise_brief, brief, request)
                except Exception as exc:
                    log.exception("brief revision failed")
                    await asyncio.to_thread(self.send, f"⚠️ AI không hiểu yêu cầu đổi ảnh: {exc}. Ảnh giữ nguyên.")
                    return
            path = await asyncio.to_thread(pipelines.make_cover_image, self.poller.content, brief)
            if path is None:
                await asyncio.to_thread(self.send, "⚠️ Vẽ ảnh lỗi (mô hình từ chối hoặc không trả ảnh). Ảnh giữ nguyên. "
                                        "Bạn có thể gửi ảnh của mình: 🖼 Đổi ảnh → 📤 Gửi ảnh của tôi.")
                return
            await self._change(draft_id, images_fn=lambda old: [str(path)], reshow_images=True, image_prompt=brief)
        finally:
            self._drawing.discard(draft_id)

    async def _on_photo(self, m: dict) -> None:
        if time.time() - m.get("date", 0) > STALE_COMMAND_SECONDS:
            return
        doc = m.get("document") or {}
        file_id = doc["file_id"] if doc else m["photo"][-1]["file_id"]       # last photo size = the largest
        try:
            path = await asyncio.to_thread(lambda: self._save_upload(self._download(file_id)))
        except Exception as exc:
            log.exception("photo download failed")
            await asyncio.to_thread(self.send, f"⚠️ Không nhận được ảnh: {exc}", None, m["message_id"])
            return
        buf = self._photos
        buf["paths"].append(path)
        cap = (m.get("caption") or "").strip()
        if cap:
            buf["caption"] = cap
        reply = m.get("reply_to_message")
        if reply:
            buf["reply_to"] = reply.get("message_id")
        if self._photo_task:
            self._photo_task.cancel()
        self._photo_task = asyncio.create_task(self._flush_photos())

    async def _flush_photos(self) -> None:
        """The owner's picture(s) go onto a pending draft: the one chosen in 🖼 Đổi ảnh, the one replied to, or the
        only one waiting. With several waiting and no hint, ask which."""
        try:
            await asyncio.sleep(PHOTO_DEBOUNCE)
        except asyncio.CancelledError:
            return
        buf, self._photos = self._photos, {"paths": [], "caption": "", "reply_to": None}
        paths = buf["paths"]
        if not paths:
            return
        n = len(paths)
        e = self._edit if (self._edit and self._edit["expires"] > time.time()
                           and self._edit["mode"] in ("img_replace", "img_add")) else None
        pend = approval.pending()
        draft = None
        if e:
            draft = approval.get(e["id"])
            self._edit = None
        elif buf["reply_to"]:
            draft = next((x for x in pend if x.get("msg_id") == buf["reply_to"]), None)
        if draft is None and not e:
            if not pend:
                await asyncio.to_thread(self.send, "Chưa có bản nháp nào đang chờ để gắn ảnh. Tạo bài bằng 📝 Đăng bài trước.")
                return
            if len(pend) == 1:
                draft = pend[0]
            else:
                self._photo_wait = {"paths": paths, "expires": time.time() + PHOTO_WAIT}
                rows = [[{"text": f"#{d['id']} · {d['kind']} · {d['title'][:30]}", "callback_data": f"pa:{d['id']}"}] for d in pend[:8]]
                await asyncio.to_thread(self.send, f"🖼 Nhận {n} ảnh. Gắn vào bản nháp nào?", rows)
                return
        if not draft or draft["status"] != "pending":
            await asyncio.to_thread(self.send, "Bản nháp này không còn chờ duyệt.")
            return
        replace = (e is None) or e["mode"] == "img_replace"
        await self._change(draft["id"], images_fn=(lambda old: list(paths)) if replace else (lambda old: old + paths),
                           reshow_images=True)
        await asyncio.to_thread(self.send, f"🖼 Đã {'thay' if replace else 'thêm'} {n} ảnh cho bản nháp #{draft['id']}."
                                + (" (Chú thích của ảnh được bỏ qua — muốn sửa chữ thì dùng ✏️ Sửa.)" if buf["caption"] else ""))

    # ------------------------------------------------------------------ approval
    async def _approve(self, cq: dict, draft_id: str, mid: Optional[int]) -> None:
        cfg = self.poller.content
        if cfg is None:
            await asyncio.to_thread(self.answer, cq["id"], "Content subsystem không khả dụng.", True)
            return
        if cfg.dry_run:
            await asyncio.to_thread(self.answer, cq["id"], "Đang bật Dry run nên không đăng thật. Tắt ở /content rồi bấm lại.", True)
            return
        d = approval.claim(draft_id, "posting")
        if not d:
            await asyncio.to_thread(self.answer, cq["id"], "Bản nháp không còn chờ duyệt (đã xử lý hoặc hết hạn).", True)
            return
        await asyncio.to_thread(self.answer, cq["id"], "Đang đăng…")
        await asyncio.to_thread(self.edit, mid, f"⏳ Đang đăng #{d['id']}…\n\n{d['text']}")
        self._spawn(self._publish_draft(d, mid))

    async def _publish_draft(self, d: dict, mid: Optional[int]) -> None:
        from .content import pipelines
        cfg = self.poller.content
        ok, summary = await asyncio.to_thread(pipelines.execute_draft, cfg, d)
        log.info("telegram approve #%s: ok=%s %s", d["id"], ok, summary[:300])
        d["result"] = summary
        if ok:
            d["status"] = "posted"
            approval.save(d)
            await asyncio.to_thread(self.edit, mid, f"✅ Đã đăng #{d['id']}\n{summary}\n\n{d['text']}")
            await asyncio.to_thread(self.send, f"✅ Đã đăng lên Square\n{summary}", None, mid)
        else:
            d["status"] = "pending"          # buttons come back; a retry only redoes the accounts that failed
            approval.save(d)
            await asyncio.to_thread(self.edit, mid, f"⚠️ Đăng chưa xong #{d['id']}: {summary}\n\n{d['text']}", self._draft_markup(d))

    # ------------------------------------------------------------------ commands
    async def _cmd_help(self, args: List[str]) -> None:
        await asyncio.to_thread(self.send, HELP, None, None, True)

    async def _cmd_menu(self, args: List[str]) -> None:
        await asyncio.to_thread(self.send, "Bàn phím nút đã bật ở dưới. Gõ /help để xem chi tiết từng lệnh.", None, None, True)

    async def _cmd_status(self, args: List[str]) -> None:
        from . import smf
        from .content import runtime_config as rc
        cfg = self.poller.content
        if cfg is None:
            await asyncio.to_thread(self.send, "Content subsystem không khả dụng.")
            return
        onoff = lambda b: "BẬT" if b else "TẮT"  # noqa: E731
        lines = [f"⚙️ Auto-posting: {onoff(cfg.enabled)} · Dry run: {onoff(cfg.dry_run)} · Duyệt trước khi đăng: {onoff(cfg.approval_required)}"]
        for name in rc.PIPELINES:
            sc = rc.schedule(cfg, name)
            nxt = time.strftime("%H:%M", time.localtime(sc["next_run"])) if sc["next_run"] else "—"
            lines.append(f"• {name}: {'chạy' if sc['active'] else 'tắt'} · mỗi {round(sc['interval_sec'] / 60)} phút · lần tới {nxt}")
        lines.append(f"📝 Bản nháp chờ duyệt: {len(approval.pending())}")
        sc = smf.scan_snapshot()
        if sc and sc["status"] in ("running", "stopping", "stalled"):
            lines.append(f"🔍 Quét @{sc['root']}: {sc['status']} · {len(sc['profiles']) + len(sc['failed'])}/{sc['max_profiles']} profile"
                         + (f" · đang ở @{sc['current']}" if sc.get("current") else ""))
        f = smf.follow_snapshot()
        lines.append("👥 Follow: " + ("chưa chạy" if not f else f"{f['status']} ({f['acted']}/{f['batch']})"))
        await asyncio.to_thread(self.send, "\n".join(lines))

    async def _cmd_calls(self, args: List[str]) -> None:
        from .content import signal_tracker
        await asyncio.to_thread(self.send, signal_tracker.summary_vi())

    async def _cmd_update(self, args: List[str]) -> None:
        from .content import signal_tracker
        cfg = self.poller.content
        if cfg is None:
            await asyncio.to_thread(self.send, "Content subsystem không khả dụng.")
            return
        n = len(signal_tracker.open_calls())
        if not n:
            await asyncio.to_thread(self.send, "Chưa có lệnh nào đang mở để cập nhật.")
            return

        async def action() -> str:
            async with self._run_lock:
                note = await asyncio.to_thread(lambda: signal_tracker.run(cfg, self.poller.telegram, force_daily=True))
            return f"✅ Xong: {note}"

        await self._ask(f"Cập nhật giá / SL / TP cho {n} lệnh đang mở\n{self._post_mode()}", action)

    async def _cmd_drafts(self, args: List[str]) -> None:
        pend = approval.pending()
        if not pend:
            await asyncio.to_thread(self.send, "Không có bản nháp nào đang chờ duyệt.")
            return
        for d in pend:
            await asyncio.to_thread(self.notify_draft, d)

    def _post_mode(self) -> str:
        cfg = self.poller.content
        if cfg.dry_run:
            return "Dry run đang BẬT: chỉ ghi log, không tạo bản nháp, không đăng."
        return ("→ tạo bản nháp gửi về đây, bạn bấm ✅ mới đăng lên Square." if cfg.approval_required
                else "⚠️ Duyệt trước đang TẮT: bài sẽ được ĐĂNG THẲNG lên Square.")

    async def _cmd_post(self, args: List[str]) -> None:
        from .content import pipelines
        cfg = self.poller.content
        if cfg is None:
            await asyncio.to_thread(self.send, "Content subsystem không khả dụng.")
            return
        low = [a.lower() for a in args]
        acc = 2 if ("acc2" in low or "2" in low) else 1
        rest = [a for a in args if a.lower() not in ("acc1", "acc2", "1", "2")]
        tag = next((a for a in rest if a.startswith("#")), None)
        word = (rest[0].lower() if rest and not tag else "")
        if acc == 2 and not cfg.binance_square_api_key_2:
            await asyncio.to_thread(self.send, "Chưa cấu hình tài khoản 2 (BINANCE_SQUARE_OPENAPI_KEY_2).")
            return
        if tag:
            if not tag.lstrip("#").isalnum():
                await asyncio.to_thread(self.send, "Hashtag chỉ gồm chữ và số, ví dụ /post #BitcoinETF")
                return
            desc, fn = f"Viết bài về hashtag {tag} cho acc{acc}", (lambda c, t: pipelines.run_topic(c, t, hashtag=tag, account=acc))
        elif word == "news":
            desc, fn = "Viết bài tin tức (acc1)", pipelines.run_news
        elif word in ("signals", "signal"):
            desc, fn = "Quét tín hiệu giao dịch và viết bài", pipelines.run_signals_auto
        elif word in ("", "hot", "trend", "trending", "movers"):
            desc = (f"Viết bài theo hashtag đang hot trên Square (không có thì top tăng/giảm) cho acc{acc}")
            fn = pipelines.run_hot_movers_acc2 if acc == 2 else pipelines.run_hot_movers
        else:
            await asyncio.to_thread(self.send, "Không hiểu. Ví dụ: /post · /post acc2 · /post #BitcoinETF · /post news · /post signals")
            return

        async def action() -> str:
            if self._run_lock.locked():
                return "⏳ Đang có một lệnh /post khác chạy, thử lại sau."
            async with self._run_lock:
                note = await asyncio.to_thread(fn, self.poller.content, self.poller.telegram)
            tail = "\n(Bản nháp đã gửi ở trên.)" if approval.is_queued(note) or "queued for approval" in note else ""
            return f"✅ Xong: {note}{tail}"

        await self._ask(f"{desc}\n{self._post_mode()}", action)

    async def _cmd_follow(self, args: List[str]) -> None:
        from fastapi import HTTPException
        from . import smf
        saved = smf.follow_settings()
        batch, ratio, mode, source = saved["batch"], saved["max_ratio"], saved["mode"], saved["source"]
        try:
            if args and (args[0].startswith("@") or "x.com/" in args[0] or "twitter.com/" in args[0]):
                mode, source, args = "following", args[0], args[1:]
            elif args and args[0].lower() == "following" and len(args) > 1:
                mode, source, args = "following", args[1], args[2:]
            elif args and args[0].lower() in ("all", "excel", "tatca", "file"):
                mode, args = "all", args[1:]
            elif args and args[0].lower() in ("ratio", "low"):
                mode, args = "ratio", args[1:]
            elif args:
                mode = "ratio"           # /follow 30 1.5 always means the ratio rule
            for i, a in enumerate(args):
                k, _, v = a.partition("=")
                if k in ("ratio", "r"):
                    ratio = float(v.replace(",", "."))
                elif k in ("count", "n", "so"):
                    batch = int(v)
                elif a.isdigit() and i == 0:
                    batch = int(a)
                else:
                    ratio = float(a.replace(",", "."))
            cfg = smf.validate_follow_settings(batch, ratio, mode, source)
        except (ValueError, HTTPException) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else f"không hiểu “{exc}”"
            await asyncio.to_thread(self.send, f"⚠️ {detail}\nCách dùng: /follow [số người] [ratio], ví dụ /follow 30 1.5; /follow all 50 để follow cả file Excel; "
                                    "/follow @handle 20 để follow những người @handle đang follow "
                                    f"(số người {smf.BATCH_RANGE[0]}–{smf.BATCH_RANGE[1]}). Đang lưu: {saved['batch']} người, "
                                    + ("cả file Excel." if saved["mode"] == "all" else
                                       f"following của @{saved['source']}." if saved["mode"] == "following" else
                                       f"ratio < {saved['max_ratio']:g}."))
            return
        n = len(smf._follow_candidates(cfg["max_ratio"], cfg["mode"]))
        if cfg["mode"] == "following":
            n = -1                       # the list is read from X when the run starts
        if not n and cfg["mode"] == "all":
            await asyncio.to_thread(self.send, "Mọi SMF trong file Excel đã được follow hoặc đã ghé qua. Hãy quét thêm tài khoản.")
            return
        if not n:
            await asyncio.to_thread(self.send, f"Không còn SMF nào có ratio < {cfg['max_ratio']:g} chưa follow. "
                                    "Hãy quét thêm, tăng ratio (vd /follow 15 3) hoặc lấy thêm số followers/following.")
            return

        async def action() -> str:
            try:
                r = smf.start_follow_run(cfg["batch"], cfg["max_ratio"], cfg["mode"], cfg["source"])
            except HTTPException as exc:
                return f"⚠️ Không bắt đầu được: {exc.detail}"
            self._follow_watch = {"id": r["id"], "t": time.time(), "warned": False}
            if r.get("collect"):
                return (f"👥 Đã tạo lượt follow: extension sẽ mở x.com/{cfg['source']}/following, lấy những người bạn chưa follow "
                        f"rồi follow tối đa {cfg['batch']} người. Extension nhận trong ≤ 30 giây; xong mình báo kết quả.")
            return (f"👥 Đã tạo lượt follow (danh sách {r['queued']} người, dừng khi đủ {cfg['batch']}). "
                    "Extension trong Chrome sẽ nhận trong ≤ 30 giây; xong mình báo kết quả.")

        warn = "\n⚠️ Trên 30 người/lượt, X dễ đánh dấu tài khoản follow hàng loạt." if cfg["batch"] > 30 else ""
        if cfg["mode"] == "following":
            await self._ask(f"Follow tối đa {cfg['batch']} người trong danh sách Following của @{cfg['source']} (mọi ratio) "
                            f"bằng tài khoản X trong Chrome của bạn.\nNgười bạn đã follow sẽ được bỏ qua. "
                            f"Mỗi người cách nhau ~25–55 giây.{warn}", action)
            return
        rule = "từ cả file Excel SMF, mọi ratio" if cfg["mode"] == "all" else f"ratio < {cfg['max_ratio']:g}"
        await self._ask(f"Follow tối đa {cfg['batch']} SMF ({rule}) bằng tài khoản X trong Chrome của bạn.\n"
                        f"Đang có {n} người đủ điều kiện. Mỗi người cách nhau ~25–55 giây.{warn}", action)

    async def _cmd_smf_stop(self, args: List[str]) -> None:
        from . import smf
        sc, f = smf.scan_snapshot(), smf.follow_snapshot()
        scan_on = bool(sc and sc["status"] == "running")
        follow_on = bool(f and f["status"] == "running")
        if not (scan_on or follow_on):
            await asyncio.to_thread(self.send, "Không có lượt quét hay follow SMF nào đang chạy.")
            return

        async def action() -> str:
            out = []
            if scan_on:
                out.append(f"quét: {smf.stop_scan_run()}")
            if follow_on:
                out.append(f"follow: {smf.stop_follow_run()}")
            return "🛑 Đã yêu cầu dừng (" + ", ".join(out) + "). Extension dừng sau profile hiện tại."

        what = " và ".join(x for x, on in (("lượt quét", scan_on), ("lượt follow", follow_on)) if on)
        await self._ask(f"Dừng {what} SMF đang chạy", action)

    @staticmethod
    def _scan_minutes(depth: int, max_profiles: int, pace: str, ratio_top: int) -> int:
        per, every, rest = {"normal": (14, 10, 35), "slow": (22, 8, 60), "very_slow": (38, 6, 90)}[pace]
        mins = lambda n: max(1, round((n * per + (n // every) * rest) / 60))  # noqa: E731
        expect = 1 if depth == 1 else min(max_profiles, 21 if depth == 2 else max_profiles)
        return mins(expect) + (mins(ratio_top) if depth >= 2 and ratio_top > 0 else 0)

    async def _cmd_scan(self, args: List[str]) -> None:
        from fastapi import HTTPException
        from . import smf
        if not args:
            self._await_scan = time.time() + EDIT_WAIT
            await asyncio.to_thread(self.send, (
                "🔍 Gửi handle X cần quét, ví dụ: @dungmagicsquare\n"
                "Có thể kèm: độ sâu (1-3, mặc định 1), max=30 (số profile tối đa), pace=slow|normal|very_slow, "
                "ratio=40 (độ sâu ≥ 2: số SMF tầng cuối lấy followers/following, 0 = bỏ qua).\n"
                "Ví dụ: @dungmagicsquare 2 max=40 pace=normal"))
            return
        try:
            root = smf.parse_handle(args[0])
        except HTTPException:
            await asyncio.to_thread(self.send, "Handle không hợp lệ. Ví dụ: /scan @dungmagicsquare 2")
            return
        depth, max_p, pace, ratio = 1, 30, "slow", 40
        try:
            for a in args[1:]:
                k, _, v = a.partition("=")
                if a.isdigit():
                    depth = int(a)
                elif k == "depth":
                    depth = int(v)
                elif k == "max":
                    max_p = int(v)
                elif k == "pace":
                    pace = v.lower()
                elif k == "ratio":
                    ratio = int(v)
                else:
                    raise ValueError(a)
            if not (1 <= depth <= 3 and 1 <= max_p <= 200 and 0 <= ratio <= 1000 and pace in ("normal", "slow", "very_slow")):
                raise ValueError("range")
        except ValueError:
            await asyncio.to_thread(self.send, "Tham số chưa đúng: độ sâu 1-3, max 1-200, pace=normal|slow|very_slow, ratio 0-1000. "
                                    "Ví dụ: /scan @dungmagicsquare 2 max=40 pace=normal")
            return
        mins = self._scan_minutes(depth, max_p, pace, ratio)

        async def action() -> str:
            try:
                r = smf.start_scan_run(root, depth, max_p, pace, ratio, pending_start=True)
            except HTTPException as exc:
                return f"⚠️ Không bắt đầu được: {exc.detail}"
            self._scan_watch = {"id": r["id"], "t": time.time(), "warned": False}
            return ("🔍 Đã tạo lượt quét. Extension trong Chrome sẽ nhận trong ≤ 30 giây (Chrome phải đang mở và đã đăng nhập X). "
                    "Xong mình gửi kết quả kèm file Excel. Gõ /status để xem tiến độ.")

        await self._ask(f"Quét SMF của @{root}: độ sâu {depth}, tối đa {max_p} profile, pace {pace}"
                        + (f", lấy ratio {ratio} SMF tầng cuối" if depth >= 2 and ratio else "")
                        + f".\nƯớc tính ~{mins} phút. Cần Chrome mở và đã đăng nhập X.", action)

    async def _cmd_excel(self, args: List[str]) -> None:
        from . import smf
        path = await asyncio.to_thread(smf.master_workbook)
        if path is None:
            await asyncio.to_thread(self.send, "Chưa có lần quét nào để xuất Excel.")
            return
        await asyncio.to_thread(self.send_document, str(path), "📑 Excel tổng của tất cả SMF đã quét (kèm cột trạng thái follow).")

    async def _watch_scan(self) -> None:
        w = self._scan_watch
        if not w:
            return
        from . import smf
        snap = smf.scan_snapshot()
        if not snap or snap["id"] != w["id"]:
            self._scan_watch = None
            return
        if snap["status"] in ("done", "stopped", "stalled"):
            self._scan_watch = None
            n = len(snap["profiles"])
            smfs = {x["handle"].lower() for p in snap["profiles"] for x in p["list"]}
            counts = len(snap.get("counts") or {})
            head = {"done": "✅ Quét xong", "stopped": "⏹ Quét dừng", "stalled": "⚠️ Quét ngừng giữa chừng"}[snap["status"]]
            lines = [f"{head} @{snap['root']}: {n} profile đã quét, {len(smfs)} SMF khác nhau, "
                     f"{counts} người có followers/following, {len(snap['failed'])} profile không có widget."]
            if snap["status"] == "stalled":
                lines.append("Extension ngừng phản hồi (Chrome đóng hoặc máy ngủ?).")
            if snap.get("note"):
                lines.append(f"Ghi chú: {snap['note']}")
            await asyncio.to_thread(self.send, "\n".join(lines))
            if n:
                path = await asyncio.to_thread(smf.scan_workbook, snap["id"])
                if path:
                    await asyncio.to_thread(self.send_document, str(path), f"📑 Excel quét @{snap['root']}")
        elif not snap.get("extension_seen") and not w["warned"] and time.time() - w["t"] > 90:
            w["warned"] = True
            await asyncio.to_thread(self.send, "⚠️ Extension chưa nhận lượt quét sau 90 giây. Chrome phải đang mở, đã đăng nhập X, "
                                    "và extension phiên bản 1.6.0 trở lên (reload ở chrome://extensions).")

    async def _set_master(self, on: bool) -> str:
        from .content import runtime_config as rc
        rc.save({"enabled": on})
        return "▶️ Auto-posting đã BẬT lại." if on else "⏸ Auto-posting đã TẮT: không pipeline nào tự chạy nữa."

    async def _cmd_pause(self, args: List[str]) -> None:
        await self._ask("Tắt công tắc tổng Auto-posting (mọi pipeline ngừng tự chạy)", lambda: self._set_master(False))

    async def _cmd_resume(self, args: List[str]) -> None:
        await self._ask("Bật lại công tắc tổng Auto-posting", lambda: self._set_master(True))
