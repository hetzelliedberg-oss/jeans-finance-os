const GMA9_BASE = "https://jeans-finance-os-v3.onrender.com/chatbot";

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
  if (msg && msg.type === "SYNC_MYORDER_WALLET") {
    fetch(`${GMA9_BASE}/api/myorder-wallet-audit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rows: msg.rows || [],
        page_type: msg.page_type || "wallet",
      }),
    })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
});

// Bandwidth-saver: sync every 15 min on BOTH order-complete & order-success + remote command poll every 2 min
chrome.alarms.create("myorder_fast_sync", { periodInMinutes: 15 });
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 2 });

// Instant dual-sync the moment user reloads extension v2.9.0 (zero wait!)
chrome.runtime.onInstalled.addListener(() => {
  backgroundSyncUrl("https://myorder.ai/order-manage/order-success");
});

async function backgroundSyncUrl(targetUrl) {
  try {
    const tmpTab = await chrome.tabs.create({ url: targetUrl, active: false });
    if (!tmpTab || !tmpTab.id) return;
    const tid = tmpTab.id;
    setTimeout(() => {
      chrome.tabs.sendMessage(tid, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    }, 6500);
    setTimeout(() => {
      chrome.tabs.remove(tid).catch(() => {});
    }, 12500);
  } catch (e) {}
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  if (!tabs.length) return;

  if (alarm.name === "myorder_fast_sync") {
    let hasComplete = false;
    let hasSuccess = false;
    for (const tab of tabs) {
      const u = tab.url || "";
      if (u.includes("order-complete")) hasComplete = true;
      if (u.includes("order-success")) hasSuccess = true;
      if (tab.id) chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    }
    // Critical fix: MyOrder moves delivered/COD-paid parcels out of order-complete into order-success!
    // Auto-sync the missing page silently in an inactive background tab so Finance OS NEVER shows stale 'ค้างสาขาปลายทาง'.
    if (!hasSuccess) backgroundSyncUrl("https://myorder.ai/order-manage/order-success");
    if (!hasComplete) backgroundSyncUrl("https://myorder.ai/order-manage/order-complete");
    return;
  }
  if (alarm.name === "myorder_cmd_poll") {
    try {
      const r = await fetch(`${GMA9_BASE}/api/myorder-command`);
      if (!r.ok) return;
      const d = await r.json();
      if (d && d.command && d.command.cmd && tabs[0] && tabs[0].id) {
        chrome.tabs.sendMessage(tabs[0].id, {
          type: "DIRECT_SWEEP",
          max_pages: d.command.max_pages || 10,
          send_telegram: Boolean(d.command.send_telegram),
        }).catch(() => {});
        const hasSuccess = tabs.some((t) => (t.url || "").includes("order-success"));
        if (!hasSuccess) backgroundSyncUrl("https://myorder.ai/order-manage/order-success");
      }
    } catch (e) {}
  }
});
