(function () {
  if (window.__JEANS_SMART_BCAST_LOADED__) return;
  window.__JEANS_SMART_BCAST_LOADED__ = true;

  let running = false;
  let stopFlag = false;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const randInt = (lo, hi) => Math.floor(Math.random() * (hi - lo + 1)) + lo;
  const todayKey = () => new Date(Date.now() + 7 * 3600000).toISOString().slice(0, 10);

  const REJECT_RE = /(ไม่เอา|ไม่รับ|ยังไม่เอา|ยังไม่สะดวก|รำคาญ|อย่าทัก|ไม่ต้องทัก|เลิกส่ง|บล็อก|สแปม|ซื้อแล้ว|ได้ของแล้ว|ได้รับแล้ว)/i;
  const META_WARN_RE = /(temporarily blocked|couldn't send|failed to send|คุณถูกจำกัด|ไม่สามารถส่งข้อความ|ส่งไม่สำเร็จ)/i;

  function requestAiDraft(payload) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "AI_DRAFT", payload }, (resp) => resolve(resp || { ok: false }));
    });
  }

  async function getSentMap() {
    const k = `sent_${todayKey()}`;
    const st = await chrome.storage.local.get([k]);
    return st[k] || {};
  }

  async function markSent(nameKey) {
    const k = `sent_${todayKey()}`;
    const map = await getSentMap();
    map[nameKey] = Date.now();
    await chrome.storage.local.set({ [k]: map });
  }

  function findThreadItems() {
    // Meta Business Suite left conversation list items
    const cands = Array.from(document.querySelectorAll('[role="listitem"], [role="row"], [data-testid*="thread"], a[href*="selected_item_id"]'));
    const uniq = [];
    const seen = new Set();
    for (const el of cands) {
      const rect = el.getBoundingClientRect();
      if (rect.width < 140 || rect.width > 520 || rect.height < 40 || rect.height > 140) continue;
      if (rect.left > 450) continue;
      const txt = (el.innerText || "").trim();
      if (!txt || txt.length < 2) continue;
      const firstLine = txt.split(/\r?\n/)[0].trim();
      if (!firstLine || seen.has(firstLine)) continue;
      seen.add(firstLine);
      uniq.push({ el, name: firstLine, preview: txt.slice(0, 220) });
    }
    return uniq;
  }

  function readOpenChatContext() {
    // Read visible chat bubbles in the center pane
    const nodes = Array.from(document.querySelectorAll('[role="main"] [dir="auto"], [data-pagelet*="Inbox"] [dir="auto"]'));
    const lines = [];
    for (const n of nodes) {
      const rect = n.getBoundingClientRect();
      if (rect.left < 320 || rect.width < 20 || rect.height < 12) continue;
      const t = (n.innerText || "").trim();
      if (t && t.length >= 2 && t.length <= 500) lines.push(t);
    }
    return lines.slice(-12);
  }

  function findReplyInput() {
    const els = Array.from(document.querySelectorAll('[contenteditable="true"][role="textbox"], textarea[placeholder]'));
    return els.find((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 150 && r.height > 18 && r.left > 280;
    });
  }

  async function typeAndSendBubble(inputEl, text) {
    inputEl.focus();
    document.execCommand("selectAll", false, null);
    document.execCommand("insertText", false, text);
    inputEl.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
    await sleep(randInt(450, 900));
    inputEl.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
    await sleep(randInt(900, 1700));
  }

  function buildPanel() {
    if (document.getElementById("jeans-smart-bcast-panel")) return;
    const box = document.createElement("div");
    box.id = "jeans-smart-bcast-panel";
    Object.assign(box.style, {
      position: "fixed", right: "18px", bottom: "18px", zIndex: "999999",
      width: "320px", background: "#0f172a", color: "#f8fafc",
      border: "1px solid #334155", borderRadius: "14px", padding: "12px",
      fontFamily: "system-ui, sans-serif", fontSize: "12px",
      boxShadow: "0 12px 32px rgba(0,0,0,0.45)",
    });
    box.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <b style="color:#a5b4fc;">🧠 Jeans Smart Broadcast >24h</b>
        <span id="jsb-toggle" style="cursor:pointer;color:#94a3b8;font-size:11px;">ซ่อน</span>
      </div>
      <div id="jsb-body">
        <div style="margin-bottom:6px;">
          <label style="color:#94a3b8;font-size:11px;">โหมดส่ง (AI แต่งคำไม่ซ้ำทุกแชท):</label>
          <select id="jsb-mode" style="width:100%;margin-top:3px;padding:5px;border-radius:6px;background:#1e293b;color:#fff;border:1px solid #334155;">
            <option value="followup">🧠 AI Follow-Up แยกบริบท (ช้อนปิดการขาย)</option>
            <option value="promo">📢 โปรโมชั่น / ไลฟ์สด (AI ทักนำไม่ซ้ำ + ลิงก์)</option>
          </select>
        </div>
        <div style="margin-bottom:6px;">
          <label style="color:#94a3b8;font-size:11px;">ข้อความโปร / ลิงก์ไลฟ์ (ถ้ามี):</label>
          <textarea id="jsb-promo" rows="2" placeholder="เช่น โปรปีใหม่ลดพิเศษ หรือ ลิงก์ไลฟ์สด..." style="width:100%;margin-top:3px;padding:5px;border-radius:6px;background:#1e293b;color:#fff;border:1px solid #334155;resize:vertical;"></textarea>
        </div>
        <div style="display:flex;gap:6px;margin-bottom:8px;">
          <div style="flex:1;">
            <label style="color:#94a3b8;font-size:10px;">โควตา/วัน (ปลอดภัย ≤80)</label>
            <input id="jsb-cap" type="number" value="60" min="5" max="150" style="width:100%;padding:4px;border-radius:6px;background:#1e293b;color:#fff;border:1px solid #334155;" />
          </div>
          <div style="flex:1;">
            <label style="color:#94a3b8;font-size:10px;">หน่วงสุ่ม (วินาที/แชท)</label>
            <input id="jsb-delay" type="number" value="25" min="15" max="90" style="width:100%;padding:4px;border-radius:6px;background:#1e293b;color:#fff;border:1px solid #334155;" />
          </div>
        </div>
        <div style="display:flex;gap:6px;">
          <button id="jsb-start" style="flex:1;padding:7px;border:none;border-radius:8px;background:#4f46e5;color:#fff;font-weight:700;cursor:pointer;">▶ เริ่มบรอดแคสต์</button>
          <button id="jsb-stop" style="padding:7px 12px;border:none;border-radius:8px;background:#be123c;color:#fff;font-weight:700;cursor:pointer;">■ หยุด</button>
        </div>
        <div id="jsb-status" style="margin-top:8px;padding:6px;border-radius:6px;background:#1e293b;color:#cbd5e1;font-size:11px;line-height:1.4;">พร้อมทำงาน (4 เกราะกันแบนเปิดอยู่)</div>
      </div>
    `;
    document.body.appendChild(box);
    document.getElementById("jsb-toggle").onclick = () => {
      const b = document.getElementById("jsb-body");
      const hidden = b.style.display === "none";
      b.style.display = hidden ? "block" : "none";
      document.getElementById("jsb-toggle").textContent = hidden ? "ซ่อน" : "เปิด";
    };
    document.getElementById("jsb-stop").onclick = () => {
      stopFlag = true;
      setStatus("⛔ สั่งหยุดแล้ว กำลังจบแชทปัจจุบัน...");
    };
    document.getElementById("jsb-start").onclick = () => runBroadcastLoop();
  }

  function setStatus(msg) {
    const el = document.getElementById("jsb-status");
    if (el) el.textContent = msg;
  }

  async function runBroadcastLoop() {
    if (running) return;
    running = true;
    stopFlag = false;
    const mode = document.getElementById("jsb-mode").value;
    const promoText = (document.getElementById("jsb-promo").value || "").trim();
    const dailyCap = Math.min(Math.max(parseInt(document.getElementById("jsb-cap").value, 10) || 60, 5), 150);
    const minDelay = Math.max(parseInt(document.getElementById("jsb-delay").value, 10) || 25, 15);

    let sentTodayMap = await getSentMap();
    let sentCount = Object.keys(sentTodayMap).length;
    let skipped = 0;

    try {
      while (!stopFlag && sentCount < dailyCap) {
        const threads = findThreadItems();
        let progressed = false;
        for (const th of threads) {
          if (stopFlag || sentCount >= dailyCap) break;
          if (sentTodayMap[th.name]) continue;

          // Click thread to load full context
          th.el.click();
          await sleep(randInt(1800, 2800));

          const ctx = readOpenChatContext();
          const joinedCtx = ctx.join(" ");
          if (META_WARN_RE.test(document.body.innerText || "")) {
            setStatus("🚨 Meta แจ้งเตือนจำกัดสิทธิ์ — Auto-Stop ทันทีเพื่อความปลอดภัยของเพจ!");
            stopFlag = true;
            break;
          }
          if (REJECT_RE.test(joinedCtx)) {
            await markSent(th.name);
            sentTodayMap[th.name] = Date.now();
            skipped++;
            setStatus(`⏭️ ข้าม ${th.name} (ปฏิเสธ/ได้ของแล้ว) | ส่งแล้ว ${sentCount}/${dailyCap}`);
            continue;
          }

          setStatus(`🧠 กำลังให้ AI อ่านบริบทแชทของ ${th.name}...`);
          const ai = await requestAiDraft({
            customer_name: th.name,
            recent_messages: ctx,
            mode,
            promo_text: promoText,
          });
          if (!ai.ok || !ai.data || ai.data.action !== "SEND" || !(ai.data.bubbles || []).length) {
            await markSent(th.name);
            sentTodayMap[th.name] = Date.now();
            skipped++;
            const rsn = (ai.data && ai.data.reason) || "skip";
            setStatus(`⏭️ ข้าม ${th.name} (${rsn}) | ส่งแล้ว ${sentCount}/${dailyCap}`);
            continue;
          }

          const inputEl = findReplyInput();
          if (!inputEl) {
            setStatus(`⚠️ ไม่พบช่องพิมพ์ของ ${th.name} — ข้าม`);
            skipped++;
            continue;
          }

          for (const b of ai.data.bubbles.slice(0, 3)) {
            if (stopFlag) break;
            await typeAndSendBubble(inputEl, b);
          }

          await markSent(th.name);
          sentTodayMap[th.name] = Date.now();
          sentCount++;
          progressed = true;

          // Anti-ban: auto-break 3 min every 20 chats
          if (sentCount % 20 === 0 && sentCount < dailyCap && !stopFlag) {
            setStatus(`🛡️ พักเบรกกันแบน 3 นาที (ส่งแล้ว ${sentCount}/${dailyCap} | ข้าม ${skipped})`);
            await sleep(180000);
          } else if (!stopFlag && sentCount < dailyCap) {
            const waitSec = randInt(minDelay, minDelay + 20);
            setStatus(`✅ ส่ง ${th.name} แล้ว (${sentCount}/${dailyCap} | ข้าม ${skipped}) — รอ ${waitSec} วิ`);
            await sleep(waitSec * 1000);
          }
        }
        if (!progressed) {
          setStatus(`✅ จบรอบหน้าปัจจุบัน! ส่งสำเร็จ ${sentCount}/${dailyCap} แชท (ข้าม ${skipped}) — เลื่อนรายการแชทลงแล้วกดเริ่มต่อได้`);
          break;
        }
      }
    } finally {
      running = false;
    }
  }

  setTimeout(buildPanel, 2500);
})();
