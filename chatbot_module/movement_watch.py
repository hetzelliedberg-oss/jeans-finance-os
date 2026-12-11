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


def run_movement_watch() -> Dict[str, Any]:
    from myorder_audit import _get_fin_hub_path, run_audit_factory
    now = datetime.now(BKK)
    today = now.strftime("%Y-%m-%d")
    d_from = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    rep = run_audit_factory(d_from, today)
    b = rep.get("buckets") or {}
    st = get_settings()
    try:
        seen = set(json.loads(st.get("movement_seen") or "[]"))
    except Exception:
        seen = set()
    first_run = not seen
    new: Dict[str, List[str]] = {}

    def add(cat: str, key: str, line: str) -> None:
        if key in seen:
            return
        seen.add(key)
        if not first_run:
            new.setdefault(cat, []).append(line)

    for x in b.get("paid_not_shipped", []) + b.get("cod_not_shipped", []):
        if x.get("order_date") >= d_from:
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
            add("📦 ติดปัญหา/นำจ่ายไม่สำเร็จ (โทรตามก่อนตีกลับ)", f"iss:{x.get('tracking_no')}:{ps}", f"{x.get('customer_name','')[:22]} {x.get('phone','')} ฿{x.get('amount',0):,} {ps} {x.get('tracking_no','')}")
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
    return {"ok": True, "first_run_seeded": first_run, "new": {k: len(v) for k, v in new.items()}}
