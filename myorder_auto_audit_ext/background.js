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

async function waitForTabComplete(tabId, timeoutMs = 15000) {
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

async function run3PageBackgroundSync(pagesPerSection = 5, sendTelegram = false) {
  if (syncRunning) return;
  syncRunning = true;
  let bgTabId = null;
  try {
    // Open ONE quiet background tab (active: false) so we NEVER disturb the user's open tab or search filter!
    const created = await chrome.tabs.create({
      url: "https://myorder.ai/order-manage/order-complete",
      active: false,
    });
    bgTabId = created.id;

    const urls = [
      "https://myorder.ai/order-manage/order-complete", // คำสั่งซื้อรอจัดส่ง
      "https://myorder.ai/order-manage/order-archive",  // คำสั่งซื้อสำเร็จ
      "https://myorder.ai/order-manage/order-cancel",   // คำสั่งซื้อถูกยกเลิก / ตีกลับ
    ];

    for (let i = 0; i < urls.length; i++) {
      if (i > 0) {
        await chrome.tabs.update(bgTabId, { url: urls[i] });
      }
      await waitForTabComplete(bgTabId, 15000);
      await sleep(3500); // wait for SPA table rows to render
      try {
        await chrome.tabs.sendMessage(bgTabId, {
          type: "BG_SWEEP_NOW",
          max_pages: pagesPerSection,
          send_telegram: sendTelegram && i === urls.length - 1,
        });
      } catch (e) {}
      await sleep(pagesPerSection * 2200 + 2500);
    }
  } catch (e) {
  } finally {
    if (bgTabId) {
      chrome.tabs.remove(bgTabId).catch(() => {});
    }
    syncRunning = false;
  }
}

// Real-time 10-minute automatic 3-page sync + 15-second remote command polling
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 0.25 });
chrome.alarms.create("myorder_realtime_3page", { periodInMinutes: 10 });

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === "myorder_realtime_3page") {
    await run3PageBackgroundSync(4, false);
    return;
  }
  if (alarm.name === "myorder_cmd_poll") {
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
});
