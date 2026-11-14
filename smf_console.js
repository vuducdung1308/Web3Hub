/*
 * Quét "Top Smart Followers" (widget Kaito) trên X theo nhiều tầng — chạy trong Console của Chrome.
 *
 * Cách dùng:
 *   1. Mở https://x.com trong Chrome (đã đăng nhập X, đã cài Kaito).
 *   2. Nhấn F12 (hoặc Cmd+Option+J) → tab Console.
 *      Lần đầu Chrome có thể yêu cầu gõ "allow pasting" rồi Enter thì mới cho dán.
 *   3. Sửa 3 dòng CẤU HÌNH bên dưới, dán toàn bộ file này vào Console, nhấn Enter.
 *   4. Để yên tab X đến khi chạy xong (đừng chuyển trang trong tab đó). Có thể dùng tab khác.
 *      Khi xong, Chrome tự tải về file smf_<handle>_raw.txt.
 *   5. Dựng Excel:  Scrapling/.venv/bin/python build_smf_xlsx.py smf_<handle>_raw.txt SMF_<handle>.xlsx
 *
 * Dừng giữa chừng: gõ  SMF.stop()  trong Console → vẫn tải về phần đã quét.
 * Kaito chỉ hiển thị danh sách TOP (15–20 người), không phải toàn bộ Smart Followers.
 */

{ // khối riêng để dán lại nhiều lần không bị lỗi "already been declared"
// ===== CẤU HÌNH =====
const ROOT = 'DungMagicSquare'; // handle gốc, không có @
const DEPTH = 2;                // 1 = chỉ SMF của người gốc; 2 = thêm SMF của từng SMF đó
const MAX_PROFILES = 100;       // số profile tối đa sẽ mở
// ====================

window.SMF = (() => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const state = { stop: false, results: [], failed: [] };

  const widget = () => {
    const h = document.querySelector('div.signal-uinfo-host');
    return h && h.shadowRoot && /Total Smart/i.test(h.shadowRoot.textContent) ? h.shadowRoot : null;
  };
  const signature = () => {
    const r = widget();
    return r ? [...r.querySelectorAll('a.signal-uinfo__follower-link')].map(a => a.href).join(',') : '';
  };
  const onProfile = handle => {
    const el = document.querySelector('[data-testid="UserName"]');
    return el && el.textContent.toLowerCase().includes('@' + handle.toLowerCase());
  };

  async function scrape(handle, timeout = 20000) {
    const before = signature();
    if (location.pathname.toLowerCase() !== '/' + handle.toLowerCase()) {
      history.pushState({}, '', '/' + handle);
      dispatchEvent(new PopStateEvent('popstate', { state: {} }));
    }
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      await sleep(700);
      if (!onProfile(handle) || !widget()) continue;
      // Đợi widget đổi sang dữ liệu của profile mới (tránh đọc nhầm của profile trước)
      if (before && signature() === before && Date.now() - t0 < 6000) continue;
      await sleep(1200);
      const r = widget();
      return {
        handle, ok: true,
        stats: [...r.querySelectorAll('.signal-uinfo__xstat-label')].map(l =>
          l.textContent.trim() + ': ' + (l.nextElementSibling ? l.nextElementSibling.textContent.trim() : '')),
        list: [...r.querySelectorAll('a.signal-uinfo__follower-link')].map(a => ({
          handle: a.href.split('/').pop(), name: (a.getAttribute('aria-label') || '').replace(/[\t\n]/g, ' ')
        })),
      };
    }
    return { handle, ok: false, stats: [], list: [] };
  }

  function toText() {
    return state.results.map(r =>
      `${r.handle}|${r.depth}|${r.stats.join(';')}\n` + r.list.map(x => `${x.handle}\t${x.name}`).join('\n')
    ).join('\n\n') + '\n';
  }

  function download() {
    if (window.SMF_NO_DOWNLOAD) return; // dùng khi chạy thử
    const blob = new Blob([toText()], { type: 'text/plain;charset=utf-8' });
    const a = Object.assign(document.createElement('a'), {
      href: URL.createObjectURL(blob), download: `smf_${ROOT}_raw.txt`
    });
    document.body.appendChild(a); a.click(); a.remove();
  }

  async function run() {
    const queue = [[ROOT, 0]];
    const seen = new Set();
    console.log(`%c[SMF] Bắt đầu: @${ROOT}, ${DEPTH} tầng, tối đa ${MAX_PROFILES} profile`, 'color:#1d9bf0;font-weight:bold');
    while (queue.length && seen.size < MAX_PROFILES && !state.stop) {
      const [handle, depth] = queue.shift();
      if (seen.has(handle.toLowerCase())) continue;
      seen.add(handle.toLowerCase());
      const r = await scrape(handle);
      r.depth = depth;
      if (!r.ok) {
        state.failed.push(handle);
        console.warn(`[SMF] ${seen.size}. tầng ${depth} @${handle}: không thấy widget Kaito, bỏ qua`);
      } else {
        state.results.push(r);
        console.log(`[SMF] ${seen.size}. tầng ${depth} @${handle}: ${r.list.length} SMF`);
        if (depth + 1 < DEPTH) r.list.forEach(x => queue.push([x.handle, depth + 1]));
      }
      await sleep(2000 + Math.random() * 2000);
    }
    if (queue.length && !state.stop) console.warn(`[SMF] Dừng vì chạm MAX_PROFILES=${MAX_PROFILES}`);
    if (state.failed.length) console.warn('[SMF] Không đọc được:', state.failed.join(', '));
    if (state.results.length) download();
    console.log(`%c[SMF] Xong: ${state.results.length} profile. Đã tải smf_${ROOT}_raw.txt`, 'color:#00ba7c;font-weight:bold');
  }

  state.promise = run();
  return { state, stop() { state.stop = true; console.log('[SMF] Đang dừng sau profile hiện tại...'); }, toText };
})();
}
