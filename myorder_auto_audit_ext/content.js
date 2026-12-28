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
      const amtMatch = joined.match(/(\d{1,3},\d{3}|\d{1,6})\s*[\(\n\r\s]+(BANK|COD)\)?/i);
      const dateMatch = joined.match(/\d{1,2}\/\d{1,2}\/\d{4}(?:\s+\d{2}:\d{2})?/);
      const orderNo = cells.find((c) => /^\d{3,}$/.test(c)) || "";
      if (!orderNo && !phoneMatch && !trkMatch) continue;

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

  const isWalletPage = () => (location.pathname || "").toLowerCase().includes("/wallet");

  function extractWalletRowsFromTable() {
    const rows = Array.from(document.querySelectorAll("table tbody tr"));
    const out = [];
    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((td) => td.innerText.trim());
      if (cells.length < 4) continue;
      const joined = cells.join(" | ");
      const dateMatch = joined.match(/\d{1,2}\/\d{1,2}\/\d{4}(?:[\s\r\n]+\d{2}:\d{2})?/);
      if (!dateMatch) continue;
      const dtClean = dateMatch[0].replace(/\s+/g, " ").trim();
      const descCell = cells[1] || "";
      const itemMatch = descCell.match(/(\d+)\s*รายการ/);
      const amtCell = cells[2] || "";
      const amtMatch = amtCell.match(/([+-]?\s*[\d,]+\.\d{2}|[+-]?\s*[\d,]+)/);
      const balCell = cells[3] || "";
      const balMatch = balCell.match(/([+-]?\s*[\d,]+\.\d{2}|[+-]?\s*[\d,]+)/);
      const statusCell = cells[4] || "";
      out.push({
        tx_datetime: dtClean,
        page_type: (location.pathname || "").replace(/^\/+/, ""),
        description: descCell.replace(/\s+/g, " ").trim(),
        item_count: itemMatch ? parseInt(itemMatch[1], 10) : 0,
        amount: amtMatch ? amtMatch[1].replace(/\s+/g, "") : "0",
        amount_note: amtCell.replace(/\s+/g, " ").trim(),
        balance: balMatch ? balMatch[1].replace(/\s+/g, "") : "0",
        status: statusCell.replace(/\s+/g, " ").trim(),
      });
    }
    return out;
  }

  function sendWalletBatch(rows) {
    return new Promise((resolve) => {
      if (!chrome.runtime || !chrome.runtime.id) {
        resolve({ ok: false, error: "reloaded" });
        return;
      }
      try {
        chrome.runtime.sendMessage(
          { type: "SYNC_MYORDER_WALLET", rows, page_type: (location.pathname || "").replace(/^\/+/, "") },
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

  async function autoDownloadAllWalletFiles(maxPages = 20) {
    if (sweeping) return;
    sweeping = true;
    const dlBtn = document.getElementById("ja-myorder-dl-badge");
    const seen = new Set();
    let totalDownloaded = 0;
    let prevSig = "";
    try {
      for (let p = 1; p <= maxPages; p++) {
        const trs = Array.from(document.querySelectorAll("table tbody tr"));
        const sig = trs.length ? `${trs[0].innerText.slice(0, 40)}_${trs[trs.length - 1].innerText.slice(0, 40)}` : "";
        if (!trs.length || (sig && sig === prevSig)) break;
        prevSig = sig;
        for (const tr of trs) {
          const tds = Array.from(tr.querySelectorAll("td"));
          if (tds.length < 5) continue;
          const desc = (tds[1] ? tds[1].innerText : "").replace(/\s+/g, " ").trim();
          const dt = (tds[0] ? tds[0].innerText : "").replace(/\s+/g, " ").trim();
          const lastTd = tds[tds.length - 1];
          if (!lastTd) continue;
          const clickTarget = lastTd.querySelector("button, a, [role='button'], svg, i, img, span");
          if (!clickTarget) continue;
          // Only click rows that actually have a visible download icon in the rightmost column
          const r = clickTarget.getBoundingClientRect();
          if (r.width < 6 || r.height < 6) continue;
          const key = `${dt}|${desc.slice(0, 50)}`;
          if (seen.has(key)) continue;
          seen.add(key);
          clickTarget.click();
          totalDownloaded++;
          if (dlBtn) {
            dlBtn.style.background = "#7c3aed";
            dlBtn.textContent = `📥 กำลังโหลดไฟล์หน้า ${p}... (${totalDownloaded} ไฟล์)`;
          }
          await sleep(1600);
        }
        if (p < maxPages) {
          if (!clickNextPage(p + 1)) break;
          let changed = false;
          for (let w = 0; w < 25; w++) {
            await sleep(400);
            const nextTrs = Array.from(document.querySelectorAll("table tbody tr"));
            const nextSig = nextTrs.length ? `${nextTrs[0].innerText.slice(0, 40)}_${nextTrs[nextTrs.length - 1].innerText.slice(0, 40)}` : "";
            if (nextSig && nextSig !== prevSig) {
              changed = true;
              break;
            }
          }
          if (!changed) break;
        }
      }
      if (dlBtn) {
        dlBtn.style.background = "#15803d";
        dlBtn.textContent = `✅ โหลดเสร็จ ${totalDownloaded} ไฟล์! (แจ้ง AI ตรวจได้เลย)`;
      }
    } finally {
      sweeping = false;
    }
  }

  function ensureBadge() {
    let el = document.getElementById("ja-myorder-audit-badge");
    if (!el) {
      el = document.createElement("div");
      el.id = "ja-myorder-audit-badge";
      el.style.cssText =
        "position:fixed;bottom:68px;right:18px;z-index:2147483647;background:#0f172a;color:#fff;padding:9px 15px;border-radius:999px;font-size:12.5px;font-weight:700;box-shadow:0 4px 16px rgba(0,0,0,.35);cursor:pointer;font-family:sans-serif;";
      el.textContent = isWalletPage()
        ? "💰 Audit v2.8 LIVE: คลิกกวาดค่าส่ง/COD/ห่างไกล"
        : "🤖 Audit v2.8 LIVE (Auto): คลิกกวาดทุกหน้า";
      el.addEventListener("click", () => {
        if (isWalletPage()) autoSweepWalletPages(100);
        else autoSweepPages(40, true);
      });
      document.body.appendChild(el);
    }
    if (isWalletPage() && !document.getElementById("ja-myorder-dl-badge")) {
      const dl = document.createElement("div");
      dl.id = "ja-myorder-dl-badge";
      dl.style.cssText =
        "position:fixed;bottom:112px;right:18px;z-index:2147483647;background:#6d28d9;color:#fff;padding:9px 15px;border-radius:999px;font-size:12.5px;font-weight:700;box-shadow:0 4px 16px rgba(0,0,0,.35);cursor:pointer;font-family:sans-serif;";
      dl.textContent = "📥 โหลดไฟล์ค่าส่งทั้งหมดอัตโนมัติ (คลิกเดียว)";
      dl.addEventListener("click", () => autoDownloadAllWalletFiles(20));
      document.body.appendChild(dl);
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
    // Find pagination container at the bottom (near "จำนวนแถว" or lower half of viewport)
    const allEls = Array.from(document.querySelectorAll("button, a, li"));
    const bottomEls = allEls.filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 12 && r.width < 80 && r.height > 16 && r.height < 60 && r.top > window.innerHeight * 0.55;
    });

    // 1. Try exact page number in the bottom pagination bar (searching from bottom up)
    for (let i = bottomEls.length - 1; i >= 0; i--) {
      const b = bottomEls[i];
      if ((b.innerText || "").trim() === String(nextPageNum) && !b.disabled && !String(b.className || "").includes("disabled")) {
        b.click();
        return true;
      }
    }

    // 2. Find the exact '>' (Next) button in the bottom pagination bar:
    //    MyOrder pagination layout is ALWAYS: [<<] [<] [1] [2] [3] [4] [5] [>] [>>]
    //    So find button "5" (or current page) in bottomEls, then click its parent's second-to-last button ('>')!
    const page1 = bottomEls.find((b) => /^\d+$/.test((b.innerText || "").trim()));
    if (page1 && page1.parentElement) {
      const bar = page1.parentElement.parentElement || page1.parentElement;
      const barBtns = Array.from(bar.querySelectorAll("button, a, li")).filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 12 && r.height > 16;
      });
      if (barBtns.length >= 4) {
        const nextBtn = barBtns[barBtns.length - 2]; // second-to-last is ALWAYS '>' (before '>>')
        if (nextBtn && !nextBtn.disabled && !String(nextBtn.className || "").includes("disabled")) {
          nextBtn.click();
          return true;
        }
      }
    }
    return false;
  }

  async function autoSweepPages(maxPages = 40, sendTelegram = false) {
    if (sweeping) return;
    sweeping = true;
    const badge = ensureBadge();
    let totalSent = 0;
    let prevSig = "";
    try {
      for (let p = 1; p <= maxPages; p++) {
        const orders = extractOrdersFromTable();
        const sig = orders.length ? `${orders[0].order_no}_${orders[0].tracking_no}_${orders[orders.length - 1].order_no}` : "";
        if (!orders.length || (sig && sig === prevSig)) break;
        prevSig = sig;
        badge.style.background = "#1d4ed8";
        badge.textContent = `⚡ กวาดหน้า ${p}/${maxPages} (ได้แล้ว ${totalSent + orders.length} บิล)...`;
        await sendBatch(orders, false);
        totalSent += orders.length;
        if (maxPages <= 20 && totalSent >= 300) break; // Cap auto-sweep at 300 recent bills (~5-7 days) for fast low-bandwidth sync
        if (p < maxPages) {
          if (!clickNextPage(p + 1)) break;
          // Wait up to 12s for 1000-row table to actually finish loading the next page!
          let changed = false;
          for (let w = 0; w < 30; w++) {
            await sleep(400);
            const nextOrders = extractOrdersFromTable();
            const nextSig = nextOrders.length
              ? `${nextOrders[0].order_no}_${nextOrders[0].tracking_no}_${nextOrders[nextOrders.length - 1].order_no}`
              : "";
            if (nextSig && nextSig !== prevSig) {
              changed = true;
              break;
            }
          }
          if (!changed) break;
        }
      }
      badge.style.background = "#15803d";
      badge.textContent = `✅ กวาดเสร็จ ${totalSent} บิล! (Auto Real-Time)`;
    } finally {
      sweeping = false;
    }
  }

  async function autoSweepWalletPages(maxPages = 100) {
    if (sweeping) return;
    sweeping = true;
    const badge = ensureBadge();
    let totalSent = 0;
    let prevSig = "";
    let lastFlags = 0;
    try {
      for (let p = 1; p <= maxPages; p++) {
        const rows = extractWalletRowsFromTable();
        const sig = rows.length ? `${rows[0].tx_datetime}_${rows[0].balance}_${rows[rows.length - 1].tx_datetime}_${rows[rows.length - 1].balance}` : "";
        if (!rows.length || (sig && sig === prevSig)) break;
        prevSig = sig;
        badge.style.background = "#1d4ed8";
        badge.textContent = `💰 กวาดค่าส่งหน้า ${p}/${maxPages} (${totalSent + rows.length} รายการ)...`;
        const resp = await sendWalletBatch(rows);
        if (resp && resp.ok && resp.data && resp.data.summary) {
          lastFlags = resp.data.summary.total_red_flags || 0;
        }
        totalSent += rows.length;
        if (p < maxPages) {
          if (!clickNextPage(p + 1)) break;
          let changed = false;
          for (let w = 0; w < 25; w++) {
            await sleep(350);
            const nextRows = extractWalletRowsFromTable();
            const nextSig = nextRows.length
              ? `${nextRows[0].tx_datetime}_${nextRows[0].balance}_${nextRows[nextRows.length - 1].tx_datetime}_${nextRows[nextRows.length - 1].balance}`
              : "";
            if (nextSig && nextSig !== prevSig) {
              changed = true;
              break;
            }
          }
          if (!changed) break;
        }
      }
      badge.style.background = lastFlags > 0 ? "#b91c1c" : "#15803d";
      badge.textContent =
        lastFlags > 0
          ? `🚨 กวาดค่าส่ง ${totalSent} รายการ | เจอผิดปกติ ${lastFlags} จุด!`
          : `✅ กวาดค่าส่งเสร็จ ${totalSent} รายการ!`;
    } finally {
      sweeping = false;
    }
  }

  async function syncNow(force = false, sendTelegram = false) {
    if (sweeping) return;
    const badge = ensureBadge();
    if (isWalletPage()) {
      const rows = extractWalletRowsFromTable();
      if (!rows.length) return;
      const h = JSON.stringify(rows.map((r) => [r.tx_datetime, r.amount, r.balance, r.status]));
      if (!force && h === lastHash) return;
      lastHash = h;
      const resp = await sendWalletBatch(rows);
      if (resp && resp.ok && resp.data && resp.data.summary) {
        const fl = resp.data.summary.total_red_flags || 0;
        badge.style.background = fl > 0 ? "#b91c1c" : "#15803d";
        badge.textContent =
          fl > 0
            ? `🚨 ซิงก์ค่าส่ง ${rows.length} แถว | ผิดปกติ ${fl} (คลิกกวาดทุกหน้า)`
            : `✅ ซิงก์ค่าส่ง ${rows.length} แถว (คลิกกวาดทุกหน้า)`;
      }
      return;
    }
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

  function discoverSidebarUrls() {
    try {
      const links = Array.from(document.querySelectorAll("a[href]"));
      const upd = {};
      for (const a of links) {
        const txt = (a.innerText || a.textContent || "").trim();
        const href = a.href || "";
        if (txt.includes("คำสั่งซื้อสำเร็จ") && href) upd.myorder_success_url = href;
        if (txt.includes("คำสั่งซื้อรอจัดส่ง") && href) upd.myorder_complete_url = href;
        if ((href.toLowerCase().includes("/wallet") || txt.includes("กระเป๋าเงิน")) && href) upd.myorder_wallet_url = href;
      }
      if (Object.keys(upd).length && chrome.storage && chrome.storage.local) {
        chrome.storage.local.set(upd);
      }
    } catch (e) {}
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "TRIGGER_SCRAPE") syncNow(true, Boolean(msg.send_telegram));
    if (msg && msg.type === "DIRECT_SWEEP") autoSweepPages(msg.max_pages || 3, Boolean(msg.send_telegram));
  });

  ensureBadge();
  setTimeout(() => { discoverSidebarUrls(); syncNow(true, false); }, 1500);
  setInterval(() => { discoverSidebarUrls(); syncNow(false, false); }, 12000);
})();
