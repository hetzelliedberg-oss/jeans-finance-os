(function () {
  let lastHash = "";

  function extractOrdersFromTable() {
    const rows = Array.from(document.querySelectorAll("table tbody tr"));
    const orders = [];
    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((td) => td.innerText.trim());
      if (cells.length < 7) continue;
      const joined = cells.join(" | ");
      const phoneMatch = joined.match(/0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}/);
      const trkMatch = joined.match(/[A-Z]{2}\d{9}TH|TH\d{10,}/i);
      const amtMatch = joined.match(/([\d,]+)\s*\((BANK|COD)\)/i);
      const dateMatch = joined.match(/\d{1,2}\/\d{1,2}\/\d{4}/);
      const orderNo = cells.find((c) => /^\d{4,}$/.test(c)) || "";
      if (!orderNo && !phoneMatch) continue;

      const phoneIdx = cells.findIndex((c) => /0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}/.test(c));
      const cname = phoneIdx > 0 ? cells[phoneIdx - 1] : (cells[3] || "-");
      const statusCell = cells.find((c) => /(พิมพ์ใบส่งของ|จัดส่ง|นำจ่าย|ตีกลับ|ยกเลิก|รอรับ)/.test(c)) || "";
      const payStatusCell = cells.find((c) => /(ชำระเงินแล้ว|รอชำระเงิน)/.test(c)) || "";

      orders.push({
        order_no: orderNo || `MO_${phoneMatch ? phoneMatch[0].replace(/\D/g, "") : orders.length}`,
        customer_name: cname,
        phone: phoneMatch ? phoneMatch[0] : "",
        tracking_no: trkMatch ? trkMatch[0].toUpperCase() : "",
        parcel_status: statusCell,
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
        "position:fixed;bottom:18px;right:18px;z-index:99999;background:#0f172a;color:#fff;padding:10px 14px;border-radius:999px;font-size:12.5px;font-weight:700;box-shadow:0 4px 16px rgba(0,0,0,.25);cursor:pointer;font-family:sans-serif;";
      el.textContent = "🔍 Jeans Around Auto-Audit: รอซิงก์...";
      el.addEventListener("click", () => syncNow(true, true));
      document.body.appendChild(el);
    }
    return el;
  }

  function syncNow(force = false, sendTelegram = false) {
    const orders = extractOrdersFromTable();
    const badge = ensureBadge();
    if (!orders.length) {
      badge.textContent = "🔍 Auto-Audit: เปิดหน้าจัดการออเดอร์เพื่อซิงก์";
      return;
    }
    const h = JSON.stringify(orders.map((o) => [o.order_no, o.tracking_no, o.parcel_status, o.payment_status]));
    if (!force && h === lastHash) return;
    lastHash = h;
    badge.textContent = `⏳ กำลัง Audit ${orders.length} บิล...`;

    chrome.runtime.sendMessage(
      { type: "SYNC_MYORDER_ORDERS", orders, send_telegram: sendTelegram },
      (resp) => {
        if (resp && resp.ok && resp.data) {
          const c = resp.data.counts || {};
          const alerts = (c.missing_in_myorder || 0) + (c.not_shipped || 0) + (c.mismatches || 0) + (c.returned || 0);
          badge.style.background = alerts > 0 ? "#b91c1c" : "#15803d";
          badge.textContent =
            alerts > 0
              ? `🚨 Audit แล้ว ${orders.length} บิล | พบจุดผิดปกติ ${alerts} รายการ`
              : `✅ Auto-Audit ครบ ${orders.length} บิล (ไม่พบตกหล่น)`;
        } else {
          badge.style.background = "#92400e";
          badge.textContent = "⚠️ ซิงก์ไม่สำเร็จ (คลิกลองใหม่)";
        }
      }
    );
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "TRIGGER_SCRAPE") syncNow(true, Boolean(msg.send_telegram));
  });

  setTimeout(() => syncNow(false, false), 3000);
  setInterval(() => syncNow(false, false), 15000);
})();
