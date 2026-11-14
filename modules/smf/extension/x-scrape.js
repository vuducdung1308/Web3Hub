// Runs on x.com. Reads the Kaito "Top Smart Followers" widget of the profile currently open.
const sleep = ms => new Promise(r => setTimeout(r, ms));

function widget() {
  const host = document.querySelector('div.signal-uinfo-host');
  return host && host.shadowRoot && /Total Smart/i.test(host.shadowRoot.textContent) ? host.shadowRoot : null;
}

function onProfile(handle) {
  const el = document.querySelector('[data-testid="UserName"]');
  return !!el && el.textContent.toLowerCase().includes('@' + handle.toLowerCase());
}

// X header counts in English ("12.5K", "1,234") and Vietnamese ("42,6 N" = nghìn, "1,2 Tr" = triệu,
// "1.234", "2 T" = tỷ) -> number. A suffix must not be the first letter of a following word
// ("305 Người theo dõi" has no suffix).
const SUFFIX = { K: 1e3, N: 1e3, M: 1e6, TR: 1e6, B: 1e9, T: 1e9 };
function parseCount(text) {
  const m = /(\d[\d.,]*)(?:\s*(Tr|[KMBNT])(?![\p{L}]))?/iu.exec(text || '');
  if (!m) return null;
  const mult = SUFFIX[(m[2] || '').toUpperCase()] || 1;
  const raw = m[1];
  const n = mult > 1
    ? parseFloat(raw.replace(',', '.'))
    : parseFloat(raw.replace(/[.,](?=\d{3}(?!\d))/g, '').replace(',', '.'));
  return Number.isFinite(n) ? Math.round(n * mult) : null;
}

function readCounts(handle) {
  const h = handle.toLowerCase();
  const pick = suffixes => {
    const a = [...document.querySelectorAll('a[href]')].find(x => {
      const p = x.getAttribute('href').toLowerCase().split('?')[0].replace(/\/$/, '');
      return suffixes.some(sfx => p === '/' + h + sfx);
    });
    return a ? parseCount(a.textContent) : null;
  };
  return { following: pick(['/following']), followers: pick(['/verified_followers', '/followers']) };
}

async function countsOnly(handle, timeoutMs = 15000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    await sleep(600);
    if (!onProfile(handle)) continue;
    const c = readCounts(handle);
    if (c.followers !== null && c.following !== null) return { ok: true, ...c };
  }
  return { ok: false, followers: null, following: null };
}

async function scrape(handle, timeoutMs = 22000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    await sleep(700);
    if (!onProfile(handle)) continue;
    const root = widget();
    if (!root) continue;
    await sleep(1200); // let the widget finish filling in
    const r = widget() || root;
    return {
      ok: true,
      ...readCounts(handle),
      stats: [...r.querySelectorAll('.signal-uinfo__xstat-label')].map(l =>
        l.textContent.trim() + ': ' + (l.nextElementSibling ? l.nextElementSibling.textContent.trim() : '')),
      list: [...r.querySelectorAll('a.signal-uinfo__follower-link')].map(a => ({
        handle: a.href.split('/').pop().split('?')[0],
        name: (a.getAttribute('aria-label') || '').replace(/[\t\n]/g, ' ')
      }))
    };
  }
  return { ok: false, stats: [], list: [] };
}

chrome.runtime.onMessage.addListener((msg, _sender, respond) => {
  if (msg && msg.type === 'smf-scrape' && typeof msg.handle === 'string') {
    scrape(msg.handle).then(respond);
    return true;
  }
  if (msg && msg.type === 'smf-counts' && typeof msg.handle === 'string') {
    countsOnly(msg.handle).then(respond);
    return true;
  }
});
