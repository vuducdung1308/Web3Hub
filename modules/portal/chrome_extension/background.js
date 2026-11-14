// Binansquare Coin Card Poster — background service worker.
//
// Polls a LOCAL server (127.0.0.1:8765, started only while the bot has a post to
// make — see src/square_extension_bridge.py) every ~30s. When a job is waiting,
// opens a background tab on the user's real, already-logged-in Binance Square
// session, injects postToSquare() into it, and reports the outcome back.
//
// This exists because Binance's bot-detection blocks a Playwright-driven browser
// outright — this runs inside the user's actual Chrome instead, which isn't
// distinguishable from normal use.

const SERVER = "http://127.0.0.1:8765";
const PROFILE_URL = "https://www.binance.com/en/square/profile/ithoctrade";

chrome.alarms.create("poll", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "poll") checkForJob();
});
chrome.runtime.onInstalled.addListener(checkForJob);
chrome.runtime.onStartup.addListener(checkForJob);

async function checkForJob() {
  let job;
  try {
    const res = await fetch(`${SERVER}/pending`);
    if (!res.ok) return;
    job = await res.json();
  } catch (e) {
    return; // server only runs while a post is in flight — this is the normal case
  }
  if (!job || !job.id) return;

  const result = { id: job.id, success: false, error: null };
  let tab;
  try {
    tab = await chrome.tabs.create({ url: PROFILE_URL, active: false });
    await waitForTabLoad(tab.id);
    await sleep(1500);
    const [{ result: execResult }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: postToSquare,
      args: [job.text, job.coin_symbol],
    });
    result.success = execResult.success;
    result.error = execResult.error || null;
  } catch (e) {
    result.error = String(e);
  } finally {
    if (tab) chrome.tabs.remove(tab.id).catch(() => {});
  }

  try {
    await fetch(`${SERVER}/result`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(result),
    });
  } catch (e) {
    // server may have already timed out on its side — nothing more to do
  }
}

function waitForTabLoad(tabId) {
  return new Promise((resolve) => {
    function listener(id, info) {
      if (id === tabId && info.status === "complete") {
        chrome.tabs.onUpdated.removeListener(listener);
        resolve();
      }
    }
    chrome.tabs.onUpdated.addListener(listener);
  });
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

// Injected into the Square tab itself — runs in PAGE context, must be fully
// self-contained (no references to anything outside this function body).
function postToSquare(text, coinSymbol) {
  return new Promise(async (resolve) => {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    try {
      const trigger = document.querySelector(".news-post-button");
      if (!trigger) return resolve({ success: false, error: "trigger button not found (not logged in?)" });
      trigger.click();
      await sleep(1200);

      const editor = document.querySelector(".tiptap.ProseMirror");
      if (!editor) return resolve({ success: false, error: "editor not found" });
      editor.focus();
      const dt = new DataTransfer();
      dt.setData("text/plain", text);
      editor.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
      await sleep(800);

      if (coinSymbol) {
        const cardBtn = document.querySelector(".trade-widget-icon");
        if (cardBtn) {
          cardBtn.click();
          await sleep(700);
          const search = document.querySelector('input[placeholder="Search coin or stock"]');
          if (search) {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
            setter.call(search, coinSymbol);
            search.dispatchEvent(new Event("input", { bubbles: true }));
            await sleep(1300);
            const rows = Array.from(document.querySelectorAll("div.text-PrimaryText.text-sm.font-medium"));
            const match = rows.find((r) => r.textContent.trim().toUpperCase() === coinSymbol.toUpperCase());
            if (match) {
              match.click();
              await sleep(800);
            }
          }
        }
      }

      const buttons = Array.from(document.querySelectorAll("button")).filter((b) => b.textContent.trim() === "Post");
      const submit = buttons[buttons.length - 1];
      if (!submit) return resolve({ success: false, error: "submit button not found" });
      submit.click();

      // Poll instead of one fixed sleep+check — the toast can take a couple of
      // seconds to appear and disappears again after a few more, so a single
      // sample easily misses it either way (this caused false-negative failures
      // on posts that had actually gone through fine).
      let success = false;
      for (let i = 0; i < 10; i++) {
        await sleep(600);
        if (document.body.innerText.includes("Successfully posted")) {
          success = true;
          break;
        }
      }
      // Fallback signal: the composer modal itself closing (no more editor on
      // the page) also indicates the post went through, even if the toast was
      // missed entirely.
      if (!success && !document.querySelector(".tiptap.ProseMirror")) {
        success = true;
      }
      resolve({ success, error: success ? null : "no 'Successfully posted' toast seen and composer still open" });
    } catch (e) {
      resolve({ success: false, error: String(e) });
    }
  });
}
