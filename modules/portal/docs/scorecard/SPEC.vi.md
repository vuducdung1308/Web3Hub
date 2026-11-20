# SPEC — Signal Scorecard

| | |
|---|---|
| Trạng thái | Nháp, chờ duyệt |
| Ngày | 2026-11-20 |
| Yêu cầu nghiệp vụ | [BRD.vi.md](BRD.vi.md) |
| Phạm vi code | `portal/scorecard.py` (mới), `store.py`, `app.py`, `telegram_control.py`, `content/pipelines.py`, `content/runtime_config.py`, `poller.py`, `static/` |

## 1. Tóm tắt thiết kế

```
signal_event (SQLite, đã có)
      │  đọc toàn bộ, sắp theo (source, symbol, id)
      ▼
scorecard.pair_trades()  ──▶  list[Trade]           (hàm thuần, không I/O)
      │
      ├─ summarize() / group_by() / equity_curve()   (hàm thuần)
      ▼
ScorecardService  (cache theo khoá MAX(id), COUNT(*) của signal_event và config)
      │
      ├─▶ GET /api/scorecard, /api/scorecard/trades     ──▶ tab Scorecard (static/)
      ├─▶ Telegram /score
      └─▶ pipeline scorecard_weekly ──▶ approval.queue ──▶ Telegram duyệt ──▶ Square
```

**Quyết định chính: tính trong bộ nhớ, không tạo bảng mới.** `signal_event` nhỏ (khoảng 140 dòng sau 3 tháng). Ghép cặp và tính toán 10.000 sự kiện bằng Python mất vài mili giây. Không có bảng dẫn xuất nghĩa là không cần migration và không bao giờ lệch dữ liệu: BR-11 (idempotent) tự đúng theo cách xây dựng. Nếu sau này cần join với bảng khác hoặc số sự kiện vượt 100.000, lúc đó mới vật chất hoá thành bảng `signal_trade` (xem §10).

## 2. Hành vi hiện tại cần bám theo

Tóm tắt từ `poller._process_symbol`, `_record_entry`, `_record_exit` và `engine.signal_engine.compute_exit_event`:

1. Mỗi symbol có **tối đa một** `portal_position`. Khi đang có vị thế, signal loop chỉ kiểm tra exit và không ghi entry mới.
2. Thứ tự sự kiện của một trade:
   `entry` → (tuỳ chọn) `tp1_hit` → một exit kết thúc trong số `sl_hit`, `tp2_hit`, `technical_reversal`.
3. Khi `tp1_hit`, vị thế **không đóng**: `portal_position_breakeven` dời stop về giá entry. Vì vậy `stop_loss` ghi trong các exit sau TP1 bằng entry, và **stop ban đầu chỉ còn trong dòng entry**.
4. Exit ghi lại `entry`, `stop_loss`, `take_profit_1`, `take_profit_2` của vị thế, nhưng **không có khoá trỏ về entry**.
5. `price` của exit là **giá đóng nến** lúc poll phát hiện (`close_now`), không phải đúng mức SL hay TP.
6. Các sự kiện trùng (cùng setup, vẫn trong khoảng thời gian `_fresh`) chỉ cập nhật `last_seen` chứ không chèn dòng mới.
7. `source` gồm `portal`, `bot` (lấy từ file tín hiệu của bot) và `backfill`. Dòng của `bot` và `backfill` **không có** `entry`, `stop_loss` hay `take_profit_*`, chỉ có `price` (đã kiểm tra trên DB ngày 2026-11-20). Vì vậy chúng luôn ra trạng thái `invalid` hoặc orphan, và chỉ được đếm trong `data_quality`.
8. Đã thấy 2 entry `portal` không có exit trước entry kế tiếp (#64 SUIUSDT, #79 ETHUSDT). Vị thế đã biến mất khỏi `portal_position` mà không có dòng exit nào được ghi.

Chạy thử §4.1 trên DB của bản code cho kết quả: `portal` có 38 entry, ghép thành 36 trade đã đóng, 7 trade chạm TP1, 2 trade unresolved, 0 orphan.

## 3. Mô hình dữ liệu

### 3.1 Trade (dataclass, trong `portal/scorecard.py`)

| Trường | Kiểu | Nguồn |
|---|---|---|
| `entry_id` | int | `signal_event.id` của entry |
| `exit_ids` | list[int] | các exit đã ghép |
| `source`, `symbol`, `direction`, `setup` | str | dòng entry |
| `opened_at` | ISO str | `entry.ts` |
| `closed_at` | ISO str hoặc None | `ts` của exit kết thúc |
| `entry_px` | float | `entry.entry` (nếu null thì lấy `entry.price`) |
| `sl0` | float | `entry.stop_loss` (stop **ban đầu**) |
| `tp1`, `tp2` | float | dòng entry |
| `tp1_hit` | bool | |
| `tp1_px` | float hoặc None | giá dùng cho phần chốt ở TP1 (xem §4.2) |
| `exit_px` | float hoặc None | giá dùng cho phần còn lại |
| `exit_reason` | str hoặc None | `sl_hit`, `tp2_hit`, `technical_reversal`, `breakeven` (khi `sl_hit` xảy ra sau TP1) |
| `status` | str | `open`, `closed`, `unresolved` (bị entry sau thay thế mà không có exit), `invalid` (thiếu mức giá hoặc risk ≤ 0) |
| `r_gross`, `r_net` | float hoặc None | §4 |
| `outcome` | str hoặc None | `win`, `loss`, `flat` |
| `hold_hours` | float hoặc None | |
| `adx0`, `rsi0` | float hoặc None | dòng entry |
| `stale` | bool | đang mở và đã quá `STALE_DAYS` |

### 3.2 Hàm mới trong `Store`

```python
def all_signal_events(self) -> List[dict]:
    """Mọi dòng signal_event, sắp theo id tăng dần. Chỉ đọc."""

def signal_event_fingerprint(self) -> Tuple[int, int]:
    """(MAX(id), COUNT(*)) dùng làm khoá cache."""
```

Không đổi schema.

## 4. Thuật toán

### 4.1 Ghép cặp (`pair_trades(events, cfg) -> List[Trade]`)

Gom sự kiện theo `(source, symbol)` và duyệt theo `id` tăng dần. Mỗi nhóm giữ một biến `cur` là trade đang mở, ban đầu là None.

```
for ev in nhóm:
    if ev.kind == "entry":
        if cur is not None:              # entry mới khi trade cũ chưa đóng (§2 điểm 8)
            cur.status = "unresolved"    # không có R, không vào summarize
        cur = Trade.from_entry(ev)
        if cur.entry_px is None or cur.sl0 is None or risk(cur) <= 0:
            cur.status = "invalid"       # không tính được R (toàn bộ bot/backfill)
        continue

    # ev.kind == "exit"
    if cur is None or not entry_matches(cur, ev):
        orphans.append(ev); continue     # exit mồ côi: ghi log, không tính

    if ev.setup == "tp1_hit" and not cur.tp1_hit:
        cur.tp1_hit = True; cur.tp1_px = price_for(ev, "tp1"); cur.exit_ids.append(ev.id)
        continue
    if ev.setup in ("sl_hit", "tp2_hit", "technical_reversal"):
        reason = "breakeven" if (ev.setup == "sl_hit" and cur.tp1_hit) else ev.setup
        cur.close(ev, reason); cur = None
        continue
    orphans.append(ev)                   # setup lạ hoặc rỗng (backfill có exit thiếu setup)
```

- `entry_matches(cur, ev)`: `abs(ev.entry - cur.entry_px) / cur.entry_px < 1e-6`. Đây là hàng rào an toàn vì exit không có khoá ngoại.
- Trade còn `cur` ở cuối nhóm thì có `status = "open"`.
- Trả về `(trades, orphans)`. Số lượng orphan hiển thị trên UI ở mục "chất lượng dữ liệu".

### 4.2 Giá dùng để tính (`PRICE_BASIS`)

| Giá trị | TP1 | Exit kết thúc |
|---|---|---|
| `recorded` (mặc định) | `price` của sự kiện `tp1_hit` | `price` của exit |
| `level` | mức `tp1` | `sl0` khi `sl_hit` chưa qua TP1; `entry_px` khi `breakeven`; `tp2` khi `tp2_hit`; `price` của exit khi `technical_reversal` |

`recorded` phản ánh đúng thứ engine thấy (giá đóng nến), vì exit được kiểm tra theo giá đóng chứ không theo high/low. `level` là trường hợp lý tưởng. UI hiển thị basis đang dùng.

### 4.3 R-multiple (LONG; SHORT đảo dấu, để sẵn cho sau này)

```
risk     = entry_px - sl0                        # > 0, nếu không thì trade invalid
f        = TP1_FRACTION if tp1_hit else 0        # mặc định 0.5
r_gross  = f * (tp1_px - entry_px) / risk + (1 - f) * (exit_px - entry_px) / risk
fee_r    = FEE_PCT/100 * (entry_px + f*tp1_px + (1-f)*exit_px) / risk
r_net    = r_gross - fee_r
outcome  = "win" nếu r_net > FLAT_BAND, "loss" nếu r_net < -FLAT_BAND, còn lại "flat"
```

Ví dụ: entry 100, sl0 95 (risk 5), TP1 chạm ở 106, sau đó hoà vốn ở 100, phí 0.1%:
`r_gross = 0.5·6/5 + 0.5·0/5 = 0.60`; `fee_r = 0.001·(100 + 53 + 50)/5 = 0.0406`; `r_net ≈ 0.56`, kết quả là `win`.

Trade đang mở: tính `r_open` như trên với `exit_px` = giá hiện tại lấy từ `hub.last_price`. Giá trị này **không** đưa vào `summarize()` (BR-6).

### 4.4 Chỉ số tổng hợp (`summarize(trades) -> dict`)

Chỉ tính trên các trade có `status == "closed"`.

| Khoá | Định nghĩa |
|---|---|
| `n` | số trade đã đóng |
| `wins`, `losses`, `flats` | đếm theo `outcome` |
| `win_rate` | `wins / (wins + losses)`, bỏ qua flat. Bằng None khi mẫu số là 0 |
| `win_rate_ci` | khoảng Wilson 95% `[lo, hi]` |
| `avg_r` | trung bình `r_net` (chính là expectancy tính theo R) |
| `sum_r` | tổng `r_net` |
| `profit_factor` | `Σ r_net>0 / |Σ r_net<0|`. Bằng None khi không có lệnh thua |
| `max_dd_r` | mức sụt sâu nhất của đường R cộng dồn, sắp theo `closed_at` |
| `max_loss_streak` | số lệnh thua liên tiếp dài nhất |
| `avg_hold_h` | thời gian giữ lệnh trung bình (giờ) |
| `tp1_rate` | tỉ lệ trade chạm TP1 |
| `by_reason` | đếm theo `exit_reason` |
| `enough` | `n >= MIN_SAMPLE` |

### 4.5 Chia nhóm (`group_by(trades, key)`)

`key` là một trong `setup`, `symbol`, `source`, `adx`, `rsi`, `weekday`, `hour`. Kết quả là `[{key, label, ...summarize()}]`, sắp theo `n` giảm dần. Mặc định ẩn các nhóm có `n < HIDE_BELOW` (5), tham số `include_small=1` để hiện.

Các khoảng: ADX `<20`, `20–25`, `25–35`, `≥35`; RSI `<40`, `40–55`, `55–70`, `≥70`. Định nghĩa trong hằng số `BUCKETS` để chỉnh ở một chỗ.

### 4.6 Lọc theo thời gian

Một trade thuộc cửa sổ `[now - days, now]` theo **`closed_at`**, vì kết quả chỉ được biết khi đóng. `prev` là cửa sổ cùng độ dài ngay trước đó, dùng để so sánh ở U1.

## 5. Cấu hình (env, đọc bởi `scorecard.load_scorecard_config()` thành `ScorecardConfig`)

| Biến | Mặc định | Ghi chú |
|---|---|---|
| `SCORECARD_FEE_PCT` | `0.1` | phí mỗi chiều (%), taker spot |
| `SCORECARD_TP1_FRACTION` | `0.5` | phần vị thế chốt ở TP1, trong khoảng [0, 1] |
| `SCORECARD_PRICE_BASIS` | `recorded` | `recorded` hoặc `level` |
| `SCORECARD_FLAT_BAND` | `0.05` | khi `|r_net|` nhỏ hơn mức này thì tính là flat |
| `SCORECARD_MIN_SAMPLE` | `20` | ngưỡng cờ "đủ mẫu" |
| `SCORECARD_HIDE_BELOW` | `5` | ẩn nhóm nhỏ trong `group_by` |
| `SCORECARD_STALE_DAYS` | `14` | đánh dấu trade mở quá lâu |
| `SCORECARD_DEFAULT_SOURCE` | `portal` | |

Mọi giá trị được trả về trong `config` của API để UI hiển thị (BRD §5, "đúng hơn đẹp").

## 6. API (`portal/scorecard.py` cung cấp `router = APIRouter(prefix="/api/scorecard")`)

### `GET /api/scorecard`

Tham số query: `days` (mặc định 30; 0 nghĩa là toàn bộ), `source` (mặc định là `SCORECARD_DEFAULT_SOURCE`; `all` để lấy mọi nguồn), `setup`, `symbol`, `group_by` (lặp được), `include_small`.

```json
{
  "generated_at": "2026-11-20T08:00:00+00:00",
  "db_path": "data/portal.db",
  "config": {"fee_pct": 0.1, "tp1_fraction": 0.5, "price_basis": "recorded", "min_sample": 20},
  "window": {"days": 30, "from": "...", "to": "..."},
  "summary": {"n": 18, "win_rate": 0.44, "win_rate_ci": [0.25, 0.66], "avg_r": 0.12, "...": "..."},
  "prev_summary": {"...": "..."},
  "groups": {"setup": [{"label": "long_breakout", "n": 10, "...": "..."}]},
  "equity": [{"t": "2026-10-21T...", "cum_r": 0.4, "symbol": "SOLUSDT"}],
  "open": [{"symbol": "ETHUSDT", "opened_at": "...", "r_open": -0.3, "stale": false}],
  "data_quality": {"orphan_exits": 0, "invalid_trades": 0, "unresolved": 2, "unscored_sources": {"bot": 9, "backfill": 24}}
}
```

### `GET /api/scorecard/trades`

Dùng cùng bộ lọc, thêm `limit` (mặc định 200, tối đa 1000). Trả về danh sách `Trade` đã serialize, sắp theo `closed_at` giảm dần, trade đang mở đứng đầu.

Cả hai endpoint đều chỉ đọc, không cần header xác nhận. Lỗi tham số trả về 422 theo pydantic hoặc FastAPI.

### Cache

`ScorecardService.trades()` giữ `(fingerprint, cfg_hash) → (trades, orphans)`. Mỗi request chỉ chạy một câu `SELECT MAX(id), COUNT(*)`. Khi signal loop ghi sự kiện mới thì fingerprint đổi và cache tự hết hạn, nên không cần hook vào poller (đáp ứng tiêu chí nghiệm thu số 5).

## 7. Giao diện (`static/index.html`, `static/app.js`)

Thêm một section `Scorecard` sau "Recent signals", cùng phong cách với các panel hiện có (JS thuần, các biến màu của `style.css`).

1. **Thanh lọc**: các nút 7d / 30d / 90d / All, dropdown nguồn và setup.
2. **Các thẻ chỉ số**: Trades, Win rate (kèm khoảng tin cậy dạng chữ nhỏ), Avg R, Profit factor, Max DD (R). Mỗi thẻ có mũi tên so với `prev_summary`. Khi `enough=false`, thẻ hiện nhãn "chưa đủ mẫu (n/20)".
3. **Đường equity theo R**: một sparkline SVG tự vẽ, giống sparkline đang dùng cho thẻ coin. Không thêm thư viện.
4. **Bảng nhóm**: tab Setup / Symbol / ADX / RSI.
5. **Bảng trade**: symbol, setup, thời gian vào và ra, lý do, R net. Bấm vào một dòng thì mở modal chart có sẵn (`/api/chart/{symbol}`).
6. **Chân trang**: dòng nhỏ ghi giả định đang dùng, đường dẫn DB và số orphan.

Đáp ứng tiêu chí nghiệm thu số 3: ở độ rộng 375px, các thẻ chỉ số xuống hàng và bảng chuyển sang cuộn ngang bên trong khung riêng.

## 8. Telegram `/score` (`telegram_control.py`)

Lệnh chỉ đọc, giống `/status`, nên không cần nút xác nhận. Thêm vào `/help` và vào bàn phím nút cố định ("📈 Kết quả").

```
📈 Scorecard (portal, R net, phí 0.1%)
7 ngày : 5 lệnh · thắng 3/5 · avg +0.31R · Σ +1.6R
30 ngày: 18 lệnh · thắng 8/18 (25–66%) · avg +0.12R · PF 1.3
Tốt nhất: long_pullback +0.4R (n=9) · Kém nhất: long_breakout −0.2R (n=9)
Đang mở: ETHUSDT −0.3R · SOLUSDT +0.8R
⚠️ chưa đủ 20 lệnh, đừng kết luận vội
```

Tham số tuỳ chọn: `/score 90`, `/score all`.

## 9. Pipeline bài tổng kết tuần (`scorecard_weekly`)

- `content/pipelines.py`: thêm `run_scorecard_weekly(cfg, telegram=None) -> str`.
  - Lấy `summary` 7 ngày của nguồn `portal`. Nếu `n == 0` thì trả về `"no closed trades this week"` và không tạo nháp.
  - Văn bản được dựng từ **template trong code**, không gọi AI, giống `signal_tracker` (BR-10). Thêm cashtag bằng `coin_tags.extract_cashtags`.
  - Ảnh là đường R cộng dồn của tuần, vẽ bằng `matplotlib` (đã có trong `requirements.txt`), có watermark qua `content/watermark.py`.
  - Gọi `approval.queue(kind=..., pipeline="scorecard_weekly", title="Kết quả tuần", text=..., items=[...])`. Nếu `approval.available()` sai thì trả về "not posted" (fail-closed, đáp ứng tiêu chí nghiệm thu số 4).
- `content/runtime_config.py`:
  - Thêm vào `PIPELINES`: `"scorecard_weekly": (lambda c: c.scorecard_weekly_enabled, lambda c: 7*24*3600, "run_scorecard_weekly")`.
  - Thêm một thẻ bật/tắt trên `/content`. Mặc định **tắt**.
- `poller.py`: thêm `("scorecard_weekly", 80)` vào danh sách `_scheduled_loop`.
- Chống trùng: `schedule_state` ghi tuần ISO (`2026-W47`) đã đăng. Nếu chạy lại trong cùng tuần thì bỏ qua.
- Bài vẫn đăng khi kết quả âm. Chủ quyết định ở bước duyệt (BRD §8).

## 10. Phương án đã cân nhắc

| Phương án | Lý do không chọn bây giờ |
|---|---|
| Bảng `signal_trade` cập nhật trong `_record_exit` | Tạo ra nguồn sự thật thứ hai và cần migration. Hữu ích khi cần join hoặc có hơn 100.000 sự kiện |
| Thêm cột `trade_id` vào `signal_event` | Phải sửa signal loop đang chạy thật. Dữ liệu cũ vẫn phải ghép theo heuristic, nên không bỏ được §4.1 |
| Replay nến 5 phút để lấy giá chạm SL/TP chính xác (như `signal_tracker`) | Tốn request Binance và chậm. Cân nhắc làm chế độ `PRICE_BASIS=replay` ở giai đoạn sau |
| Dùng `live_trade` thay cho `signal_event` | Đó là PnL tài khoản (có notional, có lệnh tay), không phải chất lượng tín hiệu |

## 11. Kiểm thử

Thêm `tests/test_scorecard.py`, dùng `unittest` của thư viện chuẩn để không thêm phụ thuộc. Chạy bằng lệnh `.venv/bin/python -m unittest discover -s tests -v` trong thư mục `modules/portal`.

| Ca | Kỳ vọng |
|---|---|
| entry → sl_hit | `r_net ≈ -1 - phí`, outcome `loss` |
| entry → tp1_hit → tp2_hit | R đúng theo công thức §4.3 với `f = 0.5` |
| entry → tp1_hit → sl_hit | `exit_reason = breakeven`, R gần bằng `0.5 · R_tp1` |
| entry → technical_reversal ở giá thấp hơn entry | outcome `loss` |
| exit có `entry` lệch | vào danh sách orphan |
| hai entry liên tiếp không có exit ở giữa | trade đầu `unresolved`, không vào `summarize` |
| entry thiếu `entry`/`stop_loss` (giống dòng bot/backfill) | `invalid` |
| entry có `stop_loss >= entry` | `invalid` |
| trade cuối nhóm chưa có exit | `open`, không có trong `summarize` |
| `summarize([])` | `n = 0`, các tỉ lệ bằng None, không lỗi chia cho 0 |
| Wilson với 0/0, 0/n, n/n | nằm trong [0, 1], không lỗi |
| `max_dd_r` trên chuỗi +1, −1, −1, +2, −3 | bằng 3 |
| Cache | fingerprint không đổi thì không tính lại; thêm một dòng thì tính lại |

Kiểm thử tích hợp: chạy `GET /api/scorecard?days=0&source=portal` trên bản sao DB thật và đối chiếu với bảng đếm ở BRD §6 (tiêu chí nghiệm thu số 1).

## 12. Triển khai và rollback

- Bản code nằm ở `modules/portal`, còn bản chạy thật ở `~/Portal_Crypto_trade_assisstance`. **Không** chạy bản code với `.env` thật song song (xem README gốc). Thử bằng một bản sao của `portal.db` và `TELEGRAM_*` để trống.
- P1 và P2 chỉ đọc dữ liệu: rollback bằng cách revert commit, không đụng tới dữ liệu.
- P3 thêm một pipeline mặc định tắt: rollback bằng cách tắt trên `/content`.

## 13. Câu hỏi còn mở

1. `TP1_FRACTION = 0.5` có khớp với cách bạn chốt lời thật không? Nếu bạn đóng toàn bộ ở TP1 thì đặt bằng 1.0.
2. Hai vị thế bị mất mà không có exit (#64, #79): có cần sửa signal loop để luôn ghi exit (ví dụ `removed` khi xoá coin khỏi watchlist) trước khi làm scorecard không? Nếu muốn chấm điểm nguồn `bot`, phần ingest của bot cũng phải lưu mức entry/SL/TP. Cả hai việc đều nằm ngoài phạm vi hiện tại.
3. Bài tuần đăng tài khoản 1, tài khoản 2 hay cả hai?
4. Đăng ngày và giờ nào (theo UTC)? Hiện `_scheduled_loop` chạy theo chu kỳ, chưa hỗ trợ "Chủ nhật 20:00". Nếu cần đúng giờ thì phải thêm một chế độ lịch mới.
