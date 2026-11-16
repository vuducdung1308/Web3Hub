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

// ---- follow ----
// The profile's own Follow / Following button. "Who to follow" cards carry the same data-testid
// pattern, so look from the profile name outward and ignore anything inside a UserCell.
const BTN = '[data-testid$="-follow"],[data-testid$="-unfollow"]';
function headerButtons() {
  let n = document.querySelector('[data-testid="UserName"]');
  const tabs = document.querySelector('[role="tablist"]');
  while (n && n !== document.body) {
    const hits = [...n.querySelectorAll(BTN)].filter(b => !b.closest('[data-testid="UserCell"]')
      && !(tabs && (tabs.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)));
    if (hits.length) return hits;
    n = n.parentElement;
  }
  return [];
}
const isUnfollow = b => b.getAttribute('data-testid').endsWith('-unfollow');

function toastText() {
  return [...document.querySelectorAll('[data-testid="toast"],[role="alert"]')].map(e => e.textContent.trim()).filter(Boolean).join(' | ').slice(0, 160);
}

// Open profile -> decide -> (maybe) click Follow -> confirm the button changed.
// outcome: followed | requested | unconfirmed | already | skipped | gone | error | blocked
async function followProfile(handle, maxRatio) {
  const t0 = Date.now();
  while (Date.now() - t0 < 18000) {
    await sleep(700);
    if (onProfile(handle) && headerButtons().length) break;
    if (/doesn.t exist|account suspended|tài khoản không tồn tại|tài khoản đã bị đình chỉ/i.test(document.body.innerText || '')) {
      return { outcome: 'gone', note: 'account does not exist or is suspended' };
    }
  }
  if (!onProfile(handle)) return { outcome: 'error', note: 'profile did not load' };
  const buttons = headerButtons();
  if (!buttons.length) return { outcome: 'error', note: 'no Follow button on this profile (own account or blocked?)' };
  if (buttons.some(isUnfollow)) return { outcome: 'already', note: 'you already follow this account' };

  const counts = readCounts(handle);
  const extra = { followers: counts.followers, following: counts.following };
  if (counts.followers !== null && counts.following !== null &&
      (counts.following === 0 || counts.followers / counts.following >= maxRatio)) {
    return { ...extra, outcome: 'skipped', note: `ratio is now ${counts.following ? (counts.followers / counts.following).toFixed(1) : '∞'}` };
  }

  await sleep(600 + Math.random() * 900);
  buttons[0].click();
  const t1 = Date.now();
  while (Date.now() - t1 < 7000) {
    await sleep(500);
    const now = headerButtons();
    if (now.some(isUnfollow)) return { ...extra, outcome: 'followed', note: '' };
  }
  const now = headerButtons();
  const toast = toastText();
  if (now.some(b => !isUnfollow(b))) return { ...extra, outcome: 'blocked', note: toast || 'the Follow button did not change' };
  const pending = [...document.querySelectorAll('[data-testid="placementTracking"] button, [data-testid="UserName"] ~ * button')]
    .some(b => /pending|requested|chờ|yêu cầu/i.test(b.textContent));
  return { ...extra, outcome: pending ? 'requested' : 'unconfirmed', note: toast };
}

chrome.runtime.onMessage.addListener((msg, _sender, respond) => {
  if (msg && msg.type === 'smf-follow' && typeof msg.handle === 'string') {
    followProfile(msg.handle, Number(msg.maxRatio) || 2).then(respond);
    return true;
  }
  if (msg && msg.type === 'smf-scrape' && typeof msg.handle === 'string') {
    scrape(msg.handle).then(respond);
    return true;
  }
  if (msg && msg.type === 'smf-counts' && typeof msg.handle === 'string') {
    countsOnly(msg.handle).then(respond);
    return true;
  }
});
