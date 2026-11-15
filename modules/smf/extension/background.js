// Web3Hub SMF Collector — drives one scan at a time in a background tab.
const HUB = 'http://127.0.0.1:8777';
const sleep = ms => new Promise(r => setTimeout(r, ms));
let running = false;

// Pace presets: pause between profiles, plus a longer rest every `every` profiles.
const PACE = {
  normal:    { gap: [5000, 9000],    every: 10, rest: [25000, 45000] },
  slow:      { gap: [9000, 16000],   every: 8,  rest: [40000, 80000] },
  very_slow: { gap: [18000, 30000],  every: 6,  rest: [60000, 120000] }
};
const MAX_CONSECUTIVE_FAILS = 3;
const rnd = ([lo, hi]) => lo + Math.random() * (hi - lo);

// Sleep in short chunks: touches an extension API (keeps the MV3 worker alive) and sends a
// heartbeat to the hub (keeps the job from looking stalled, and picks up a Stop request).
// Returns true if the user pressed Stop meanwhile.
async function sleepAlive(jobId, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    await sleep(Math.min(15000, Math.max(0, end - Date.now())));
    await chrome.runtime.getPlatformInfo();
    try { if ((await hubEvent(jobId, { type: 'beat' })).stop) return true; } catch (_) { /* hub busy */ }
  }
  return false;
}

// Wait between profiles; every N profiles take a longer rest; back off after failures.
function breathe(jobId, pace, doneCount, failStreak) {
  const p = PACE[pace] || PACE.slow;
  let ms = rnd(p.gap);
  if (doneCount > 0 && doneCount % p.every === 0) ms += rnd(p.rest);
  if (failStreak > 0) ms += 30000 * failStreak;
  return sleepAlive(jobId, ms);
}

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
    let done = 0, fails = 0;
    for (const handle of job.enrich_queue) {
      if ((await hubEvent(job.id, { type: 'current', handle })).stop) { outcome = 'stopped'; break; }
      let res = { ok: false, followers: null, following: null };
      try { await navigate(tabId, `https://x.com/${handle}`); res = await countsTab(tabId, handle); }
      catch (_) { await chrome.tabs.update(tabId, { url: 'about:blank' }).catch(() => {}); }
      fails = res.ok ? 0 : fails + 1;
      const ctl = await hubEvent(job.id, { type: 'counts', handle, ok: res.ok, followers: res.followers, following: res.following });
      if (ctl.stop) { outcome = 'stopped'; break; }
      if (fails >= MAX_CONSECUTIVE_FAILS) {
        await hubEvent(job.id, { type: 'note', message: 'X stopped loading profiles (rate limit?). Paused — wait 15+ minutes, then continue with a slower pace.' });
        outcome = 'stopped'; break;
      }
      done++;
      if (await breathe(job.id, job.pace, done, fails)) { outcome = 'stopped'; break; }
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
  let next = null;
  try {
    tabId = (await chrome.tabs.create({ url: 'about:blank', active: false })).id;
    let done = 0, fails = 0;
    while (queue.length && seen.size < job.max_profiles) {
      const [handle, depth] = queue.shift();
      if (seen.has(handle.toLowerCase())) continue;
      seen.add(handle.toLowerCase());
      if ((await hubEvent(job.id, { type: 'current', handle })).stop) { outcome = 'stopped'; break; }
      let res = { ok: false, stats: [], list: [] };
      try { await navigate(tabId, `https://x.com/${handle}`); res = await scrapeTab(tabId, handle); }
      catch (_) { await chrome.tabs.update(tabId, { url: 'about:blank' }).catch(() => {}); }
      fails = res.ok ? 0 : fails + 1;
      const ctl = await hubEvent(job.id, { type: 'profile', handle, depth, ok: res.ok, stats: res.stats, list: res.list, followers: res.followers, following: res.following });
      if (ctl.stop) { outcome = 'stopped'; break; }
      if (res.ok && depth + 1 < job.depth) res.list.forEach(x => queue.push([x.handle, depth + 1]));
      if (fails >= MAX_CONSECUTIVE_FAILS) {
        await hubEvent(job.id, { type: 'note', message: 'X stopped loading profiles (rate limit?). Paused — wait 15+ minutes, then continue with a slower pace.' });
        outcome = 'stopped'; break;
      }
      done++;
      if (queue.length && await breathe(job.id, job.pace, done, fails)) { outcome = 'stopped'; break; }
    }
  } catch (_) {
    outcome = 'stopped';
  } finally {
    try { next = (await hubEvent(job.id, { type: outcome })).next; } catch (_) { /* hub gone */ }
    if (tabId !== null) chrome.tabs.remove(tabId).catch(() => {});
  }
  // Depth >= 2: the hub queued the ratio lookups for the last tier — continue after a normal pause (no deeper scan).
  if (next === 'enrich' && !(await sleepAlive(job.id, rnd((PACE[job.pace] || PACE.slow).gap)))) return runJob();
  if (next === 'enrich') await hubEvent(job.id, { type: 'stopped' }).catch(() => {});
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
