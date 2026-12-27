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

// Bandwidth-saver: sync every 15 min on active MyOrder tab + remote command poll every 2 min (-75% egress)
chrome.alarms.create("myorder_fast_sync", { periodInMinutes: 15 });
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 2 });

chrome.alarms.onAlarm.addListener(async (alarm) => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  if (!tabs.length) return;

  if (alarm.name === "myorder_fast_sync") {
    for (const tab of tabs) {
      if (tab.id) chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    }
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
      }
    } catch (e) {}
  }
});
