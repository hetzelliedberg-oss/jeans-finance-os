(function () {
  let lastHash = "";
  let sweeping = false;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function extractOrdersFromTable() {
    const rows = Array.from(document.querySelectorAll("table tbody tr"));
    const orders = [];
    const isCancelPage =
      window.location.pathname.includes("cancel") ||
      document.body.innerText.includes("คำสั่งซื้อถูกยกเลิก");

    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((td) => td.innerText.trim());
      if (cells.length < 6) continue;
      const joined = cells.join(" | ");
      const phoneMatch = joined.match(/0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}/);
      const trkMatch = joined.match(/[A-Z]{2}\d{9}TH|TH\d{10,}/i);
      const amtMatch = joined.match(/(\d{3,6}|\d{1,3},\d{3}|[1-9]\d?)\s*[\(\n\r\s]+(BANK|COD)\)?/i);
      const dateMatch = joined.match(/\d{1,2}\/\d{1,2}\/\d{4}(?:\s+\d{2}:\d{2})?/);
      const orderNo = cells.find((c) => /^\d{3,}$/.test(c)) || "";
      if (!orderNo && !phoneMatch) continue;

      let cname = "-";
      const phoneCellIdx = cells.findIndex((c) => /0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}/.test(c));
      if (phoneCellIdx >= 0) {
        const lines = cells[phoneCellIdx].split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        if (lines.length >= 2 && !/0[689]\d/.test(lines[0])) {
          cname = lines[0];
        } else if (phoneCellIdx > 0) {
          cname = cells[phoneCellIdx - 1];
        }
      }
      let statusCell =
        cells.find((c) =>
          /(พิมพ์ใบส่งของ|จัดส่ง|นำจ่าย|ตีกลับ|ยกเลิก|รอรับ|จ่ายเงิน COD|รับพัสดุ|ระหว่างขนส่ง|คืนผู้ส่ง)/.test(c)
        ) || "";
      if (!statusCell && isCancelPage) statusCell = "ยกเลิก/ตีกลับ";
      const payStatusCell = cells.find((c) => /(ชำระเงินแล้ว|รอชำระเงิน)/.test(c)) || "";

      orders.push({
        order_no: orderNo || `MO_${phoneMatch ? phoneMatch[0].replace(/\D/g, "") : orders.length}`,
        customer_name: cname,
        phone: phoneMatch ? phoneMatch[0] : "",
        tracking_no: trkMatch ? trkMatch[0].toUpperCase() : "",
        parcel_status: statusCell.replace(/\s+/g, " "),
        amount: amtMatch ? amtMatch[1] : "",
        payment_method: amtMatch ? amtMatch[2] : "",
        payment_status: payStatusCell,
        raw_date: dateMatch ? dateMatch[0] : "",
        order_date: dateMatch ? dateMatch[0] : "",
      });
    }
    return orders;
  }

  function ensureBadge() {
    let el = document.getElementById("ja-myorder-audit-badge");
    if (!el) {
      el = document.createElement("div");
      el.id = "ja-myorder-audit-badge";
      el.style.cssText =
        "position:fixed;bottom:18px;right:18px;z-index:2147483647;background:#0f172a;color:#fff;padding:10px 16px;border-radius:999px;font-size:13px;font-weight:700;box-shadow:0 4px 18px rgba(0,0,0,.35);cursor:pointer;font-family:sans-serif;";
      el.textContent = "🔍 Audit Factory v2: ซิงก์ 3 หน้าอัตโนมัติ (คลิกกวาดทันที)";
      el.addEventListener("click", () => {
        el.style.background = "#1d4ed8";
        el.textContent = "⏳ กำลังซิงก์ 3 หน้า (รอส่ง + สำเร็จ + ตีกลับ/ยกเลิก)...";
        chrome.runtime.sendMessage({ type: "START_3PAGE_BG_SYNC", pagesPerSection: 6, send_telegram: true });
      });
      document.body.appendChild(el);
    }
    return el;
  }

  function sendBatch(orders, sendTelegram = false) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage(
        { type: "SYNC_MYORDER_ORDERS", orders, days_back: 30, send_telegram: sendTelegram },
        (resp) => resolve(resp)
      );
    });
  }

  function clickNextPage(nextPageNum) {
    const btns = Array.from(document.querySelectorAll("button, a, li"));
    // 1. Exact numbered pagination button (e.g. "2", "3", "4", "5") — works even when '>' is an SVG icon!
    for (const b of btns) {
      if ((b.innerText || "").trim() === String(nextPageNum) && !b.disabled && !String(b.className).includes("disabled")) {
        b.click();
        return true;
      }
    }
    // 2. Fallback to '>' / '›' / aria-label next
    for (const b of btns) {
      const t = (b.innerText || "").trim();
      const aria = (b.getAttribute("aria-label") || "").toLowerCase();
      if ((t === ">" || t === "›" || aria.includes("next")) && !b.disabled && !String(b.className).includes("disabled")) {
        b.click();
        return true;
      }
    }
    return false;
  }

  async function waitForTableRows(maxWaitMs = 18000) {
    const start = Date.now();
    while (Date.now() - start < maxWaitMs) {
      if (document.querySelectorAll("table tbody tr").length > 0) return true;
      await sleep(500);
    }
    return false;
  }

  async function autoSweepPages(maxPages = 5, sendTelegram = false) {
    if (sweeping) return 0;
    sweeping = true;
    const badge = ensureBadge();
    let totalSent = 0;
    try {
      const ready = await waitForTableRows(18000);
      if (!ready) return 0;
      for (let p = 1; p <= maxPages; p++) {
        const orders = extractOrdersFromTable();
        if (orders.length) {
          badge.style.background = "#1d4ed8";
          badge.textContent = `⏳ ซิงก์หน้า ${p}/${maxPages} (${totalSent + orders.length} บิล)...`;
          await sendBatch(orders, p === maxPages && sendTelegram);
          totalSent += orders.length;
        }
        if (p < maxPages) {
          if (!clickNextPage(p + 1)) break;
          await sleep(2200);
        }
      }
      badge.style.background = "#15803d";
      badge.textContent = `✅ Audit v2.1 ซิงก์แล้ว ${totalSent} บิล (Auto ทุก 10 นาที)`;
      return totalSent;
    } finally {
      sweeping = false;
    }
  }

  async function syncNow(force = false, sendTelegram = false) {
    if (sweeping) return;
    const badge = ensureBadge();
    const orders = extractOrdersFromTable();
    if (!orders.length) return;
    const h = JSON.stringify(orders.map((o) => [o.order_no, o.tracking_no, o.parcel_status, o.payment_status]));
    if (!force && h === lastHash) return;
    lastHash = h;
    const resp = await sendBatch(orders, sendTelegram);
    if (resp && resp.ok && resp.data) {
      const c = resp.data.counts || {};
      const alerts = (c.missing_in_myorder || 0) + (c.not_shipped || 0) + (c.mismatches || 0) + (c.returned || 0);
      badge.style.background = alerts > 0 ? "#b91c1c" : "#15803d";
      badge.textContent =
        alerts > 0
          ? `🚨 ซิงก์แล้ว ${orders.length} บิล | ผิดปกติ ${alerts} (คลิกกวาด 3 หน้า)`
          : `✅ ซิงก์แล้ว ${orders.length} บิล (Auto 3 หน้าทุก 10 นาที)`;
    }
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.type === "BG_SWEEP_NOW") {
      autoSweepPages(msg.max_pages || 5, Boolean(msg.send_telegram)).then((cnt) => {
        sendResponse({ ok: true, count: cnt });
      });
      return true;
    }
  });

  ensureBadge();
  setTimeout(() => syncNow(false, false), 1500);
  setInterval(() => syncNow(false, false), 15000);
})();
