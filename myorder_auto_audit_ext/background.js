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

// Bandwidth-saver: sync every 15 min on BOTH order-complete & order-success + Wallet shipping/COD fees every 60 min + remote command poll every 2 min
chrome.alarms.create("myorder_fast_sync", { periodInMinutes: 15 });
chrome.alarms.create("myorder_wallet_sync", { periodInMinutes: 60 });
chrome.alarms.create("myorder_cmd_poll", { periodInMinutes: 2 });

// Instant reconnect + dual-sync when user reloads extension v2.9.1 (fixes 'Extension context invalidated'!)
chrome.runtime.onInstalled.addListener(async () => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  for (const tab of tabs) {
    if (tab.id) chrome.tabs.reload(tab.id).catch(() => {});
  }
  const st = await chrome.storage.local.get(["myorder_success_url"]);
  if (st && st.myorder_success_url) {
    setTimeout(() => backgroundSyncUrl(st.myorder_success_url), 4000);
  }
});

async function backgroundSyncUrl(targetUrl) {
  if (!targetUrl) return;
  try {
    const tmpTab = await chrome.tabs.create({ url: targetUrl, active: false });
    if (!tmpTab || !tmpTab.id) return;
    const tid = tmpTab.id;
    setTimeout(() => {
      chrome.tabs.sendMessage(tid, { type: "DIRECT_SWEEP", max_pages: 15, send_telegram: false }).catch(() => {});
    }, 6000);
    setTimeout(() => {
      chrome.tabs.remove(tid).catch(() => {});
    }, 32000);
  } catch (e) {}
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  const tabs = await chrome.tabs.query({ url: ["https://*.myorder.ai/*", "https://myorder.ai/*"] });
  if (!tabs.length) return;
  const st = await chrome.storage.local.get(["myorder_success_url", "myorder_complete_url"]);
  const successUrl = (st && st.myorder_success_url) || "https://myorder.ai/order-manage/order-success";
  const completeUrl = (st && st.myorder_complete_url) || "https://myorder.ai/order-manage/order-complete";

  if (alarm.name === "myorder_fast_sync") {
    let hasComplete = false;
    let hasSuccess = false;
    for (const tab of tabs) {
      const u = tab.url || "";
      if (u.includes(completeUrl.split("/").pop())) hasComplete = true;
      if (u.includes(successUrl.split("/").pop())) hasSuccess = true;
      if (tab.id) chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
    }
    if (!hasSuccess) backgroundSyncUrl(successUrl);
    if (!hasComplete) backgroundSyncUrl(completeUrl);
    return;
  }
  if (alarm.name === "myorder_wallet_sync") {
    const stW = await chrome.storage.local.get(["myorder_wallet_url"]);
    const walletUrl = (stW && stW.myorder_wallet_url) || "https://myorder.ai/wallet";
    const hasWallet = tabs.some((t) => (t.url || "").toLowerCase().includes("/wallet"));
    if (hasWallet) {
      for (const tab of tabs) {
        if ((tab.url || "").toLowerCase().includes("/wallet") && tab.id) {
          chrome.tabs.sendMessage(tab.id, { type: "TRIGGER_SCRAPE", send_telegram: false }).catch(() => {});
        }
      }
    } else {
      backgroundSyncUrl(walletUrl);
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
        const hasSuccess = tabs.some((t) => (t.url || "").includes(successUrl.split("/").pop()));
        if (!hasSuccess) backgroundSyncUrl(successUrl);
      }
    } catch (e) {}
  }
});
