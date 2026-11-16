// Runs on the local hub page only. Lets the page ask the extension to start / ping.
// The page cannot pass scan parameters: the extension reads the job from the hub itself.
window.addEventListener('message', async (e) => {
  const d = e.data;
  if (e.source !== window || !d || d.hubSmf !== 'request' || !['smf-run', 'smf-ping', 'smf-follow-run'].includes(d.type)) return;
  let res;
  try { res = await chrome.runtime.sendMessage({ type: d.type }); }
  catch (err) { res = { ok: false, error: String(err) }; }
  window.postMessage({ hubSmf: 'reply', id: d.id, res }, window.location.origin);
});
