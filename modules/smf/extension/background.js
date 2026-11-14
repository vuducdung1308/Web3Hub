// Web3Hub SMF Collector — drives one scan at a time in a background tab.
const HUB = 'http://127.0.0.1:8777';
const sleep = ms => new Promise(r => setTimeout(r, ms));
let running = false;

async function hubGet(path) {
  const r = await fetch(HUB + path);
  if (!r.ok) throw new Error(`${path} ${r.status}`);
  return r.json();
}

async function hubEvent(jobId, body) {
  const r = await fetch(`${HUB}/api/hub/smf/jobs/${jobId}/events`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Hub-Action': 'smf-event' },
    body: JSON.stringify(body)
  });
  if (!r.ok) throw new Error(`event ${r.status}`);
  return r.json();
}

function navigate(tabId, url) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { chrome.tabs.onUpdated.removeListener(onUpd); reject(new Error('page load timeout')); }, 30000);
    function onUpd(id, info) {
      if (id === tabId && info.status === 'complete') {
        clearTimeout(timer); chrome.tabs.onUpdated.removeListener(onUpd); resolve();
      }
    }
    chrome.tabs.onUpdated.addListener(onUpd);
    chrome.tabs.update(tabId, { url });
  });
}

async function askTab(tabId, type, handle, fallback) {
  for (let i = 0; i < 6; i++) {
    try { return await chrome.tabs.sendMessage(tabId, { type, handle }); }
    catch (_) { await sleep(1000); } // content script not ready yet
  }
  return fallback;
}
const scrapeTab = (tabId, handle) => askTab(tabId, 'smf-scrape', handle, { ok: false, stats: [], list: [] });
const countsTab = (tabId, handle) => askTab(tabId, 'smf-counts', handle, { ok: false, followers: null, following: null });

async function runEnrich(job) {
  let tabId = null;
  let outcome = 'done';
  try {
    tabId = (await chrome.tabs.create({ url: 'about:blank', active: false })).id;
    for (const handle of job.enrich_queue) {
      if ((await hubEvent(job.id, { type: 'current', handle })).stop) { outcome = 'stopped'; break; }
      let res = { ok: false, followers: null, following: null };
      try { await navigate(tabId, `https://x.com/${handle}`); res = await countsTab(tabId, handle); }
      catch (_) { /* counted as missing */ }
      const ctl = await hubEvent(job.id, { type: 'counts', handle, ok: res.ok, followers: res.followers, following: res.following });
      if (ctl.stop) { outcome = 'stopped'; break; }
      await sleep(2000 + Math.random() * 2000);
    }
  } catch (_) {
    outcome = 'stopped';
  } finally {
    try { await hubEvent(job.id, { type: outcome }); } catch (_) { /* hub gone */ }
    if (tabId !== null) chrome.tabs.remove(tabId).catch(() => {});
  }
}

async function runJob() {
  const { job } = await hubGet('/api/hub/smf/jobs/current');
  if (!job || job.status !== 'running') return;
  if (job.phase === 'enrich') return runEnrich(job);
  const queue = [[job.root, 0]];
  const seen = new Set();
  let tabId = null;
  let outcome = 'done';
  try {
    tabId = (await chrome.tabs.create({ url: 'about:blank', active: false })).id;
    while (queue.length && seen.size < job.max_profiles) {
      const [handle, depth] = queue.shift();
      if (seen.has(handle.toLowerCase())) continue;
      seen.add(handle.toLowerCase());
      if ((await hubEvent(job.id, { type: 'current', handle })).stop) { outcome = 'stopped'; break; }
      let res = { ok: false, stats: [], list: [] };
      try { await navigate(tabId, `https://x.com/${handle}`); res = await scrapeTab(tabId, handle); }
      catch (_) { /* counted as failed below */ }
      const ctl = await hubEvent(job.id, { type: 'profile', handle, depth, ok: res.ok, stats: res.stats, list: res.list, followers: res.followers, following: res.following });
      if (ctl.stop) { outcome = 'stopped'; break; }
      if (res.ok && depth + 1 < job.depth) res.list.forEach(x => queue.push([x.handle, depth + 1]));
      await sleep(2000 + Math.random() * 2000);
    }
  } catch (_) {
    outcome = 'stopped';
  } finally {
    try { await hubEvent(job.id, { type: outcome }); } catch (_) { /* hub gone */ }
    if (tabId !== null) chrome.tabs.remove(tabId).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, respond) => {
  if (msg.type === 'smf-ping') { respond({ ok: true, version: chrome.runtime.getManifest().version, running }); return; }
  if (msg.type === 'smf-run') {
    if (running) { respond({ ok: true, already: true }); return; }
    running = true;
    runJob().catch(() => {}).finally(() => { running = false; });
    respond({ ok: true, started: true });
  }
});
