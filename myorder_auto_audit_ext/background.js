const GMA9_BASE = "https://jeans-finance-os-gma9.onrender.com/chatbot";

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "SYNC_MYORDER_ORDERS") {
    fetch(`${GMA9_BASE}/api/myorder-audit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        orders: msg.orders || [],
        days_back: msg.days_back || 45,
        send_telegram: Boolean(msg.send_telegram),
      }),
    })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
});

// Poll gma9 every 1 minute (and on alarm) for remote FULL_SWEEP commands from AI
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 0.25 });
chrome.alarms.create("myorder_auto_sync", { periodInMinutes: 15 });

chrome.alarms.onAlarm.addListener(async (alarm) => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  if (!tabs.length) return;

  if (alarm.name === "myorder_auto_sync") {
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
      if (d && d.command && d.command.cmd) {
        const targetTab = tabs[0];
        if (targetTab && targetTab.id) {
          chrome.tabs.sendMessage(targetTab.id, {
            type: "REMOTE_COMMAND",
            command: d.command,
          }).catch(() => {});
        }
      }
    } catch (e) {}
  }
});
