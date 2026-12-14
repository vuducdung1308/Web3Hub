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
  // maxRatio >= 1e9 = "follow every SMF in the Excel" mode: no ratio check at all.
  if (maxRatio < 1e9 && counts.followers !== null && counts.following !== null &&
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

// ---- read x.com/<handle>/following ----
// Scrolls the Following list and returns up to `want` accounts the logged-in user does not follow yet
// (their button is "Follow", not "Following"), leaving out handles in `skip`. Only cells in the main
// column count: the "Who to follow" box on the right uses the same UserCell markup.
async function collectFollowing(handle, want, skip) {
  const skipSet = new Set((skip || []).map(h => String(h).toLowerCase()));
  skipSet.add(handle.toLowerCase());
  const column = () => document.querySelector('[data-testid="primaryColumn"]');
  const cells = () => [...(column() || document).querySelectorAll('[data-testid="UserCell"]')];
  const t0 = Date.now();
  while (Date.now() - t0 < 20000 && !cells().length) {
    await sleep(700);
    const text = document.body.innerText || '';
    if (/doesn.t exist|account suspended|tài khoản không tồn tại|tài khoản đã bị đình chỉ/i.test(text)) {
      return { ok: false, list: [], seen: 0, note: `@${handle} does not exist or is suspended` };
    }
  }
  if (!cells().length) {
    return { ok: false, list: [], seen: 0, note: `@${handle}'s Following list did not load (protected account, empty list, or not logged in to X?)` };
  }
  const out = new Map(), seen = new Set();
  let idle = 0;
  for (let i = 0; i < 120 && out.size < want && idle < 4; i++) {
    const before = seen.size;
    for (const cell of cells()) {
      const a = [...cell.querySelectorAll('a[href^="/"]')].find(x => /^\/[A-Za-z0-9_]{1,15}$/.test(x.getAttribute('href')));
      if (!a) continue;
      const h = a.getAttribute('href').slice(1), key = h.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      const btn = cell.querySelector(BTN);
      if (!btn || isUnfollow(btn) || skipSet.has(key)) continue;    // own account, already following, or done before
      out.set(key, { handle: h, name: (a.textContent || '').trim().slice(0, 80) });
      if (out.size >= want) break;
    }
    idle = seen.size === before ? idle + 1 : 0;                      // nothing new after a scroll: end of the list
    window.scrollBy({ top: Math.round(window.innerHeight * 0.8) });
    await sleep(1500 + Math.random() * 1200);
  }
  return { ok: true, list: [...out.values()], seen: seen.size };
}

chrome.runtime.onMessage.addListener((msg, _sender, respond) => {
  if (msg && msg.type === 'smf-following' && typeof msg.handle === 'string') {
    collectFollowing(msg.handle, Math.max(1, Math.min(500, Number(msg.want) || 20)), msg.skip).then(respond);
    return true;
  }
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
