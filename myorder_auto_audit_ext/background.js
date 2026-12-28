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

const URL_ORDERS = "https://myorder.ai/order-manage/order-complete";
const URL_WALLET = "https://myorder.ai/wallet/shipping-pending-payments";

// Bandwidth-saver: sync order-complete every 15 min + wallet/shipping-pending-payments every 60 min + remote command poll every 2 min
chrome.alarms.create("myorder_fast_sync", { periodInMinutes: 15 });
chrome.alarms.create("myorder_wallet_sync", { periodInMinutes: 60 });
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 2 });

// Instant reconnect when user reloads extension v2.9.4 (fixes 'Extension context invalidated'!)
chrome.runtime.onInstalled.addListener(async () => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  for (const tab of tabs) {
    if (tab.id) chrome.tabs.reload(tab.id).catch(() => {});
  }
});

async function backgroundSyncUrl(targetUrl, isWallet = false) {
  if (!targetUrl) return;
  try {
    const tmpTab = await chrome.tabs.create({ url: targetUrl, active: false });
    if (!tmpTab || !tmpTab.id) return;
    const tid = tmpTab.id;
    setTimeout(() => {
      chrome.tabs.sendMessage(tid, isWallet ? { type: "TRIGGER_SCRAPE", send_telegram: false } : { type: "DIRECT_SWEEP", max_pages: 15, send_telegram: false }).catch(() => {});
    }, 6000);
    setTimeout(() => {
      chrome.tabs.remove(tid).catch(() => {});
    }, isWallet ? 15000 : 32000);
  } catch (e) {}
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  if (!tabs.length) return;

  if (alarm.name === "myorder_fast_sync") {
    // Non-intrusive: scrape any already-open order-complete tab (if >=50 rows visible) AND always run a silent background multi-page sync so staff work is NEVER interrupted and 10-row default NEVER misses 2-5 day old deliveries!
    const completeTab = tabs.find((t) => (t.url || "").includes("order-complete"));
    if (completeTab && completeTab.id) {
      chrome.tabs.sendMessage(completeTab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    }
    backgroundSyncUrl(URL_ORDERS, false);
    return;
  }
  if (alarm.name === "myorder_wallet_sync") {
    const walletTab = tabs.find((t) => (t.url || "").includes("shipping-pending-payments"));
    if (walletTab && walletTab.id) {
      chrome.tabs.sendMessage(walletTab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    } else {
      backgroundSyncUrl(URL_WALLET, true);
    }
    return;
  }
  if (alarm.name === "myorder_cmd_poll") {
    try {
      const r = await fetch(`${GMA9_BASE}/api/myorder-command`);
      if (!r.ok) return;
      const d = await r.json();
      if (d && d.command && d.command.cmd) {
        const completeTab = tabs.find((t) => (t.url || "").includes("order-complete"));
        if (completeTab && completeTab.id) {
          chrome.tabs.sendMessage(completeTab.id, {
            type: "DIRECT_SWEEP",
            max_pages: d.command.max_pages || 10,
            send_telegram: Boolean(d.command.send_telegram),
          }).catch(() => {});
        } else {
          backgroundSyncUrl(URL_ORDERS, false);
        }
      }
    } catch (e) {}
  }
});
