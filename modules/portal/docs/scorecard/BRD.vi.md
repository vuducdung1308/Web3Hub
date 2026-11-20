# BRD — Signal Scorecard (bảng kết quả tín hiệu thật)

| | |
|---|---|
| Trạng thái | Nháp, chờ duyệt |
| Ngày | 2026-11-20 |
| Module | `modules/portal` |
| Tài liệu kỹ thuật | [SPEC.vi.md](SPEC.vi.md) |

## 1. Vấn đề

Portal phát tín hiệu LONG mỗi ngày, tự đăng lên Square và có thể tự vào lệnh (auto-execute). Tuy vậy, hiện **không ai biết engine có thật sự kiếm được tiền hay không**:

- Win rate chỉ có trong **backtest** (`engine/backtest.py`), tức là chạy trên dữ liệu quá khứ với tham số đang thử, chứ không phải các tín hiệu đã thật sự phát ra.
- Khi một vị thế paper đóng, `close_portal_position` **xoá** dòng `portal_position`. Kết quả chỉ còn rải rác trong `signal_event`, và các exit không có khoá trỏ về entry tương ứng.
- `signal_tracker.py` có theo dõi TP/SL, nhưng chỉ cho các call **đã đăng lên Square** (`tracked_calls.json`) để soạn bài cập nhật. Nó không tổng hợp ra con số hiệu quả nào.

Hệ quả:
1. Bật auto-execute hay tăng notional là quyết định dựa trên cảm giác.
2. Không biết setup nào (`long_breakout` hay `long_pullback`), coin nào, điều kiện nào (ADX, RSI) đang làm hỏng kết quả.
3. Bài đăng Square chỉ có "call", không có "kết quả", trong khi kết quả minh bạch là nội dung tạo uy tín tốt nhất.

## 2. Mục tiêu

| # | Mục tiêu | Đo bằng |
|---|---|---|
| G1 | Biết hiệu quả thật của engine trong mọi khoảng thời gian | Có win rate, R trung bình, expectancy, max drawdown (tính theo R) cho 7, 30, 90 ngày và toàn bộ |
| G2 | Tìm ra phần nào của engine kém | Chia kết quả theo setup, symbol, nguồn tín hiệu, khoảng ADX/RSI lúc vào lệnh |
| G3 | Có dữ liệu để quyết định bật hoặc tắt live và auto | Mỗi nhóm có cờ "đủ mẫu" (n ≥ 20) và khoảng tin cậy của win rate |
| G4 | Biến kết quả thành nội dung | Mỗi tuần có một nháp bài tổng kết gửi lên Telegram để duyệt |

## 3. Ngoài phạm vi

- Không thay đổi engine tín hiệu hay tham số (tối ưu tham số là ý tưởng #8, làm riêng).
- Không tự bật hay tắt live trading dựa trên scorecard (đó là ý tưởng #7, scorecard chỉ cung cấp dữ liệu).
- Không tính PnL thật của `live_trade`, vì phần Trading đã có. Scorecard đo **chất lượng tín hiệu**, không đo tài khoản.
- Không hỗ trợ SHORT ở giai đoạn này, vì engine portal hiện chỉ phát LONG. Mô hình dữ liệu vẫn để sẵn trường `direction`.

## 4. Người dùng và tình huống

Chỉ có một người dùng là chủ portal. Các tình huống sử dụng:

| # | Tình huống | Kỳ vọng |
|---|---|---|
| U1 | Mở dashboard buổi sáng | Thấy ngay win rate, expectancy 30 ngày và so với 30 ngày trước đó |
| U2 | Định bật auto-execute cho một coin | Xem coin đó đã có bao nhiêu lệnh, expectancy là bao nhiêu, đã đủ mẫu chưa |
| U3 | Thấy engine thua nhiều | Lọc theo setup hoặc khoảng ADX để tìm nhóm kéo kết quả xuống |
| U4 | Cuối tuần | Nhận nháp bài "Kết quả tuần" trên Telegram, bấm Post là đăng lên Square |
| U5 | Hỏi nhanh trên điện thoại | Gõ `/score` trên Telegram để nhận tóm tắt 7 và 30 ngày |

## 5. Yêu cầu nghiệp vụ

### Chức năng

| ID | Yêu cầu | Ưu tiên |
|---|---|---|
| BR-1 | Mỗi tín hiệu entry được ghép với các exit của nó thành **một trade**, có trạng thái `open` hoặc `closed` | Phải có |
| BR-2 | Mỗi trade đã đóng có kết quả tính theo **R** (bội số rủi ro ban đầu), có tính cả việc chốt một phần ở TP1 | Phải có |
| BR-3 | Có các chỉ số tổng hợp: số trade, win rate, R trung bình, expectancy, profit factor, max drawdown (R), chuỗi thua dài nhất | Phải có |
| BR-4 | Lọc được theo khoảng thời gian, nguồn (`portal`, `bot`, `backfill`), setup và symbol | Phải có |
| BR-5 | Chia nhóm theo ADX và RSI lúc vào lệnh | Nên có |
| BR-6 | Trade còn mở hiển thị R tạm tính theo giá hiện tại, **không tính** vào chỉ số tổng hợp | Phải có |
| BR-7 | Mỗi nhóm có cờ "chưa đủ mẫu" khi n < 20, kèm khoảng tin cậy Wilson 95% của win rate | Phải có |
| BR-8 | Có tab Scorecard trên dashboard, gồm thẻ chỉ số, đường equity tính theo R và bảng trade | Phải có |
| BR-9 | Có lệnh `/score` trên Telegram (chỉ đọc) | Nên có |
| BR-10 | Có pipeline bài tổng kết tuần lên Square, đi qua cổng duyệt như mọi bài khác, và **mọi con số lấy từ code chứ không qua AI** | Nên có |
| BR-11 | Tính lại toàn bộ được từ `signal_event` (idempotent) | Phải có |

### Phi chức năng

- **Đúng hơn đẹp.** Mọi giả định (phí, tỉ lệ chốt ở TP1, cách ghép cặp) phải hiện trên UI và cấu hình được.
- **Không ảnh hưởng vòng lặp tín hiệu.** Việc tính toán chạy ngoài signal loop và không chặn broadcast.
- **Hiệu năng.** Mở tab Scorecard phải dưới 300 ms với 10.000 trade.
- **Không thêm phụ thuộc.** Chỉ dùng SQLite và JS thuần như phần còn lại của portal.

## 6. Dữ liệu hiện có (ngày 2026-11-20, DB của bản code)

| Nguồn | Entry | Exit |
|---|---|---|
| `portal` | 38 (`long_breakout` 20, `long_pullback` 18) | 43 (SL 9, TP1 7, TP2 4, reversal 23) |
| `bot` | 9 | 10 |
| `backfill` | 24 | 32 |

Khoảng thời gian: từ 2026-08-23 đến 2026-11-19. Mẫu còn **nhỏ**, nên BR-7 (cờ đủ mẫu và khoảng tin cậy) là bắt buộc. Nếu thiếu nó, các con số sẽ gây hiểu nhầm. Cần chạy lại phép đếm trên DB của bản **đang chạy thật** (`~/Portal_Crypto_trade_assisstance`) trước khi chốt ngưỡng.

Kết quả chạy thử thuật toán ghép cặp (SPEC §4.1) trên DB này:

- **`portal`**: 38 entry ghép được thành 36 trade đã đóng, 7 trade có chạm TP1, 0 exit mồ côi. Còn 2 entry bị thay bằng entry mới mà không có exit ở giữa (SUIUSDT #64, ETHUSDT #79), xem rủi ro ở §8.
- **`bot` và `backfill`**: dòng nào cũng thiếu `entry`, `stop_loss` và `take_profit_*`, chỉ có `price`. **Không tính được R**, nên hai nguồn này nằm ngoài phạm vi chấm điểm. Chúng chỉ được đếm trong mục "chất lượng dữ liệu".

## 7. Tiêu chí nghiệm thu

1. Trên DB thật, với nguồn `portal`: số trade đã đóng bằng số exit kết thúc (`sl_hit`, `tp2_hit`, `technical_reversal`), và số entry bằng closed + open + unresolved. Trên DB của bản code thì là 36 = 36 và 38 = 36 + 0 + 2.
2. Kiểm tra tay 5 trade ngẫu nhiên: R tính trên UI khớp với cách tính tay theo công thức trong SPEC.
3. Tab Scorecard hiển thị đúng ở cả theme sáng và tối, không vỡ giao diện ở độ rộng 375px.
4. Bài tổng kết tuần chỉ vào cổng duyệt, không bao giờ tự đăng. Nếu không có Telegram thì không đăng (fail-closed).
5. Thêm một trade mới qua signal loop thì scorecard cập nhật trong vòng một chu kỳ, khoảng 30 giây.

## 8. Rủi ro

| Rủi ro | Ảnh hưởng | Giảm thiểu |
|---|---|---|
| Exit được phát hiện theo **giá đóng nến** lúc poll, không theo high/low trong nến | R có thể lệch so với SL/TP thật | Dùng giá exit đã ghi làm mặc định và ghi rõ trên UI. Giai đoạn sau có thể thêm chế độ replay nến 5 phút giống `signal_tracker` |
| Mẫu nhỏ dẫn tới kết luận sai | Bật auto hoặc live quá sớm | Cờ đủ mẫu, khoảng tin cậy Wilson, mặc định ẩn các nhóm có n < 5 |
| Bài khoe kết quả lúc đang thua | Ảnh hưởng hình ảnh | Vẫn đăng trung thực vì đó là chính sách tạo uy tín. Chủ có thể Reject ở bước duyệt |
| Chạy trên DB của bản sao | Sai số liệu | Rebuild đọc `settings.db_path`, và UI hiện đường dẫn DB đang dùng |
| Vị thế paper biến mất mà không ghi exit (2 trường hợp đã thấy) | Trade không có kết quả, có thể làm win rate đẹp hơn thực tế | Đánh dấu `unresolved`, hiển thị số lượng. Cần điều tra nguyên nhân (restart, xoá coin khỏi watchlist, ghi đè `INSERT OR REPLACE`) |

## 9. Kế hoạch giao hàng

| Giai đoạn | Nội dung | Ước lượng |
|---|---|---|
| P1 | Bộ ghép cặp entry–exit, tính R, chỉ số tổng hợp, API `/api/scorecard` và test | 1 ngày |
| P2 | Tab Scorecard trên UI, `/score` trên Telegram | 1 ngày |
| P3 | Pipeline bài tổng kết tuần, chia nhóm theo ADX và RSI | 0,5–1 ngày |
