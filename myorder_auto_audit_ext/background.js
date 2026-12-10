const GMA9_AUDIT_URL = "https://jeans-finance-os-gma9.onrender.com/chatbot/api/myorder-audit";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "SYNC_MYORDER_ORDERS") {
    fetch(GMA9_AUDIT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        orders: msg.orders || [],
        days_back: 3,
        send_telegram: Boolean(msg.send_telegram),
      }),
    })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
});

// Auto-trigger sync every 15 minutes on any open MyOrder tab
chrome.alarms.create("myorder_auto_sync", { periodInMinutes: 15 });
chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== "myorder_auto_sync") return;
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  for (const tab of tabs) {
    if (tab.id) {
      chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_SCRAPE", send_telegram: true }).catch(() => {});
    }
  }
});
