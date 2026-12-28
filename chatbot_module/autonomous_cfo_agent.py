"""Autonomous 24/7 CFO & Real-Time MyOrder Audit Agent (Zero Extra Render Bandwidth/Hours).

Runs inside the existing single Render V3 service (ads_monitor_loop):
- Real-time (5m + instant on sync): movement_watch + 10-pillar Omni-Red-Flag Brain + 3-way stock check
- Scheduled Autonomous Executive CFO & Audit Briefings to Owner Telegram:
    * 12:00 BKK — Midday Pulse (live P&L, morning leaks, Gift urgent call-list)
    * 18:00 BKK — Pre-Cutoff Action Brief (unshipped orders, same-day double-ships, COD 1-5B alerts)
    * 22:30 BKK — Full End-of-Day CFO + Audit + Claim Summary (all 5 channels P&L + MyOrder Cash Flow + 10-Pillar Scoreboard)
- Automatic 6-hour Telegram Cloud DB Backup (06:00, 12:00, 18:00, 23:30)
- Automatic hourly lightweight 3-page MyOrder sweep queue (10:00-21:00 BKK) so status transitions on pages 1-3 auto-update!
"""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from db import get_settings, update_setting

BKK = timezone(timedelta(hours=7))
PUBLIC_BASE = os.getenv("PUBLIC_APP_URL", "https://jeans-finance-os-v3.onrender.com").rstrip("/")


def _ensure_backend_path() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    be = os.path.join(root, "backend")
    for p in (root, be):
        if p not in sys.path:
            sys.path.insert(0, p)


def _owner_id() -> str:
    return (get_settings().get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()


def _send_owner_tg(text: str) -> bool:
    from telegram_notifier import _send_tg
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        return False
    oid = _owner_id()
    if len(text) <= 3850:
        return bool(_send_tg(tok, oid, text))
    # Cleanly split by line breaks so detailed per-order lists never get truncated
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3800:
            if cur:
                chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    ok_any = False
    for ch in chunks[:4]:
        if _send_tg(tok, oid, ch):
            ok_any = True
    return ok_any


def _sync_ads_silently(target_date: str) -> None:
    """Refresh today's Facebook Ads spend in local SQLite before CFO briefing so P&L is 100% live."""
    try:
        _ensure_backend_path()
        from fb_ads_client import sync_fb_ads_to_db
        sync_fb_ads_to_db(target_date, target_date)
    except Exception:
        pass


def get_autonomous_status() -> Dict[str, Any]:
    """Zero-egress live health & audit status snapshot from local finance_hub.db."""
    from myorder_audit import _get_fin_hub_path
    from omni_red_flag_brain import scan_omni_red_flags

    now = datetime.now(BKK)
    today = now.strftime("%Y-%m-%d")
    d_14 = (now - timedelta(days=14)).strftime("%Y-%m-%d")
    m_start = now.strftime("%Y-%m-01")
    fin_path = _get_fin_hub_path()

    from thaipost_cloud_tracker import get_thaipost_api_key
    out: Dict[str, Any] = {
        "ok": True,
        "agent_mode": "AUTONOMOUS_24_7",
        "server_time_bkk": now.strftime("%Y-%m-%d %H:%M:%S"),
        "thaipost_cloud_enabled": bool(get_thaipost_api_key()),
        "last_thaipost_cloud_sync": get_settings().get("last_thaipost_cloud_sync") or None,
        "myorder_last_sync": None,
        "myorder_stale_mins": None,
        "myorder_total_rows": 0,
        "myorder_live_ok": False,
        "orders_today": 0,
        "orders_total": 0,
        "omni_14d": {},
        "urgent": {
            "delivery_fail": 0,
            "at_branch_3d": 0,
            "signed_cod_unpaid_5d": 0,
            "returns_month": 0,
            "claim_cod_214_month": 0.0,
        },
        "schedules": ["07:00 Ads 9-Camp", "5m Real-Time Watch", "12:00 / 18:00 / 22:30 CFO Brief", "00:00 AI Self-Upgrade"],
    }
    if not fin_path or not os.path.exists(fin_path):
        return out

    con = sqlite3.connect(fin_path, timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "myorder_sync" in tbls:
            row_mo = con.execute("SELECT MAX(synced_at), COUNT(*) FROM myorder_sync").fetchone()
            last_sync = row_mo[0] if row_mo else None
            out["myorder_last_sync"] = last_sync
            out["myorder_total_rows"] = int(row_mo[1] or 0) if row_mo else 0
            if last_sync:
                try:
                    ld = datetime.fromisoformat(str(last_sync).replace("Z", "+00:00"))
                    ld = ld if ld.tzinfo else ld.replace(tzinfo=timezone.utc)
                    mins = round((now - ld.astimezone(BKK)).total_seconds() / 60.0, 1)
                    out["myorder_stale_mins"] = mins
                    out["myorder_live_ok"] = mins <= 45 or (now.hour < 9 or now.hour >= 22)
                except Exception:
                    pass

            # Urgent operational counters (last 30 days + current month returns)
            d_30 = (now - timedelta(days=30)).strftime("%Y-%m-%d")
            u_fail = u_br3 = u_cod5 = 0
            for r in con.execute(
                "SELECT order_date, tracking_no, parcel_status, payment_status FROM myorder_sync WHERE order_date >= ? AND tracking_no != ''",
                (d_30,),
            ).fetchall():
                ps = str(r["parcel_status"] or "")
                pstat = str(r["payment_status"] or "")
                trk = str(r["tracking_no"] or "").upper()
                try:
                    age_d = (now.date() - datetime.strptime(str(r["order_date"])[:10], "%Y-%m-%d").date()).days
                except Exception:
                    age_d = 0
                if any(k in ps for k in ("นำจ่ายไม่สำเร็จ", "มีปัญหา", "สูญหาย", "เสียหาย")):
                    u_fail += 1
                elif "ถึงสาขาปลายทาง" in ps and age_d >= 3:
                    u_br3 += 1
                elif "รับพัสดุ" in ps and trk.startswith("WA") and "ชำระเงินแล้ว" not in pstat and age_d >= 5:
                    u_cod5 += 1

            ret_rows = con.execute(
                "SELECT tracking_no, amount FROM myorder_sync WHERE order_date >= ? AND parcel_status LIKE '%ตีกลับ%'",
                (m_start,),
            ).fetchall()
            claim_fee = sum(
                round(float(r["amount"] or 0) * 0.0214, 2)
                for r in ret_rows
                if str(r["tracking_no"] or "").upper().startswith("WA") and float(r["amount"] or 0) > 10
            )
            out["urgent"] = {
                "delivery_fail": u_fail,
                "at_branch_3d": u_br3,
                "signed_cod_unpaid_5d": u_cod5,
                "returns_month": len(ret_rows),
                "claim_cod_214_month": round(claim_fee, 2),
            }

            omni = scan_omni_red_flags(fin_path, d_14, today, conn=con)
            out["omni_14d"] = omni.get("counts") or {}

        if "orders" in tbls:
            out["orders_today"] = int(
                con.execute("SELECT COUNT(*) FROM orders WHERE status != 'cancelled' AND order_date = ?", (today,)).fetchone()[0] or 0
            )
            out["orders_total"] = int(
                con.execute("SELECT COUNT(*) FROM orders WHERE status != 'cancelled'").fetchone()[0] or 0
            )
    finally:
        con.close()
    return out


def build_cfo_audit_brief(slot_label: str = "Auto Brief", target_date: str = "") -> str:
    """Build executive CFO + Real-Time MyOrder Movement + 10-Pillar Omni-Red-Flag Brief."""
    from myorder_audit import _get_fin_hub_path, run_audit_factory
    from omni_red_flag_brain import scan_omni_red_flags

    now = datetime.now(BKK)
    td = target_date or now.strftime("%Y-%m-%d")
    d_14 = (now - timedelta(days=14)).strftime("%Y-%m-%d")
    _sync_ads_silently(td)

    # 1. Live P&L Consolidated (all 5 channels)
    kpi: Dict[str, Any] = {}
    try:
        _ensure_backend_path()
        from finance_engine import calculate_pnl
        kpi = calculate_pnl(td, td, "consolidated").get("kpi") or {}
    except Exception:
        pass

    # 2. Live MyOrder Audit Factory (14d) + Omni-Red-Flag Brain (14d) + Status
    st = get_autonomous_status()
    fac = run_audit_factory(d_14, td)
    fc = fac.get("counts") or {}
    fb = fac.get("buckets") or {}
    fin_path = _get_fin_hub_path()
    omni = scan_omni_red_flags(fin_path, d_14, td) if fin_path else {"counts": {}, "buckets": {}}
    oc = omni.get("counts") or {}
    ob = omni.get("buckets") or {}
    urg = st.get("urgent") or {}

    sales = float(kpi.get("sales") or 0)
    net = float(kpi.get("net_profit") or 0)
    margin = float(kpi.get("net_margin") or 0)
    ord_cnt = int(kpi.get("orders_count") or 0)
    pcs_cnt = int(kpi.get("pieces_count") or 0)
    sign = "+" if net >= 0 else ""

    lines: List[str] = [
        f"🤖 <b>AUTONOMOUS CFO & AUDIT BRIEF — {slot_label} ({td} {now.strftime('%H:%M')})</b>",
        f"💰 <b>รวมทั้งบริษัทวันนี้:</b> ฿{sales:,.0f} ({ord_cnt} บิล / {pcs_cnt} ตัว) | กำไรสุทธิ <b>{sign}฿{net:,.0f} ({margin:.1f}%)</b>",
        f"   • ออนไลน์ ฿{float(kpi.get('online_sales') or 0):,.0f} ({float(kpi.get('online_net_profit') or 0):+,.0f}) | ไลฟ์ ฿{float(kpi.get('live_sales') or 0):,.0f} ({float(kpi.get('live_net_profit') or 0):+,.0f})",
        f"   • KKC ฿{float(kpi.get('kkc_sales') or 0):,.0f} | โคราช ฿{float(kpi.get('korat_sales') or 0):,.0f} | อุดร ฿{float(kpi.get('udn_sales') or 0):,.0f}",
        "",
        f"📦 <b>MyOrder Movement & Cash Flow (ซิงก์ล่าสุด: {st.get('myorder_stale_mins') if st.get('myorder_stale_mins') is not None else '-'} นาทีที่แล้ว)</b>",
        f"   • 🚨 นำจ่ายไม่สำเร็จ: <b>{urg.get('delivery_fail', 0)}</b> | ⏰ ค้างสาขา ≥3วัน: <b>{urg.get('at_branch_3d', 0)}</b>",
        f"   • ⏳ เซ็นรับ COD ≥5วันเงินยังไม่เข้า: <b>{urg.get('signed_cod_unpaid_5d', 0)}</b>",
        f"   • ↩️ ตีกลับเดือนนี้: <b>{urg.get('returns_month', 0)}</b> บิล (เคลม COD 2.14% สะสม <b>฿{urg.get('claim_cod_214_month', 0):,.2f}</b>)",
        "",
        "🧠 <b>Omni-Red-Flag Scoreboard (14 วันล่าสุด — 0 คือสะอาด 100%)</b>",
        f"   • COD ยอดแปลก 1–499฿: <b>{oc.get('weird_cod_low', 0)}</b> | ส่งซ้ำวันเดียว: <b>{oc.get('double_ship_same_day', 0)}</b> | โอน 0–50฿ นอกสาขา: <b>{oc.get('weird_wb_suspicious', 0)}</b>",
        f"   • ไร้ชื่อ/เบอร์ผิด: <b>{oc.get('bad_phone_or_blank', 0)}</b> | ส่ง MO ไม่ลง TG: <b>{oc.get('offbook_myorder_no_tg', 0)}</b> | สลับโอน↔COD: <b>{fc.get('payment_swaps', 0)}</b>",
        f"   • TG ยังไม่เปิดบิล MO: <b>{fc.get('paid_not_shipped', 0) + fc.get('cod_not_shipped', 0)}</b> | พิมพ์ค้าง >48ชม.: <b>{fc.get('stuck_printed', 0)}</b> | ยอดขาดจริง: <b>{fc.get('real_underpaid', 0)}</b>",
    ]

    # Detailed person-by-person breakdown for EVERY active Red Flag (zero guessing, 100% live fact)
    detail_sections: List[str] = []

    def _add_sec(title: str, items: List[str]) -> None:
        if items:
            detail_sections.append(f"\n<b>{title} ({len(items)})</b>")
            detail_sections.extend(f"  • {it}" for it in items[:15])
            if len(items) > 15:
                detail_sections.append(f"  … อีก {len(items) - 15} รายการ (ดูครบใน Excel)")

    # Query exact live urgent rows from myorder_sync so names/trackings match the exact scoreboard counts
    fail_rows, branch_rows, cod_unpaid_rows = [], [], []
    if fin_path and os.path.exists(fin_path):
        try:
            con = sqlite3.connect(fin_path, timeout=10.0)
            con.row_factory = sqlite3.Row
            d3 = (now - timedelta(days=3)).strftime("%Y-%m-%d")
            d5 = (now - timedelta(days=5)).strftime("%Y-%m-%d")
            for r in con.execute(
                "SELECT order_date, customer_name, phone, tracking_no, amount, parcel_status "
                "FROM myorder_sync WHERE order_date >= ? AND (parcel_status LIKE '%ไม่สำเร็จ%' OR parcel_status LIKE '%มีปัญหา%') ORDER BY order_date DESC",
                ((now - timedelta(days=30)).strftime("%Y-%m-%d"),),
            ).fetchall():
                fail_rows.append(f"{r['order_date']} {r['customer_name']} {r['phone']} | {r['tracking_no']} ฿{float(r['amount'] or 0):,.0f} ({r['parcel_status']})")
            for r in con.execute(
                "SELECT order_date, customer_name, phone, tracking_no, amount, parcel_status "
                "FROM myorder_sync WHERE order_date >= ? AND order_date <= ? AND parcel_status LIKE '%ถึงสาขาปลายทาง%' ORDER BY order_date ASC",
                ((now - timedelta(days=30)).strftime("%Y-%m-%d"), d3),
            ).fetchall():
                branch_rows.append(f"{r['order_date']} {r['customer_name']} {r['phone']} | {r['tracking_no']} ฿{float(r['amount'] or 0):,.0f}")
            for r in con.execute(
                "SELECT order_date, customer_name, phone, tracking_no, amount, parcel_status, payment_status "
                "FROM myorder_sync WHERE order_date >= ? AND order_date <= ? AND (payment_method LIKE '%COD%' OR tracking_no LIKE 'WA%') "
                "AND parcel_status LIKE '%รับพัสดุ%' AND parcel_status NOT LIKE '%จ่ายเงิน%' AND COALESCE(payment_status,'') NOT LIKE '%ชำระแล้ว%' ORDER BY order_date ASC",
                ((now - timedelta(days=45)).strftime("%Y-%m-%d"), d5),
            ).fetchall():
                cod_unpaid_rows.append(f"{r['order_date']} {r['customer_name']} {r['phone']} | {r['tracking_no']} ฿{float(r['amount'] or 0):,.0f}")
            con.close()
        except Exception:
            pass

    _add_sec("🚨 นำจ่ายไม่สำเร็จ/มีปัญหา (รีบโทรด่วน)", fail_rows)
    _add_sec("⏰ ค้างสาขาปลายทาง ≥3 วัน", branch_rows)
    _add_sec("⏳ เซ็นรับ COD ≥5 วันเงินยังไม่เข้า", cod_unpaid_rows)
    _add_sec("💸 COD ยอดแปลก 1–499฿", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} | {x.get('tracking_no')} ฿{x.get('amount')} — {x.get('reason','')}"
        for x in (ob.get("weird_cod_low") or [])
    ])
    _add_sec("👯 ส่งซ้ำวันเดียว/ข้ามวัน", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} ({','.join(x.get('trackings') or [])}) — {x.get('reason','')}"
        for x in ((ob.get("double_ship_same_day") or []) + (ob.get("double_ship_next_day") or []))
    ])
    _add_sec("🕵️ โอน 0–50฿ นอกสาขา (0 ประวัติซื้อ)", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} | {x.get('tracking_no')} ฿{x.get('amount')} — {x.get('reason','')}"
        for x in (ob.get("weird_wb_suspicious") or [])
    ])
    _add_sec("🕳️ ส่ง MyOrder ไม่ลง TG", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} | {x.get('tracking_no')} ฿{x.get('amount')} ({x.get('parcel_status','')})"
        for x in (ob.get("offbook_myorder_no_tg") or [])
    ])
    _add_sec("🔀 สลับโอน ↔ COD", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} | {x.get('tracking_no','')} ฿{x.get('amount', x.get('tg_sales', 0))} (TG:{x.get('tg_pay','')} → MO:{x.get('mo_pay','')})"
        for x in (fb.get("payment_swaps") or [])
    ])
    _add_sec("🧾 TG ยังไม่เปิดบิล MO", [
        f"{x.get('order_date')} [{x.get('admin') or x.get('sender_name') or '-'}] {x.get('customer_name')} {x.get('phone')} | {x.get('payment_method','')} ฿{x.get('total_sales', x.get('amount', 0))}"
        for x in ((fb.get("paid_not_shipped") or []) + (fb.get("cod_not_shipped") or []))
    ])
    _add_sec("🖨️ พิมพ์ค้างไม่ส่ง >48 ชม.", [
        f"{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} | {x.get('tracking_no','-')} ฿{x.get('amount', 0)}"
        for x in (fb.get("stuck_printed") or [])
    ])

    if detail_sections:
        lines.extend(detail_sections)

    lines.append("")
    lines.append(f"🌐 ดูรายบิลสด: {PUBLIC_BASE}/")
    lines.append(f"📥 โหลด Excel 4 ชีต: {PUBLIC_BASE}/chatbot/api/audit-factory/export-claim.xlsx?year={now.year}")
    return "\n".join(lines)


def run_full_autonomous_cycle_now(send_telegram: bool = True, slot_label: str = "On-Demand") -> Dict[str, Any]:
    """Run 24/7 Cloud Thailand Post sync + movement_watch + 3-way stock check + executive CFO brief immediately."""
    tp_res: Dict[str, Any] = {}
    try:
        from thaipost_cloud_tracker import sync_active_parcels_from_thaipost
        tp_res = sync_active_parcels_from_thaipost(force=True)
    except Exception:
        pass
    from movement_watch import run_movement_watch
    mw = run_movement_watch()
    try:
        from stock_3way_audit import check_stock_3way_realtime
        check_stock_3way_realtime()
    except Exception:
        pass
    brief = build_cfo_audit_brief(slot_label=slot_label)
    sent = _send_owner_tg(brief) if send_telegram else False
    return {"ok": True, "sent_telegram": sent, "thaipost_sync": tp_res, "movement_watch": mw, "status": get_autonomous_status(), "brief_preview": brief[:1200]}


def check_and_run_autonomous_schedules() -> Dict[str, Any]:
    """Called every 5 min from ads_monitor_loop (24/7 cloud). Zero duplicate sends across restarts."""
    now = datetime.now(BKK)
    td = now.strftime("%Y-%m-%d")
    st = get_settings()
    actions: List[str] = []

    # 0. Cloud-Direct 24/7 Thailand Post Tracking Sync (runs even when ALL PCs are OFF; self-throttled to 30m)
    try:
        from thaipost_cloud_tracker import sync_active_parcels_from_thaipost
        tp = sync_active_parcels_from_thaipost(force=False)
        if tp.get("updated"):
            actions.append(f"thaipost_updated:{tp['updated']}")
    except Exception:
        pass

    # 1. Three Daily Autonomous CFO & Audit Briefings: 12:00, 18:00, 22:30 BKK
    slots = [
        ("1200", "☀️ เที่ยง 12:00", now.hour == 12 and now.minute < 15),
        ("1800", "🌆 เย็น 18:00", now.hour == 18 and now.minute < 15),
        ("2230", "🌙 ปิดวัน 22:30", now.hour == 22 and 30 <= now.minute < 45),
    ]
    for code, label, due in slots:
        key = f"cfo_brief_{td}_{code}"
        if due and st.get("last_cfo_brief_key") != key and st.get(key) != "1":
            update_setting(key, "1")
            update_setting("last_cfo_brief_key", key)
            brief = build_cfo_audit_brief(slot_label=label, target_date=td)
            if _send_owner_tg(brief):
                actions.append(f"cfo_brief:{code}")

    # 1b. Separated Red-Flag Cards 4x/day (09:30 / 13:00 / 16:30 / 20:30 BKK) -> Owner DM ONLY (with Admin Blame!)
    rf_slots = [
        ("0930", now.hour == 9 and 30 <= now.minute < 45),
        ("1300", now.hour == 13 and now.minute < 15),
        ("1630", now.hour == 16 and 30 <= now.minute < 45),
        ("2030", now.hour == 20 and 30 <= now.minute < 45),
    ]
    for rcode, rdue in rf_slots:
        rkey = f"rf_cards_{td}_{rcode}"
        if rdue and st.get(rkey) != "1":
            update_setting(rkey, "1")
            try:
                from myorder_audit import _get_fin_hub_path, run_audit_factory
                from omni_red_flag_brain import scan_omni_red_flags
                d14 = (now - timedelta(days=14)).strftime("%Y-%m-%d")
                fp = _get_fin_hub_path()
                om = scan_omni_red_flags(fp, d14, td) if fp else {"counts": {}, "buckets": {}}
                oc = om.get("counts") or {}
                ob = om.get("buckets") or {}
                af = run_audit_factory(d14, td)
                ac = af.get("counts") or {}
                ab = af.get("buckets") or {}
                c1 = [
                    f"🚨 <b>[RED FLAG แยกหมวด — ส่งซ้ำ/ยอดแปลก/สลับจ่าย/ตัวคนผิด {td} {now.strftime('%H:%M')}]</b>",
                    f"• 👯 ส่งซ้ำวันเดียว: <b>{oc.get('double_ship_same_day',0)}</b> | ส่งซ้ำข้ามวัน (+1..3วัน): <b>{oc.get('double_ship_next_day',0)}</b>",
                    f"• 💸 COD 1–499฿: <b>{oc.get('weird_cod_low',0)}</b> | โอน 0–50฿ นอกสาขา/ไร้ประวัติ: <b>{oc.get('weird_wb_suspicious',0)}</b> | สลับโอน↔COD: <b>{ac.get('payment_swaps',0)}</b>",
                    f"• 🖨️ พิมพ์ค้าง >48ชม.: <b>{ac.get('stuck_printed',0)}</b> | TG ไม่ลง MO: <b>{ac.get('paid_not_shipped',0)+ac.get('cod_not_shipped',0)}</b> | ไร้ชื่อ/เบอร์: <b>{oc.get('bad_phone_or_blank',0)}</b>",
                ]
                # Rolling 4-day TG -> MyOrder daily fulfillment reconciliation (e.g. Dec 25, 26, 27, 28)
                d4_rows = (af.get("daily_breakdown") or [])[:4]
                if d4_rows:
                    c1.append("<b>📊 เทียบส่งรายวัน 4 วันล่าสุด (TG → MyOrder):</b>")
                    for dr in d4_rows:
                        pct_d = round(dr["matched"] / dr["tg_orders"] * 100) if dr.get("tg_orders") else 100
                        c1.append(f"  • {dr['date']}: TG {dr.get('tg_orders',0)} → MO {dr.get('my_orders',0)} | ตรงกัน {dr.get('matched',0)} ({pct_d}%) | ขาด {dr.get('missing',0)}")
                if ac.get("extra_in_myorder", 0):
                    c1.append(f"  • 🕳️ ส่งใน MyOrder แต่ไม่มีใน TG (14วัน): <b>{ac.get('extra_in_myorder',0)}</b> บิล")
                for x in (ob.get("double_ship_same_day") or [])[:4]:
                    c1.append(f"  ↳ ซ้ำวันเดียว: {x.get('order_date')} {x.get('customer_name')} {x.get('phone')} ({','.join(x.get('trackings') or [])})")
                for x in (ob.get("double_ship_next_day") or [])[:4]:
                    c1.append(f"  ↳ ซ้ำข้ามวัน: {x.get('date1')}→{x.get('order_date')} {x.get('customer_name')} {x.get('phone')} ฿{x.get('amount')}")
                for x in (ab.get("payment_swaps") or [])[:4]:
                    c1.append(f"  ↳ สลับจ่าย [{x.get('admin','?')}]: {x.get('order_date')} {x.get('customer_name')} ฿{x.get('amount')} ({x.get('swap_type')})")
                for x in (ob.get("weird_wb_suspicious") or [])[:4]:
                    c1.append(f"  ↳ โอน 1฿ ไร้ประวัติ: {x.get('order_date')} {x.get('customer_name')} {x.get('phone')} ({x.get('tracking_no')})")
                for x in (ob.get("offbook_myorder_no_tg") or [])[:4]:
                    c1.append(f"  ↳ 🕳️ ส่ง MO นอก TG: {x.get('order_date')} {x.get('customer_name')} {x.get('phone')} ฿{int(x.get('amount') or 0):,} ({x.get('tracking_no')})")
                for x in (ob.get("bad_phone_or_blank") or [])[:3]:
                    c1.append(f"  ↳ 📞 ไร้ชื่อ/เบอร์ผิด: {x.get('order_date')} {x.get('customer_name')} ฿{int(x.get('amount') or 0):,} ({x.get('tracking_no')})")
                if _send_owner_tg("\n".join(c1)):
                    actions.append(f"rf_cards:{rcode}")

                # Operational-ONLY Action Card -> Office Lopburi (-5519732256) at 09:30 & 16:30 (STRICTLY ZERO profit/sales/P&L!)
                if rcode in ("0930", "1630"):
                    from telegram_notifier import _send_tg
                    _tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
                    _off_id = (os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256") or "-5519732256").strip()
                    if _tok and _off_id:
                        ops_lines = [
                            f"📋 <b>[งานตามพัสดุ & แพ็กของด่วน — รอบ {now.strftime('%H:%M')}]</b>",
                            f"• 🖨️ พิมพ์ใบค้าง >48ชม.: <b>{ac.get('stuck_printed',0)}</b> | ❌ TG ยังไม่เปิดบิล: <b>{ac.get('paid_not_shipped',0)+ac.get('cod_not_shipped',0)}</b>",
                            f"• 👯 ส่งซ้ำวันเดียว: <b>{oc.get('double_ship_same_day',0)}</b> | 🚨 ติดปัญหา/นำจ่ายไม่สำเร็จ: <b>{ac.get('myorder_issues',0)}</b>",
                        ]
                        for x in (ob.get("double_ship_same_day") or [])[:3]:
                            ops_lines.append(f"  ↳ รีบเช็กส่งซ้ำ: {x.get('customer_name')} โทร {x.get('phone')} ({','.join(x.get('trackings') or [])})")
                        for x in (ab.get("myorder_issues") or [])[:5]:
                            if any(k in str(x.get("parcel_status") or "") for k in ("ไม่สำเร็จ", "ปัญหา")):
                                ops_lines.append(f"  ↳ กีฟรีบโทร: {x.get('customer_name')} โทร {x.get('phone')} ({x.get('tracking_no')})")
                        _send_tg(_tok, _off_id, "\n".join(ops_lines)[:3800])
                        actions.append(f"office_ops:{rcode}")
            except Exception:
                pass

    # 2. Automatic 6-Hour Telegram Cloud DB Backup (06:00, 12:00, 18:00, 23:30)
    bkp_slot = f"{td}_{now.hour // 6}"
    if st.get("last_auto_cloud_backup_slot") != bkp_slot and now.minute < 15:
        try:
            _ensure_backend_path()
            from telegram_cloud_backup import backup_db_to_telegram
            update_setting("last_auto_cloud_backup_slot", bkp_slot)
            backup_db_to_telegram(force=False)
            actions.append(f"cloud_backup:{bkp_slot}")
        except Exception:
            pass

    # 3. Auto-queue lightweight 3-page MyOrder status sweep every 2 hours during business hours (10:00-20:00)
    #    so pages 1-3 status transitions (ค้างสาขา/นำจ่ายไม่สำเร็จ/จ่ายเงิน COD/ตีกลับ) sync without clicking!
    if 10 <= now.hour <= 20 and (now.hour % 2 == 0) and now.minute < 10:
        sw_key = f"{td}_{now.hour:02d}"
        if st.get("last_auto_sweep_queue") != sw_key:
            import json as _json
            update_setting("last_auto_sweep_queue", sw_key)
            update_setting(
                "myorder_pending_command",
                _json.dumps({"cmd": "DIRECT_SWEEP", "max_pages": 3, "send_telegram": False, "queued_at": now.isoformat()}),
            )
            actions.append(f"queued_auto_sweep_3p:{sw_key}")

    return {"ok": True, "actions": actions}
