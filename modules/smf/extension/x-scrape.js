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
});
