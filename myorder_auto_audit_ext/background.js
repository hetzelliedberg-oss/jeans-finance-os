const GMA9_BASE = "https://jeans-finance-os-gma9.onrender.com/chatbot";
let syncRunning = false;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "SYNC_MYORDER_ORDERS") {
    fetch(`${GMA9_BASE}/api/myorder-audit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        orders: msg.orders || [],
        days_back: msg.days_back || 30,
        send_telegram: Boolean(msg.send_telegram),
      }),
    })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg && msg.type === "START_3PAGE_BG_SYNC") {
    run3PageBackgroundSync(msg.pagesPerSection || 5, Boolean(msg.send_telegram));
    sendResponse({ ok: true });
    return true;
  }
});

async function waitForTabComplete(tabId, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (t && t.status === "complete") return true;
    } catch (e) {
      return false;
    }
    await sleep(500);
  }
  return false;
}

async function sendSweepAndAwaitDone(tabId, maxPages, sendTelegram) {
  // Retry sendMessage up to 5 times in case content.js is still initializing
  for (let attempt = 1; attempt <= 5; attempt++) {
    try {
      const resp = await new Promise((resolve, reject) => {
        chrome.tabs.sendMessage(
          tabId,
          { type: "BG_SWEEP_NOW", max_pages: maxPages, send_telegram: sendTelegram },
          (res) => {
            if (chrome.runtime.lastError) reject(chrome.runtime.lastError);
            else resolve(res);
          }
        );
      });
      return resp;
    } catch (e) {
      await sleep(2000);
    }
  }
  return null;
}

async function run3PageBackgroundSync(pagesPerSection = 5, sendTelegram = false) {
  if (syncRunning) return;
  syncRunning = true;
  let bgTabId = null;
  try {
    const urls = [
      "https://myorder.ai/order-manage/order-complete", // คำสั่งซื้อรอจัดส่ง
      "https://myorder.ai/order-manage/order-archive",  // คำสั่งซื้อสำเร็จ
      "https://myorder.ai/order-manage/order-cancel",   // คำสั่งซื้อถูกยกเลิก / ตีกลับ
    ];
    const created = await chrome.tabs.create({ url: urls[0], active: false });
    bgTabId = created.id;

    for (let i = 0; i < urls.length; i++) {
      if (i > 0) {
        await chrome.tabs.update(bgTabId, { url: urls[i] });
      }
      await waitForTabComplete(bgTabId, 20000);
      await sleep(2500);
      // WAIT until content.js finishes ALL pages & POSTs to gma9 (never close early!)
      await sendSweepAndAwaitDone(bgTabId, pagesPerSection, sendTelegram && i === urls.length - 1);
    }
  } catch (e) {
  } finally {
    if (bgTabId) {
      chrome.tabs.remove(bgTabId).catch(() => {});
    }
    syncRunning = false;
  }
}

chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 0.5 });
chrome.alarms.create("myorder_realtime_3page", { periodInMinutes: 10 });

async function checkRemoteCommand() {
  try {
    const r = await fetch(`${GMA9_BASE}/api/myorder-command`);
    if (!r.ok) return;
    const d = await r.json();
    if (d && d.command && d.command.cmd) {
      const pages = Math.min(Number(d.command.max_pages || 6), 12);
      await run3PageBackgroundSync(pages, Boolean(d.command.send_telegram));
    }
  } catch (e) {}
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === "myorder_realtime_3page") {
    await run3PageBackgroundSync(4, false);
    return;
  }
  if (alarm.name === "myorder_cmd_poll") {
    await checkRemoteCommand();
  }
});

// Immediately check for any queued command right after reload!
checkRemoteCommand();
