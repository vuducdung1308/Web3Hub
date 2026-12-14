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
async function sleepAlive(jobId, ms, base = 'jobs') {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    await sleep(Math.min(15000, Math.max(0, end - Date.now())));
    await chrome.runtime.getPlatformInfo();
    try { if ((await hubEvent(jobId, { type: 'beat' }, base)).stop) return true; } catch (_) { /* hub busy */ }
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

async function hubEvent(jobId, body, base = 'jobs') {
  const r = await fetch(`${HUB}/api/hub/smf/${base}/${jobId}/events`, {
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
    chrome.tabs.update(tabId, { url }).catch(e => { clearTimeout(timer); chrome.tabs.onUpdated.removeListener(onUpd); reject(e); });
  });
}

async function askTab(tabId, type, handle, fallback, maxRatio) {
  for (let i = 0; i < 6; i++) {
    try { return await chrome.tabs.sendMessage(tabId, { type, handle, maxRatio }); }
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


// ---- follow run: SMFs from the hub's list, or the Following list of one X handle (read here first) ----
const FOLLOW_GAP = [25000, 55000];     // pause after an actual follow
const SKIP_GAP = [4000, 8000];         // pause after a profile we only looked at
async function runFollow() {
  const { job } = await hubGet('/api/hub/smf/follow/current');
  if (!job || job.status !== 'running') return;
  const B = 'follow/jobs';
  let tabId = null, outcome = 'done', errors = 0;
  try {
    tabId = (await chrome.tabs.create({ url: 'about:blank', active: false })).id;
    let queue = job.queue;
    if (job.collect && !queue.length) {                                    // "following" mode: read the list first
      const src = job.collect.handle;
      await hubEvent(job.id, { type: 'note', note: `Reading @${src}'s Following list…` }, B);
      await navigate(tabId, `https://x.com/${src}/following`);
      let res = { ok: false, list: [], seen: 0, note: 'the Following page did not answer' };
      for (let i = 0; i < 6; i++) {
        try { res = await chrome.tabs.sendMessage(tabId, { type: 'smf-following', handle: src, want: job.collect.want, skip: job.collect.skip }); break; }
        catch (_) { await sleep(1000); }                                   // content script not ready yet
      }
      const ctl = await hubEvent(job.id, { type: 'queue', handles: res.list || [], seen: res.seen || 0, note: res.ok ? '' : (res.note || '') }, B);
      if (ctl.stop) return;                                                // nothing new to follow (the hub closed the run)
      queue = ctl.queue || [];
      if (await sleepAlive(job.id, rnd(SKIP_GAP), B)) { outcome = 'stopped'; queue = []; }
    }
    for (const item of queue) {
      const handle = item.handle;
      if ((await hubEvent(job.id, { type: 'current', handle }, B)).stop) { outcome = 'stopped'; break; }
      let res = { outcome: 'error', note: 'profile did not load' };
      try {
        try { await navigate(tabId, `https://x.com/${handle}`); }
        catch (e) {
          if (!/No tab/i.test(String(e && e.message))) throw e;
          tabId = (await chrome.tabs.create({ url: 'about:blank', active: false })).id;   // the tab was closed: open a new one
          await navigate(tabId, `https://x.com/${handle}`);
        }
        res = await askTab(tabId, 'smf-follow', handle, res, job.max_ratio);
      } catch (e) { res = { outcome: 'error', note: String(e && e.message || e).slice(0, 120) }; }
      const ctl = await hubEvent(job.id, { type: 'result', handle, outcome: res.outcome, note: res.note || '', followers: res.followers ?? null, following: res.following ?? null }, B);
      errors = res.outcome === 'error' ? errors + 1 : 0;
      if (res.outcome === 'blocked') { outcome = 'stopped'; break; }       // X pushed back: stop, never retry in a loop
      if (errors >= 3) { await hubEvent(job.id, { type: 'note', note: 'Three profiles in a row failed to load — paused.' }, B); outcome = 'stopped'; break; }
      if (ctl.stop) break;                                                  // the run's follow count reached, or Stop pressed
      if (await sleepAlive(job.id, rnd(['followed', 'requested', 'unconfirmed'].includes(res.outcome) ? FOLLOW_GAP : SKIP_GAP), B)) { outcome = 'stopped'; break; }
    }
  } catch (_) {
    outcome = 'stopped';
  } finally {
    try { await hubEvent(job.id, { type: outcome }, B); } catch (_) { /* hub gone */ }
    if (tabId !== null) chrome.tabs.remove(tabId).catch(() => {});
  }
}

// Runs queued from Telegram (no page to click) are picked up here, every 30 s: a follow run, or a scan the
// hub marked `pending_start` (only those: a scan that is merely "running" is never restarted from here).
chrome.alarms.create('smf-follow-poll', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== 'smf-follow-poll' || running) return;
  try {
    const f = (await hubGet('/api/hub/smf/follow/current')).job;
    if (f && f.status === 'running' && !running) {
      running = true;
      runFollow().catch(() => {}).finally(() => { running = false; });
      return;
    }
    const s = (await hubGet('/api/hub/smf/jobs/current')).job;
    if (s && s.status === 'running' && s.pending_start && !running) {
      running = true;
      runJob().catch(() => {}).finally(() => { running = false; });
    }
  } catch (_) { /* hub not running */ }
});

chrome.runtime.onMessage.addListener((msg, _sender, respond) => {
  if (msg.type === 'smf-ping') { respond({ ok: true, version: chrome.runtime.getManifest().version, running }); return; }
  if (msg.type === 'smf-follow-run') {
    if (running) { respond({ ok: true, already: true }); return; }
    running = true;
    runFollow().catch(() => {}).finally(() => { running = false; });
    respond({ ok: true, started: true });
    return;
  }
  if (msg.type === 'smf-run') {
    if (running) { respond({ ok: true, already: true }); return; }
    running = true;
    runJob().catch(() => {}).finally(() => { running = false; });
    respond({ ok: true, started: true });
  }
});
