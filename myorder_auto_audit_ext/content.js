(function () {
  let lastHash = "";
  let sweeping = false;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  const STATUS_RE =
    /(ยังไม่มีเลขพัสดุ|มีเลขพัสดุแล้ว|พิมพ์ใบส่งของแล้ว|พิมพ์\s*TSC\/Mini\s*ไม่สำเร็จ|สแกนรับ|ระหว่างขนส่ง|พัสดุถึงสาขาปลายทาง|รับพัสดุ|นำจ่ายไม่สำเร็จ|พัสดุมีปัญหา|พัสดุสูญหาย|พัสดุเสียหาย|พัสดุตีกลับ|รับเงิน\s*COD|จ่ายเงิน\s*COD|เลขพัสดุถูกยกเลิก|ตีกลับ|ยกเลิก)/;

  function extractOrdersFromTable() {
    const rows = Array.from(document.querySelectorAll("table tbody tr"));
    const orders = [];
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
      const statusCell = cells.find((c) => STATUS_RE.test(c)) || "";
      const payStatusCell = cells.find((c) => /(ชำระเงินแล้ว|รอชำระเงิน)/.test(c)) || "";
      // Capture SKU / หมายเหตุ cell (usually cell after phone or containing SKU/รอ/ส่ง/เปลี่ยน)
      let noteCell = "";
      if (phoneCellIdx >= 0 && phoneCellIdx + 1 < cells.length) {
        const cand = cells[phoneCellIdx + 1];
        if (cand && !STATUS_RE.test(cand) && !/(BANK|COD)/i.test(cand)) {
          noteCell = cand.replace(/\s+/g, " ").slice(0, 180);
        }
      }

      orders.push({
        order_no: orderNo || `MO_${phoneMatch ? phoneMatch[0].replace(/\D/g, "") : orders.length}`,
        customer_name: cname,
        phone: phoneMatch ? phoneMatch[0] : "",
        tracking_no: trkMatch ? trkMatch[0].toUpperCase() : "",
        parcel_status: statusCell.replace(/\s+/g, " "),
        amount: amtMatch ? amtMatch[1] : "",
        payment_method: amtMatch ? amtMatch[2] : "",
        payment_status: payStatusCell,
        note: noteCell,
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
        "position:fixed;bottom:68px;right:18px;z-index:2147483647;background:#0f172a;color:#fff;padding:9px 15px;border-radius:999px;font-size:12.5px;font-weight:700;box-shadow:0 4px 16px rgba(0,0,0,.35);cursor:pointer;font-family:sans-serif;";
      el.textContent = "⚡ Audit v2.2: คลิกกวาดทุกหน้า (ไวสุด)";
      el.addEventListener("click", () => autoSweepPages(15, true));
      document.body.appendChild(el);
    }
    return el;
  }

  function sendBatch(orders, sendTelegram = false) {
    return new Promise((resolve) => {
      if (!chrome.runtime || !chrome.runtime.id) {
        resolve({ ok: false, error: "reloaded" });
        return;
      }
      try {
        chrome.runtime.sendMessage(
          { type: "SYNC_MYORDER_ORDERS", orders, days_back: 30, send_telegram: sendTelegram },
          (resp) => {
            if (chrome.runtime.lastError) resolve({ ok: false, error: chrome.runtime.lastError.message });
            else resolve(resp);
          }
        );
      } catch (e) {
        resolve({ ok: false, error: String(e) });
      }
    });
  }

  function clickNextPage(nextPageNum) {
    const btns = Array.from(document.querySelectorAll("button, a, li"));
    for (const b of btns) {
      if ((b.innerText || "").trim() === String(nextPageNum) && !b.disabled && !String(b.className).includes("disabled")) {
        b.click();
        return true;
      }
    }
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

  async function autoSweepPages(maxPages = 15, sendTelegram = false) {
    if (sweeping) return;
    sweeping = true;
    const badge = ensureBadge();
    let totalSent = 0;
    try {
      for (let p = 1; p <= maxPages; p++) {
        const orders = extractOrdersFromTable();
        if (orders.length) {
          badge.style.background = "#1d4ed8";
          badge.textContent = `⚡ กวาดหน้า ${p}/${maxPages} (ได้แล้ว ${totalSent + orders.length} บิล)...`;
          await sendBatch(orders, p === maxPages && sendTelegram);
          totalSent += orders.length;
        }
        if (p < maxPages) {
          if (!clickNextPage(p + 1)) break;
          await sleep(1400);
        }
      }
      badge.style.background = "#15803d";
      badge.textContent = `✅ กวาดเสร็จ ${totalSent} บิล! (Auto ทุก 5 นาที)`;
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
          ? `🚨 ซิงก์แล้ว ${orders.length} บิล | ผิดปกติ ${alerts} (คลิกกวาดทุกหน้า)`
          : `✅ ซิงก์แล้ว ${orders.length} บิล (คลิกกวาดทุกหน้า)`;
    }
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "TRIGGER_SCRAPE") syncNow(true, Boolean(msg.send_telegram));
    if (msg && msg.type === "DIRECT_SWEEP") autoSweepPages(msg.max_pages || 15, Boolean(msg.send_telegram));
  });

  ensureBadge();
  setTimeout(() => syncNow(false, false), 1000);
  setInterval(() => syncNow(false, false), 12000);
})();
