"""Real-time movement watch: Telegram vs MyOrder anomalies -> OWNER-ONLY Telegram alert (never staff DMs)."""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from db import get_settings, update_setting

BKK = timezone(timedelta(hours=7))


def _owner_id() -> str:
    return (get_settings().get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()


def _send_owner(text: str) -> None:
    from telegram_notifier import _send_tg
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if tok:
        _send_tg(tok, _owner_id(), text)


def _send_gift_and_office(text: str) -> None:
    """Auto-alert กีฟ (DM + Office ลพบุรี) immediately when a parcel hits นำจ่ายไม่สำเร็จ / ค้างสาขา ≥3 วัน / ตีกลับ."""
    from telegram_notifier import _send_tg
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        return
    st = get_settings()
    targets = []
    gift_id = (st.get("TELEGRAM_ADMIN_GIFT_ID") or os.getenv("TELEGRAM_ADMIN_GIFT_ID", "")).strip()
    office_id = (os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256") or "-5519732256").strip()
    for tid in (gift_id, office_id):
        if tid and tid not in targets:
            targets.append(tid)
    for tid in targets:
        _send_tg(tok, tid, text)


def run_movement_watch() -> Dict[str, Any]:
    from myorder_audit import _get_fin_hub_path, run_audit_factory
    now = datetime.now(BKK)
    today = now.strftime("%Y-%m-%d")
    d_from_3d = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    d_from_14d = (now - timedelta(days=14)).strftime("%Y-%m-%d")
    rep = run_audit_factory(d_from_14d, today)
    b = rep.get("buckets") or {}
    st = get_settings()
    try:
        seen = set(json.loads(st.get("movement_seen") or "[]"))
    except Exception:
        seen = set()
    first_run = not seen
    new: Dict[str, List[str]] = {}
    gift_urgent: Dict[str, List[str]] = {}

    def add(cat: str, key: str, line: str, notify_gift: bool = False) -> None:
        if key in seen:
            return
        seen.add(key)
        if not first_run:
            new.setdefault(cat, []).append(line)
            if notify_gift:
                gift_urgent.setdefault(cat, []).append(line)

    for x in b.get("paid_not_shipped", []) + b.get("cod_not_shipped", []):
        if (x.get("order_date") or "") >= d_from_3d:
            try:
                age_h = (now - datetime.fromisoformat(f"{x['order_date']}T{(x.get('order_time') or '00:00')[:5]}:00").replace(tzinfo=BKK)).total_seconds() / 3600
            except Exception:
                age_h = 99
            if age_h >= 3:
                tag = "โอน" if x.get("payment_method") == "โอน" else "COD"
                add("🚨 ขายใน TG แต่ไม่มีบิล MyOrder (>3 ชม.)", f"miss:{x.get('phone')}:{x['order_date']}:{x.get('amount')}",
                    f"{x['order_date']} {x.get('order_time','')} {x.get('customer_name','')[:22]} {x.get('phone','')} ฿{x.get('amount',0):,} {tag} ({x.get('admin','')})")
    for x in b.get("myorder_issues", []):
        ps = x.get("parcel_status") or ""
        if any(k in ps for k in ("นำจ่ายไม่สำเร็จ", "พัสดุมีปัญหา", "สูญหาย", "เสียหาย", "ติดปัญหา")):
            add("📦 ติดปัญหา/นำจ่ายไม่สำเร็จ (กีฟรีบโทรตามก่อนตีกลับ!)", f"iss:{x.get('tracking_no')}:{ps}",
                f"{x.get('order_date','')} {x.get('customer_name','')[:22]} โทร {x.get('phone','')} ฿{x.get('amount',0):,} | {ps} | {x.get('tracking_no','')}", notify_gift=True)
    # Direct SQLite scan (zero egress!): catch At-Branch >=3 days, Signed COD unpaid >=5 days, and new Returns!
    try:
        con = sqlite3.connect(_get_fin_hub_path())
        con.row_factory = sqlite3.Row
        mo_rows = con.execute(
            "SELECT order_date, customer_name, phone, tracking_no, parcel_status, payment_status, amount "
            "FROM myorder_sync WHERE order_date >= ? AND tracking_no != ''",
            (d_from_14d,),
        ).fetchall()
        con.close()
        for r in mo_rows:
            trk = str(r["tracking_no"] or "").upper()
            ps = str(r["parcel_status"] or "")
            pstat = str(r["payment_status"] or "")
            od = str(r["order_date"] or "")[:10]
            try:
                age_d = (now.date() - datetime.strptime(od, "%Y-%m-%d").date()).days
            except Exception:
                age_d = 0
            if "ถึงสาขาปลายทาง" in ps and age_d >= 3:
                add("⏰ พัสดุค้างสาขาปลายทาง ≥3 วัน (กีฟรีบโทรตามก่อนตีกลับ!)", f"br3:{trk}",
                    f"{od} ({age_d}วัน) {str(r['customer_name'] or '')[:22]} โทร {r['phone'] or ''} ฿{int(r['amount'] or 0):,} | {trk}", notify_gift=True)
            elif "ตีกลับ" in ps:
                add("↩️ พัสดุตีกลับใหม่ (กีฟเช็กของเข้าโกดัง+ลงกลุ่มสินค้าตีกลับ+รับเข้า OneDrive!)", f"ret:{trk}",
                    f"{od} {str(r['customer_name'] or '')[:22]} โทร {r['phone'] or ''} ฿{int(r['amount'] or 0):,} | {trk}", notify_gift=True)
            elif "รับพัสดุ" in ps and trk.startswith("WA") and "ชำระเงินแล้ว" not in pstat and age_d >= 5:
                add("💸 เซ็นรับ COD ≥5 วันแต่เงินยังไม่เข้า (ทวง MyOrder!)", f"cod5:{trk}",
                    f"{od} ({age_d}วัน) {str(r['customer_name'] or '')[:22]} ฿{int(r['amount'] or 0):,} | {trk}", notify_gift=False)
    except Exception:
        pass
    for x in b.get("stuck_printed", []):
        if x.get("amount", 0) >= 100 and x.get("order_date", "") < (now - timedelta(days=2)).strftime("%Y-%m-%d"):
            add("🔥 พิมพ์ใบส่งแล้วค้าง >48 ชม.", f"stk:{x.get('tracking_no')}", f"{x.get('order_date')} {x.get('customer_name','')[:22]} ฿{x.get('amount',0):,} {x.get('tracking_no','')}")
    for x in b.get("payment_swaps", []):
        add("🔀 สลับโอน↔COD", f"swp:{x.get('tracking_no')}", f"{x.get('order_date')} {x.get('customer_name','')[:22]} ฿{x.get('amount',0):,} {x.get('swap_type')} {x.get('tracking_no')}")
    for x in b.get("real_underpaid", []):
        add("💸 ยอด MyOrder ต่ำกว่า TG", f"und:{x.get('order_no')}:{x.get('order_date')}", f"{x.get('order_date')} {x.get('customer_name','')[:22]} TG ฿{x.get('tg_amount',0):,} vs MO ฿{x.get('myorder_amount',0):,} ขาด ฿{x.get('shortfall',0):,}")
    for x in b.get("exchange_1baht", []):
        if x.get("order_date", "") >= today:
            add("🔄 เปิดบิล 1฿ วันนี้ (ตรวจเหตุผล+เลขพัสดุเดิม)", f"1b:{x.get('tracking_no')}", f"{x.get('customer_name','')[:22]} {x.get('phone','')} {x.get('tracking_no','')}")
    for x in b.get("exact_dups_tg", []):
        add("🔁 ลงบิลซ้ำเป๊ะใน TG", f"dup:{x.get('phone')}:{x.get('order_date')}:{x.get('amount')}", f"{x.get('order_date')} {x.get('customer_name','')[:22]} ฿{x.get('amount',0):,}")

    # 10-Pillar Omni-Fraud & Ops Red-Flag Brain (100% local SQLite, ZERO extra bandwidth!)
    try:
        from omni_red_flag_brain import scan_omni_red_flags
        fin_path = _get_fin_hub_path()
        if fin_path:
            omni = scan_omni_red_flags(fin_path, d_from_14d, today)
            ob = omni.get("buckets") or {}
            for x in ob.get("weird_cod_low", []):
                trk = x.get("tracking_no") or x.get("order_no") or ""
                is_tiny = int(x.get("amount") or 0) <= 50
                add("🚨 คีย์ COD ยอดแปลก 1–499฿ (เสี่ยงเงินหาย!)", f"wcod:{trk}:{x.get('amount')}",
                    f"{x.get('order_date','')} {str(x.get('customer_name') or '')[:22]} {x.get('phone','')} | {trk} | {x.get('reason','')}", notify_gift=is_tiny)
            for x in ob.get("weird_wb_suspicious", []):
                trk = x.get("tracking_no") or x.get("order_no") or ""
                add("🕵️ ส่งโอน 0–50฿ นอกสาขา/ไม่มีประวัติซื้อ", f"wwb:{trk}:{x.get('amount')}",
                    f"{x.get('order_date','')} {str(x.get('customer_name') or '')[:22]} {x.get('phone','')} | {trk} | {x.get('reason','')}")
            for x in ob.get("double_ship_same_day", []):
                trks = ",".join(x.get("trackings") or [])
                add("👯 ส่งของซ้ำ 2 กล่องวันเดียว (รีบเบรกก่อนตีกลับ!)", f"dship:{x.get('order_date')}:{x.get('phone')}:{x.get('box_count')}",
                    f"{x.get('order_date','')} {str(x.get('customer_name') or '')[:22]} โทร {x.get('phone','')} | {trks} | {x.get('reason','')}", notify_gift=bool(x.get("both_shipped")))
            for x in ob.get("bad_phone_or_blank", []):
                trk = x.get("tracking_no") or x.get("order_no") or ""
                add("📞 พัสดุไม่มีชื่อ/เบอร์ผิดรูปใน MyOrder", f"bph:{trk}",
                    f"{x.get('order_date','')} {str(x.get('customer_name') or '-')[:22]} | {trk} ฿{int(x.get('amount') or 0):,} | {x.get('reason','')}", notify_gift=True)
            for x in ob.get("offbook_myorder_no_tg", []):
                trk = x.get("tracking_no") or x.get("order_no") or ""
                add("🕳️ ส่งของออกไปแล้ว ≥฿500 แต่ไม่พบบิลใน TG", f"offb:{trk}",
                    f"{x.get('order_date','')} {str(x.get('customer_name') or '')[:22]} {x.get('phone','')} | {trk} ฿{int(x.get('amount') or 0):,}")
    except Exception:
        pass

    # stale-sync watchdog (extension needs Chrome open on MyOrder)
    stale_msg = ""
    try:
        con = sqlite3.connect(_get_fin_hub_path())
        last = con.execute("SELECT MAX(synced_at) FROM myorder_sync").fetchone()[0]
        con.close()
        if last and 9 <= now.hour < 22:
            ld = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            ld = ld if ld.tzinfo else ld.replace(tzinfo=timezone.utc)
            mins = (now - ld.astimezone(BKK)).total_seconds() / 60
            hour_key = now.strftime("%Y-%m-%d-%H")
            if mins > 45 and st.get("movement_stale_alert") != hour_key and not first_run:
                stale_msg = f"⏱️ <b>MyOrder ไม่ซิงก์มา {int(mins)} นาที</b> — เปิดหน้า MyOrder ใน Chrome ที่ติดตั้งส่วนขยายค้างไว้"
                update_setting("movement_stale_alert", hour_key)
    except Exception:
        pass

    update_setting("movement_seen", json.dumps(sorted(seen)[-4000:]))
    if new or stale_msg:
        parts = [f"🛰️ <b>Movement Alert {now.strftime('%d/%m %H:%M')}</b>"]
        for cat, items in new.items():
            parts.append(f"\n<b>{cat}</b> ({len(items)})")
            parts += [f"• {i}" for i in items[:12]]
            if len(items) > 12:
                parts.append(f"… และอีก {len(items) - 12}")
        if stale_msg:
            parts.append("\n" + stale_msg)
        _send_owner("\n".join(parts)[:3900])
    if gift_urgent:
        g_parts = [f"📣 <b>[แจ้งกีฟด่วน! พัสดุติดปัญหา/ค้างสาขา/ตีกลับ — {now.strftime('%d/%m %H:%M')}]</b>"]
        for cat, items in gift_urgent.items():
            g_parts.append(f"\n<b>{cat}</b> ({len(items)})")
            g_parts += [f"• {i}" for i in items[:10]]
        g_parts.append("\n⚡ <i>รีบโทรประสานลูกค้าก่อนตีกลับ + ถ้าตีกลับเช็กของเข้าโกดังและลงกลุ่มสินค้าตีกลับทันทีค่ะ</i>")
        _send_gift_and_office("\n".join(g_parts)[:3900])
    return {"ok": True, "first_run_seeded": first_run, "new": {k: len(v) for k, v in new.items()}, "gift_alerted": sum(len(v) for v in gift_urgent.values())}
