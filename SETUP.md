# Hướng dẫn setup Web3Hub

Tài liệu này hướng dẫn dựng toàn bộ Web3Hub từ đầu trên một máy Mac: portal, bot Telegram, tự đăng bài Binance Square, 3 extension Chrome, quét và follow SMF, và (nếu muốn) giao dịch.

Mỗi phần sau phần 3 đều độc lập. Bạn chỉ cần làm những phần mình dùng.

---

## 0. Web3Hub gồm những gì

```
                         ┌───────────────── Chrome của bạn (đã đăng nhập X, Binance) ─────────────────┐
                         │  SMF Collector        Binansquare Coin Card       Personal Follow          │
                         │  (modules/smf)        Poster (portal/chrome_ext)  (modules/follow)         │
                         └────────┬──────────────────────┬────────────────────────────────────────────┘
                                  │ 127.0.0.1:8777        │ 127.0.0.1:8765 (chỉ mở khi đang đăng bài)
Telegram  ◀── long-poll ──▶  ┌────▼──────────────────────▼────┐ ──▶ Binance public API (giá, nến)
(1 chat duy nhất)            │  Portal (FastAPI, 1 tiến trình) │ ──▶ Gemini / OpenAI (viết bài, vẽ ảnh)
                             │  modules/portal, cổng 8777      │ ──▶ Binance Square OpenAPI (đăng bài)
                             │  SQLite data/portal.db          │ ──▶ claude CLI + Binance MCP (giao dịch, tuỳ chọn)
                             └─────────────────────────────────┘
```

| Thư mục | Là gì | Chạy ở đâu |
|---|---|---|
| `modules/portal` | Portal chính: tín hiệu, scorecard, auto-post Square, bot Telegram, trang `/smf`, `/content` | Một tiến trình Python, tự khởi động bằng LaunchAgent |
| `modules/portal/chrome_extension` | Cầu nối đăng bài Square kèm thẻ giá coin | Extension Chrome |
| `modules/smf` | Quét Kaito Top Smart Followers và follow trên X | Extension Chrome + trang `http://127.0.0.1:8777/smf` |
| `modules/follow` | Personal Follow: follow / unfollow / comment trên X và Binance Square | Extension Chrome (side panel), chạy độc lập |
| `modules/content` | Chỉ là thẻ trên trang hub, trỏ tới `/content` của portal | Không có gì để cài |

**Chỉ dùng một bản code duy nhất:** thư mục `~/Projects/Web3Hub`. LaunchAgent chạy portal từ `modules/portal` và dữ liệu thật nằm trong đó. Đừng chạy thêm một bản portal khác với cùng `.env`, vì bài đăng và lệnh giao dịch sẽ bị nhân đôi.

---

## 1. Chuẩn bị

**Phần mềm**
- macOS (LaunchAgent, `launchctl`, `lsof` là của macOS).
- Python **3.9 trở lên**. Kiểm tra bằng `python3 --version`.
- Git, và quyền đọc repo riêng tư `vuducdung1308/Web3Hub` (đăng nhập bằng `gh auth login` hoặc SSH key).
- Google Chrome **114 trở lên**.

**Tài khoản** (chỉ cần cho phần tương ứng)

| Cần cho | Tài khoản / khoá |
|---|---|
| Bot Telegram | Một bot tạo bằng @BotFather, và chat id của bạn |
| Viết bài bằng AI | `GEMINI_API_KEY` (đang dùng), hoặc `OPENAI_API_KEY` |
| Đăng bài Square | Khoá OpenAPI lấy ở Binance Square Creator Center (chỉ đăng bài, không đụng được tài sản) |
| Quét SMF | Tài khoản X đăng nhập trong Chrome, và **extension Kaito** (hiện widget Smart Followers trên profile X) |
| Giao dịch thật (tuỳ chọn) | Claude Code đã thêm và xác thực Binance MCP, trên một **sub-account** |

> Các khoá chỉ nằm trong `modules/portal/.env`. File này đã bị `.gitignore` chặn, không bao giờ commit nó.

---

## 2. Lấy code

```bash
mkdir -p ~/Projects && cd ~/Projects
git clone https://github.com/vuducdung1308/Web3Hub.git
cd Web3Hub
```

Nên giữ đúng đường dẫn `~/Projects/Web3Hub`. LaunchAgent ghi đường dẫn tuyệt đối lúc cài, nên nếu sau này đổi chỗ thư mục thì phải cài lại LaunchAgent (phần 3.4).

---

## 3. Portal (bắt buộc)

### 3.1. Tạo file cấu hình

```bash
cd ~/Projects/Web3Hub/modules/portal
cp .env.example .env
```

Mọi giá trị đều có mặc định chạy được. Với portal trống (chỉ xem tín hiệu), bạn chưa cần sửa gì. Các phần sau sẽ nói cần thêm biến nào.

### 3.2. Chạy lần đầu

```bash
cd ~/Projects/Web3Hub/modules/portal
./run.sh
```

`run.sh` tạo `.venv`, cài thư viện trong `requirements.txt`, giải phóng cổng 8777 nếu có tiến trình cũ, rồi chạy portal. Lần đầu nó cũng tạo `data/portal.db` và watchlist mặc định.

Mở <http://127.0.0.1:8777>. Các thẻ coin sẽ có số liệu sau khoảng 30 giây.

### 3.3. Kiểm tra

```bash
curl -s http://127.0.0.1:8777/api/health
```

Kết quả đúng có dạng `{"ok":true,"timeframe":"1h",...}`. Kiểm tra xong thì bấm `Ctrl+C` để dừng `run.sh` trước khi cài LaunchAgent.

### 3.4. Cho portal tự chạy cùng máy (LaunchAgent)

```bash
cd ~/Projects/Web3Hub/modules/portal
./deploy/install-launchagent.sh
```

Từ giờ portal tự chạy khi đăng nhập máy và tự bật lại nếu bị lỗi. Log nằm ở `modules/portal/logs/portal.out.log` và `portal.err.log`.

Các lệnh thường dùng:

| Việc | Lệnh |
|---|---|
| Khởi động lại (sau khi sửa `.env` hoặc cập nhật code) | `launchctl kickstart -k gui/$(id -u)/com.binance-agent-os.signal-portal` |
| Xem trạng thái | `launchctl list \| grep signal-portal` |
| Xem lỗi gần nhất | `tail -50 ~/Projects/Web3Hub/modules/portal/logs/portal.err.log` |
| Gỡ hẳn | `./deploy/uninstall-launchagent.sh` |

Các trang của portal:

| Trang | Dùng để |
|---|---|
| `http://127.0.0.1:8777/` | Tín hiệu, biểu đồ, giao dịch |
| `http://127.0.0.1:8777/hub` | Danh sách module |
| `http://127.0.0.1:8777/content` | Bật/tắt và chỉnh các pipeline đăng bài Square, có hiệu lực sau ~15 giây, không cần khởi động lại |
| `http://127.0.0.1:8777/smf` | Quét SMF và follow trên X |
| `http://127.0.0.1:8777/api/scorecard` | Thống kê kết quả các tín hiệu (win rate, R) |

---

## 4. Bot Telegram

Bot nhận bản nháp bài đăng để bạn duyệt, báo tín hiệu, và nhận lệnh điều khiển. Bot chỉ trả lời **một** chat: chat có id trong `TELEGRAM_CHAT_ID`. Mọi chat khác bị bỏ qua.

1. Trên Telegram, nhắn @BotFather, gửi `/newbot` và làm theo hướng dẫn. Bạn sẽ nhận được **token**.
2. Nhắn một tin bất kỳ cho bot vừa tạo.
3. Mở `https://api.telegram.org/bot<TOKEN>/getUpdates` trong trình duyệt và tìm `"chat":{"id":...}`. Số đó là **chat id**.
4. Thêm vào `modules/portal/.env`:
   ```bash
   TELEGRAM_BOT_TOKEN=...
   TELEGRAM_CHAT_ID=...
   ```
5. Khởi động lại portal (lệnh ở phần 3.4), rồi gửi `/help` cho bot. Gửi `/menu` để hiện bàn phím nút.

Lệnh chính (lệnh nào làm thay đổi gì cũng hỏi nút ✅ Xác nhận trước):

| Lệnh | Làm gì |
|---|---|
| `/post`, `/post #Hashtag`, `/post acc2`, `/post news`, `/post signals` | Viết bài. Bài luôn về Telegram dạng nháp để duyệt |
| `/edit`, `/image` | Sửa chữ hoặc đổi ảnh của bản nháp |
| `/drafts`, `/status` | Gửi lại bản nháp đang chờ / xem trạng thái |
| `/pause`, `/resume` | Tắt / bật công tắc tổng tự đăng bài |
| `/scan @handle [độ sâu] [max=N]` | Quét SMF của một tài khoản X |
| `/excel` | Nhận file Excel tổng của mọi SMF đã quét |
| `/follow ...` | Chạy một lượt follow trên X (xem phần 7.3) |
| `/smf_stop` | Dừng lượt quét hoặc follow đang chạy |

---

## 5. Tự đăng bài Binance Square

### 5.1. Khoá và công tắc

Thêm vào `modules/portal/.env`:

```bash
CONTENT_ENABLED=1
CONTENT_DRY_RUN=1                    # chạy thử: chỉ ghi log, không đăng
GEMINI_API_KEY=...
BINANCE_SQUARE_OPENAPI_KEY=...       # Binance Square → Creator Center → OpenAPI
# Tuỳ chọn:
# OPENAI_API_KEY=...                 # chỉ khi có pipeline dùng provider openai
# BINANCE_SQUARE_OPENAPI_KEY_2=...   # tài khoản Square thứ hai (acc2)
# CRYPTOPANIC_API_KEY=...            # thêm nguồn tin cho pipeline news
```

Khởi động lại portal. Trong log sẽ có dòng `Auto-content -> Binance Square: ENABLED ... (dry_run=True ...)`.

Khi các lượt chạy thử trông ổn, đổi sang đăng thật bằng một trong hai cách: tắt **Dry run** trên trang `/content` (có hiệu lực ngay), hoặc đặt `CONTENT_DRY_RUN=0` trong `.env` rồi khởi động lại.

### 5.2. Duyệt bài trước khi đăng

Mặc định (`CONTENT_APPROVAL_REQUIRED` bật), **không bài nào tự lên Square**. Mỗi bài về Telegram dạng nháp kèm ảnh, có nút ✅ Đăng và ❌ Bỏ. Bạn có thể reply vào bản nháp để sửa chữ trước khi đăng. Vì vậy cần làm phần 4 trước.

### 5.3. Chỉnh pipeline, model AI và văn phong

- Trang **`/content`**: bật/tắt từng pipeline (news, hot movers + trending, signals, acc2, thẻ PnL), chu kỳ chạy, số bài, chọn model AI. Giá trị lưu ở `modules/portal/data/content/config.json` và ghi đè `.env`. Hiện tất cả model viết bài đặt là `gemini-3.5-flash-lite`.
- **Văn phong** của mọi bài AI viết nằm trong:
  - `modules/portal/portal/content/prompts/square_style.md`: hướng dẫn văn phong
  - `modules/portal/portal/content/prompts/square_examples.md`: ví dụ mẫu. Chỉ viết ví dụ về coin giả `$XYZ`, vì model nhỏ hay chép nguyên văn ví dụ khi trùng chủ đề.

  Sửa hai file này xong thì khởi động lại portal.

### 5.4. Extension đăng bài kèm thẻ giá coin (tuỳ chọn)

OpenAPI của Square chỉ đăng được chữ và ảnh. Muốn bài có thẻ giá coin thì cài extension **Binansquare Coin Card Poster** (thư mục `modules/portal/chrome_extension`, cách cài ở phần 6) và đặt `SQUARE_EXTENSION_ENABLED=1`. Khi đăng, portal mở tạm cổng `127.0.0.1:8765` khoảng 90 giây để extension nhận bài. Nếu Chrome tắt, bài vẫn đăng nhưng không có thẻ giá.

Chi tiết từng pipeline: [modules/portal/docs/content.md](modules/portal/docs/content.md).

---

## 6. Cài 3 extension Chrome

Cả 3 extension cài theo cùng một cách:

1. Mở `chrome://extensions`.
2. Bật **Developer mode** (góc trên bên phải).
3. Bấm **Load unpacked** và chọn đúng thư mục chứa `manifest.json`:

| Extension | Thư mục | Bản hiện tại | Cần thêm |
|---|---|---|---|
| Web3Hub SMF Collector | `~/Projects/Web3Hub/modules/smf/extension` | 1.7.0 | Đăng nhập X; cài extension Kaito |
| Binansquare Coin Card Poster | `~/Projects/Web3Hub/modules/portal/chrome_extension` | 1.0 | Đăng nhập Binance Square |
| Personal Follow | `~/Projects/Web3Hub/modules/follow/extension` | 0.7.2 | Cho phép quyền **debugger** khi Chrome hỏi; ghim icon để mở side panel |

Sau khi cài, refresh các tab X và Binance đang mở.

**Mỗi khi cập nhật code** (`git pull`), quay lại `chrome://extensions` và bấm ↻ **Reload** trên extension có thay đổi. Trang `/smf` sẽ báo nếu SMF Collector đang chạy bản cũ.

Cài tất cả trong **cùng một profile Chrome** mà bạn đã đăng nhập X và Binance. Extension dùng chính phiên đăng nhập đó và không bao giờ đọc mật khẩu.

Hướng dẫn chi tiết Personal Follow: [modules/follow/HUONG_DAN.md](modules/follow/HUONG_DAN.md).

---

## 7. Quét SMF và follow trên X

Cần: portal đang chạy, SMF Collector 1.7.0, Kaito, và Chrome đang mở, đã đăng nhập X.

### 7.1. Quét

Mở <http://127.0.0.1:8777/smf>, nhập handle X (ví dụ `@dungmagicsquare`), chọn độ sâu và tốc độ, rồi bấm **Scan**. Extension mở profile trong một tab nền và đọc widget Kaito. Kết quả hiện trên trang và tải được Excel.

Trên Telegram: `/scan @handle 2 max=40`. Khi xong, bot gửi kèm file Excel.

### 7.2. Follow: ba chế độ

Chọn ở ô **Who** trong khung *Follow SMFs on X*:

| Chế độ | Follow ai | Telegram |
|---|---|---|
| Low ratio only | SMF có followers ÷ following nhỏ hơn **Max ratio** (dễ follow lại) | `/follow 30 1.5` |
| Whole SMF Excel | Mọi SMF trong Excel tổng, không xét ratio | `/follow all 50` |
| Following list of an X user | Những người mà một tài khoản X đang follow | `/follow @nbaluong4101992 20` |

- **Follow count**: số người mỗi lượt, từ 1 đến 100. Lựa chọn được lưu làm mặc định, nên lần sau chỉ cần gõ `/follow`.
- Mỗi người cách nhau khoảng 25–55 giây. Người đã follow hoặc đã ghé qua được ghi vào `modules/smf/data/follow_log.json` và không bao giờ bị follow lại.
- Nếu X từ chối (giới hạn, rate limit), lượt follow tự dừng. **Trên 30 người/lượt dễ bị X đánh dấu**: nên chia thành nhiều lượt nhỏ trong ngày.
- Lần đầu dùng một chế độ mới, hãy chạy thử với Follow count = 2.

---

## 8. Giao dịch thật (tuỳ chọn, mặc định tắt)

Mặc định `TRADE_MODE=dry-run`: lệnh chỉ là giả lập, không gửi gì lên Binance. Muốn giao dịch thật:

1. Cài Claude Code, rồi thêm Binance MCP ở phạm vi user:
   ```bash
   claude mcp add -s user binance-mcp-server --transport http https://agent.binance.com/mcp/agentic
   ```
2. Chạy `claude`, gõ `/mcp`, chọn `binance-mcp-server` → **Authenticate**, đăng nhập Binance và chọn **sub-account**.
3. Thêm vào `.env`:
   ```bash
   TRADE_MODE=live
   TRADE_EXECUTOR=claude-cli
   BINANCE_MCP_SERVER_NAME=binance-mcp-server
   CLAUDE_CLI_BIN=/đường/dẫn/tới/claude      # lấy bằng: command -v claude
   ```
4. Khởi động lại portal. Lệnh tự động theo tín hiệu (`TRADE_AUTO_ON_SIGNAL`) vẫn tắt cho tới khi bạn bấm ARM trong bảng Trading. Mọi lệnh đều qua các giới hạn `TRADE_MAX_*`. Đặt `KILL_SWITCH=1` để chặn mọi lệnh mở mới.

Chi tiết và cách dùng Anthropic API thay cho Claude CLI: [modules/portal/docs/trading.md](modules/portal/docs/trading.md).

---

## 9. Cập nhật và sao lưu

**Cập nhật code:**

```bash
cd ~/Projects/Web3Hub && git pull
launchctl kickstart -k gui/$(id -u)/com.binance-agent-os.signal-portal
```

Nếu `requirements.txt` thay đổi, chạy thêm `modules/portal/.venv/bin/pip install -r modules/portal/requirements.txt` trước khi khởi động lại. Sau đó reload các extension có thay đổi (phần 6).

**Dữ liệu không nằm trong git, cần tự sao lưu:**

| Dữ liệu | Ở đâu |
|---|---|
| Khoá và cấu hình | `modules/portal/.env` |
| Lịch sử tín hiệu, giá | `modules/portal/data/portal.db` |
| Cấu hình `/content`, bài đã đăng, bản nháp | `modules/portal/data/content/` |
| Kết quả quét SMF, lịch sử follow, cài đặt follow | `modules/smf/data/` |

Sao lưu dữ liệu SMF (mặc định vào `~/Documents/Web3Hub-backups/smf`, giữ 30 bản gần nhất):

```bash
~/Projects/Web3Hub/modules/smf/backup.sh
```

Với các mục khác, chép cả thư mục ra ổ ngoài hoặc iCloud. Riêng `.env` có chứa khoá, nên đừng để ở nơi chia sẻ công khai.

---

## 10. Xử lý sự cố

| Triệu chứng | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|
| Sửa code / `.env` mà không thấy thay đổi | Portal chưa khởi động lại | `launchctl kickstart -k gui/$(id -u)/com.binance-agent-os.signal-portal` |
| `http://127.0.0.1:8777` không mở được | Portal không chạy hoặc lỗi lúc khởi động | `launchctl list \| grep signal-portal`, rồi xem `logs/portal.err.log` |
| Trang `/smf` báo *extension not detected* hoặc *outdated* | Chưa cài, hoặc chưa reload SMF Collector | Reload extension ở `chrome://extensions`, rồi refresh trang `/smf` |
| Quét SMF không ra kết quả | Kaito chưa cài, hoặc X chưa đăng nhập | Mở một profile X, kiểm tra có thấy widget Smart Followers |
| Lượt follow báo *No activity — extension stopped?* | Chrome đã tắt, hoặc service worker của extension bị ngủ | Mở Chrome, bấm Follow lại. Lượt từ Telegram được nhận trong ≤ 30 giây |
| Lượt follow dừng với *X refused the follow* | X đang giới hạn tài khoản | Đợi vài giờ, giảm Follow count |
| Bot Telegram im lặng | Sai token hoặc chat id, hoặc portal chưa khởi động lại | Kiểm tra `.env`, khởi động lại, gửi `/help` |
| Không có bài nháp nào về | `CONTENT_ENABLED` chưa bật, pipeline tắt trong `/content`, hoặc đang `/pause` | Mở `/content` và kiểm tra công tắc tổng; gửi `/status` |
| Lỗi model AI 404 | Model đã ngừng cho người dùng mới | Chọn model khác trong `/content` (ví dụ `gemini-3.5-flash-lite`) |
| Bài không có thẻ giá coin | Chrome tắt, hoặc extension Coin Card chưa cài | Bình thường. Muốn có thẻ thì mở Chrome và cài extension (phần 5.4) |

---

## 11. Gỡ cài đặt

```bash
cd ~/Projects/Web3Hub/modules/portal && ./deploy/uninstall-launchagent.sh
```

Sau đó gỡ 3 extension trong `chrome://extensions`. Sao lưu dữ liệu ở phần 9 trước khi xoá thư mục.
