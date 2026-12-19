"""Real-time 3-Way Stock Audit Engine: OneDrive Master Stock <-> Telegram <-> MyOrder."""
import base64
import io
import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import requests

from db import get_settings, update_setting

BKK = timezone(timedelta(hours=7))
DEFAULT_ONEDRIVE_STOCK_URL = (
    "https://1drv.ms/x/c/C217029271E698F2/"
    "IQB6SAjssxpzS41dO2siKFiJAQeSd88ifvkwL_sKuZ1jTZg?e=C3Uahb"
)

_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_CACHE_TTL_SEC = 300

BRANCH_PHONES = {"0829271808", "0932315716", "0981108961", "0635423797"}
BRANCH_NAMES = ("บีม", "แพนด้า", "อุ้ม", "เซฟ", "ขอนแก่น", "อุดร", "โคราช", "สาขา")
VALID_OUT_REASONS = ("ออเดอร์หลัก", "ออเดอร์ไลฟ์", "tiktok", "3สาขา", "ส่งเปลี่ยน", "หน้าร้านลพบุรี")
SHRINK_KW = ("ปรับ", "นับใหม่", "นับจริง", "หาย", "หมดแล้ว", "หักออกรวม", "หักตามจริง", "ตัดยอด")


def _get_stock_url() -> str:
    st = get_settings()
    return (st.get("ONEDRIVE_STOCK_URL") or os.getenv("ONEDRIVE_STOCK_URL") or DEFAULT_ONEDRIVE_STOCK_URL).strip()


def _download_onedrive_xlsx(url: str) -> bytes:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    dl_url = url if "download=1" in url else (f"{url}&download=1" if "?" in url else f"{url}?download=1")
    for attempt_url in (
        dl_url,
        f"https://api.onedrive.com/v1.0/shares/u!{base64.urlsafe_b64encode(url.split('?')[0].encode()).decode().rstrip('=')}/root/content",
    ):
        try:
            r = requests.get(attempt_url, headers=headers, timeout=30, allow_redirects=True)
            if r.status_code == 200 and len(r.content) > 500 and r.content[:2] == b"PK":
                return r.content
        except Exception:
            pass
    raise RuntimeError("ไม่สามารถดาวน์โหลดไฟล์ OneDrive Stock ได้ (เช็คลิงก์แชร์)")


def _norm_dt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        y = v.year
        if y in (1969, 2569):
            y = 2026
        elif y in (1968, 2568):
            y = 2025
        elif y > 2400:
            y -= 543
        return f"{y:04d}-{v.month:02d}-{v.day:02d}"
    s = str(v).strip()
    m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y in (69, 2569):
            y = 2026
        elif y in (68, 2568):
            y = 2025
        elif y < 100:
            y += 2000
        elif y > 2400:
            y -= 543
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return s[:10]


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except Exception:
        return 0.0


def _parse_active_stock_xlsx(xlsx_bytes: bytes) -> Dict[str, Any]:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True, read_only=True)
    # Pick the newest active ledger sheet (e.g. 'ตั้งต้น17 ธันวา69')
    active_sheet = next((s for s in wb.sheetnames if "ตั้งต้น" in s), wb.sheetnames[0])
    ws = wb[active_sheet]

    ins, outs, bals = [], [], []
    empty_streak = 0
    for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
        if r_idx <= 2:
            continue
        if not any(x is not None for x in row[:13]):
            empty_streak += 1
            if empty_streak > 40:
                break
            continue
        empty_streak = 0
        if row[2] is not None or _num(row[3]) != 0:
            ins.append({
                "row": r_idx,
                "date": _norm_dt(row[0]),
                "reason": str(row[1] or "").strip(),
                "sku": str(row[2] or "").strip(),
                "qty": _num(row[3]),
                "tracking": str(row[4] or "").strip() if len(row) > 4 else "",
            })
        if len(row) > 8 and (row[7] is not None or _num(row[8]) != 0):
            outs.append({
                "row": r_idx,
                "date": _norm_dt(row[5]),
                "reason": str(row[6] or "").strip(),
                "sku": str(row[7] or "").strip(),
                "qty": _num(row[8]),
                "tracking": str(row[9] or "").strip() if len(row) > 9 else "",
            })
        if len(row) > 11 and row[10] is not None and str(row[10]).strip():
            bals.append({"sku": str(row[10]).strip(), "qty": _num(row[11])})

    # Parse 'ทำวันต่อวัน' for blank tracking/name check
    daily_sheet_rows = 0
    daily_missing_tracking = 0
    if "ทำวันต่อวัน" in wb.sheetnames:
        ws_d = wb["ทำวันต่อวัน"]
        for r_idx, row in enumerate(ws_d.iter_rows(values_only=True), 1):
            if r_idx == 1:
                continue
            if not any(x is not None for x in row[:6]):
                continue
            daily_sheet_rows += 1
            if not str(row[2] or "").strip():
                daily_missing_tracking += 1

    wb.close()
    return {
        "active_sheet": active_sheet,
        "ins": ins,
        "outs": outs,
        "bals": bals,
        "daily_sheet_rows": daily_sheet_rows,
        "daily_missing_tracking": daily_missing_tracking,
    }


def _classify_out(reason: str) -> str:
    rl = (reason or "").lower()
    if not rl:
        return "blank"
    if any(k in rl for k in SHRINK_KW):
        return "shrink_adj"
    if any(k in rl for k in ("เปลี่ยน", "ส่งผิด", "เคลม")):
        return "exchange"
    if any(k in rl for k in ("สาขา", "ขอนแก่น", "อุดร", "โคราช", "ลพบุรี", "บีม", "แพนด้า", "เซฟ", "อุ้ม")):
        return "branch"
    if any(k in rl for k in ("ไลฟ์", "live")):
        return "live"
    if "tiktok" in rl or "ตต" in rl:
        return "tiktok"
    if any(k in rl for k in ("ออเดอร์", "หลัก", "ตัดไซส์", "แพค")):
        return "online_order"
    return "other"


def _load_tg_and_myorder_since(start_date: str) -> Tuple[Dict[str, Dict[str, int]], Dict[str, Dict[str, int]]]:
    from myorder_audit import _get_fin_hub_path
    tg_by_day: Dict[str, Dict[str, int]] = defaultdict(lambda: {"bills": 0, "pcs": 0, "live_bills": 0, "live_pcs": 0})
    mo_by_day: Dict[str, Dict[str, int]] = defaultdict(lambda: {"total": 0, "branch_1b": 0, "cust_1b": 0, "returned": 0})

    fp = _get_fin_hub_path()
    if fp and os.path.exists(fp):
        conn = sqlite3.connect(fp, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            for r in conn.execute(
                "SELECT order_date, source_channel, total_pieces FROM orders WHERE source_channel IN ('online','live') AND order_date >= ?",
                (start_date,),
            ).fetchall():
                d = r["order_date"]
                pcs = int(r["total_pieces"] or 0)
                if r["source_channel"] == "live":
                    tg_by_day[d]["live_bills"] += 1
                    tg_by_day[d]["live_pcs"] += pcs
                else:
                    tg_by_day[d]["bills"] += 1
                    tg_by_day[d]["pcs"] += pcs
        finally:
            conn.close()

    # Query myorder_sync from finance_hub.db first (where Render stores 18,400+ synced MyOrder rows), fallback to chatbot.db
    mo_rows = []
    if fp and os.path.exists(fp):
        try:
            fconn = sqlite3.connect(fp, timeout=5.0)
            fconn.row_factory = sqlite3.Row
            mo_rows = fconn.execute(
                "SELECT order_date, customer_name, phone, amount, parcel_status FROM myorder_sync WHERE order_date >= ?",
                (start_date,),
            ).fetchall()
            fconn.close()
        except Exception:
            mo_rows = []
    if not mo_rows:
        from db import get_conn
        with get_conn() as c2:
            mo_rows = c2.execute(
                "SELECT order_date, customer_name, phone, amount, parcel_status FROM myorder_sync WHERE order_date >= ?",
                (start_date,),
            ).fetchall()
    for r in mo_rows:
        d = r["order_date"]
        mo_by_day[d]["total"] += 1
        amt = _num(r["amount"])
        st = str(r["parcel_status"] or "")
        if any(k in st for k in ("ตีกลับ", "ยกเลิก")):
            mo_by_day[d]["returned"] += 1
        if amt == 1:
            ph = re.sub(r"\D", "", str(r["phone"] or ""))
            nm = str(r["customer_name"] or "")
            if ph in BRANCH_PHONES or any(k in nm for k in BRANCH_NAMES):
                mo_by_day[d]["branch_1b"] += 1
            else:
                mo_by_day[d]["cust_1b"] += 1

    return tg_by_day, mo_by_day


def run_stock_3way_audit(force_refresh: bool = False) -> Dict[str, Any]:
    now_ts = time.time()
    if not force_refresh and _CACHE["data"] and (now_ts - _CACHE["ts"]) < _CACHE_TTL_SEC:
        return _CACHE["data"]

    url = _get_stock_url()
    raw = _download_onedrive_xlsx(url)
    parsed = _parse_active_stock_xlsx(raw)
    ins, outs, bals = parsed["ins"], parsed["outs"], parsed["bals"]

    all_dates = sorted({x["date"] for x in ins + outs if re.match(r"202\d-\d{2}-\d{2}", x["date"])})
    start_date = all_dates[0] if all_dates else datetime.now(BKK).strftime("%Y-%m-%d")
    tg_by_day, mo_by_day = _load_tg_and_myorder_since(start_date)

    # 1. Startup integrity check (e.g. header says "ตั้งต้นมาใหม่ 3336ตัว" vs actual sum 3177)
    startup_header_qty = 0
    startup_actual_qty = 0
    for x in ins:
        if "ตั้งต้น" in x["reason"]:
            startup_actual_qty += int(x["qty"])
            m = re.search(r"(\d{3,5})\s*ตัว", x["reason"])
            if m and not startup_header_qty:
                startup_header_qty = int(m.group(1))
    startup_diff = startup_actual_qty - startup_header_qty if startup_header_qty else 0

    # 2. Aggregate Stock-In / Stock-Out by date & category
    out_day = defaultdict(lambda: Counter())
    in_day = defaultdict(lambda: Counter())
    shrink_rows = []
    non_std_reasons = Counter()
    missing_tracking_outs = 0

    for x in ins:
        rl = x["reason"]
        if "ตีกลับ" in rl:
            in_day[x["date"]]["return_in"] += int(x["qty"])
        elif "เปลี่ยน" in rl:
            in_day[x["date"]]["exchange_in"] += int(x["qty"])
        elif "ตั้งต้น" in rl:
            in_day[x["date"]]["startup"] += int(x["qty"])
        else:
            in_day[x["date"]]["other_in"] += int(x["qty"])

    for x in outs:
        cat = _classify_out(x["reason"])
        out_day[x["date"]][cat] += int(x["qty"])
        if cat in ("shrink_adj", "blank"):
            shrink_rows.append(x)
        if x["reason"] and not any(v in x["reason"].lower() for v in VALID_OUT_REASONS):
            non_std_reasons[x["reason"]] += int(x["qty"])
        if cat in ("exchange", "branch") and not x["tracking"]:
            missing_tracking_outs += 1

    # 3. Daily 3-Way Reconciliation Table
    recon_days = sorted(set(all_dates) | set(tg_by_day.keys()) | set(mo_by_day.keys()))
    daily_recon = []
    total_tg_pcs, total_stock_sales_pcs = 0, 0
    for d in recon_days:
        tg = tg_by_day[d]
        mo = mo_by_day[d]
        od_out = out_day[d]
        od_in = in_day[d]
        tg_pcs = tg["pcs"] + tg["live_pcs"]
        od_sales_pcs = od_out["online_order"] + od_out["live"]
        diff = od_sales_pcs - tg_pcs
        total_tg_pcs += tg_pcs
        total_stock_sales_pcs += od_sales_pcs
        daily_recon.append({
            "date": d,
            "tg_bills": tg["bills"] + tg["live_bills"],
            "tg_pcs": tg_pcs,
            "myorder_bills": mo["total"],
            "myorder_branch_1b": mo["branch_1b"],
            "myorder_cust_1b": mo["cust_1b"],
            "myorder_returned": mo["returned"],
            "stock_out_sales_pcs": od_sales_pcs,
            "stock_out_branch_pcs": od_out["branch"],
            "stock_out_exchange_pcs": od_out["exchange"],
            "stock_out_shrink_pcs": od_out["shrink_adj"] + od_out["blank"],
            "stock_in_return_pcs": od_in["return_in"],
            "stock_in_exchange_pcs": od_in["exchange_in"],
            "sales_gap_pcs": diff,
        })

    # 4. Build Red Flags list
    red_flags = []
    if startup_diff != 0:
        red_flags.append(f"🚨 ยอดตั้งต้นไม่ตรงหัวตาราง: เขียน {startup_header_qty:,} ตัว แต่คีย์จริง {startup_actual_qty:,} ตัว (หาย {startup_diff:+,} ตัว)")
    # Completed days only (today is still in progress -> never alert on partial day)
    today_str = datetime.now(BKK).strftime("%Y-%m-%d")
    done = [d for d in daily_recon if d["date"] < today_str]
    done_tg = sum(d["tg_pcs"] for d in done)
    done_stock = sum(d["stock_out_sales_pcs"] for d in done)
    if done and done_tg != done_stock:
        red_flags.append(f"🔴 ตัดสต็อกขายไม่ตรง TG (ถึงเมื่อวาน): TG ขาย {done_tg:,} ตัว vs ตัดสต็อก {done_stock:,} ตัว (ส่วนต่าง {done_stock - done_tg:+,} ตัว)")
    for d in done:
        dd = d["date"][5:]
        if d["sales_gap_pcs"] != 0:
            red_flags.append(f"🔴 {dd} ตัดสต็อกขายไม่ตรง: TG {d['tg_pcs']} ตัว vs สต็อก {d['stock_out_sales_pcs']} ตัว ({d['sales_gap_pcs']:+d})")
        if d["myorder_cust_1b"] > 0 and d["stock_out_exchange_pcs"] == 0:
            red_flags.append(f"🔁 {dd} มีบิล 1฿ ลูกค้า {d['myorder_cust_1b']} บิลใน MyOrder แต่ไม่มีตัดสต็อก 'ส่งเปลี่ยน' (ของออกโดยไม่ลงสต็อก?)")
        if d["stock_out_exchange_pcs"] > 0 and d["myorder_cust_1b"] == 0:
            red_flags.append(f"🔁 {dd} ตัดสต็อกส่งเปลี่ยน {d['stock_out_exchange_pcs']} ตัว แต่ไม่มีบิล 1฿ ใน MyOrder (ส่งโดยไม่มีค่าส่ง/ไม่มีเลขพัสดุ?)")
        if d["myorder_branch_1b"] > 0 and d["stock_out_branch_pcs"] == 0:
            red_flags.append(f"🏢 {dd} มีบิล 1฿ สาขา {d['myorder_branch_1b']} บิล แต่ไม่มีตัดสต็อก 'ส่งสาขา'")
        if d["stock_out_branch_pcs"] > 0 and d["myorder_branch_1b"] == 0:
            red_flags.append(f"🏢 {dd} ตัดสต็อกส่งสาขา {d['stock_out_branch_pcs']} ตัว แต่ไม่มีบิล 1฿ สาขาใน MyOrder (ของออกไม่ผ่านค่าส่ง?)")
    tot_mo_ret = sum(d["myorder_returned"] for d in daily_recon)
    tot_od_ret = sum(d["stock_in_return_pcs"] for d in daily_recon)
    if tot_mo_ret > tot_od_ret:
        red_flags.append(f"↩️ พัสดุตีกลับใน MyOrder ({tot_mo_ret} บิล) > รับเข้าตีกลับ OneDrive ({tot_od_ret} ตัว) — เช็คของตีกลับเข้าคลัง!")
    if shrink_rows:
        red_flags.append(f"🚨 พบรายการปรับสต็อก/นับหาย/เหตุผลว่าง: {len(shrink_rows)} รายการ ({sum(int(x['qty']) for x in shrink_rows):,} ตัว)")
    if parsed["daily_missing_tracking"] > 0:
        red_flags.append(f"⚠️ ชีท 'ทำวันต่อวัน' ปล่อยช่องเลขพัสดุว่าง {parsed['daily_missing_tracking']}/{parsed['daily_sheet_rows']} แถว (100% ไร้ Tracking อ้างอิง)")
    if missing_tracking_outs > 0:
        red_flags.append(f"⚠️ เบิกออก 'ส่งเปลี่ยน/ส่งสาขา' ไม่มีเลขพัสดุกำกับ {missing_tracking_outs} รายการ")
    neg_bals = [b for b in bals if b["qty"] < 0]
    if neg_bals:
        red_flags.append(f"🚨 พบ SKU สต็อกติดลบ {len(neg_bals)} รายการ")

    result = {
        "ok": True,
        "generated_at": datetime.now(BKK).isoformat(),
        "active_sheet": parsed["active_sheet"],
        "start_date": start_date,
        "summary": {
            "total_in": int(sum(x["qty"] for x in ins)),
            "total_out": int(sum(x["qty"] for x in outs)),
            "balance_pcs": int(sum(b["qty"] for b in bals)),
            "balance_skus": len(bals),
            "neg_skus": len(neg_bals),
            "startup_header_qty": startup_header_qty,
            "startup_actual_qty": startup_actual_qty,
            "startup_diff": startup_diff,
            "total_tg_pcs": total_tg_pcs,
            "total_stock_sales_pcs": total_stock_sales_pcs,
            "total_sales_gap_pcs": total_stock_sales_pcs - total_tg_pcs,
            "shrink_rows_count": len(shrink_rows),
            "daily_missing_tracking": parsed["daily_missing_tracking"],
            "non_standard_reasons": dict(non_std_reasons.most_common(10)),
        },
        "red_flags": red_flags,
        "daily_recon": daily_recon,
        "shrink_rows": shrink_rows[:50],
    }
    _CACHE["ts"] = now_ts
    _CACHE["data"] = result
    return result


def format_stock_3way_telegram(rep: Dict[str, Any]) -> str:
    s = rep.get("summary") or {}
    lines = [
        f"📦 3-Way Stock Audit ({rep.get('active_sheet')})",
        f"อัปเดตสด: {str(rep.get('generated_at',''))[:16].replace('T',' ')}",
        f"รับเข้า {s.get('total_in',0):,} | เบิกออก {s.get('total_out',0):,} | คงเหลือ {s.get('balance_pcs',0):,} ตัว ({s.get('balance_skus',0)} SKU)",
        "",
    ]
    if rep.get("red_flags"):
        lines.append("🚨 Red Flags ที่ตรวจพบ:")
        for rf in rep["red_flags"]:
            lines.append(f"• {rf}")
        lines.append("")
    lines.append("📅 เทียบ 3 ทางรายวัน (TG ขาย vs ตัดสต็อก OneDrive vs MyOrder):")
    for d in rep.get("daily_recon", [])[-7:]:
        gap = d["sales_gap_pcs"]
        ic = "✅" if gap == 0 else ("🔴" if gap < 0 else "🟡")
        lines.append(
            f"{ic} {d['date'][5:]}: TG {d['tg_pcs']}ตัว | สต็อก -{d['stock_out_sales_pcs']}ตัว ({gap:+d}) | MO {d['myorder_bills']}บิล | สาขา -{d['stock_out_branch_pcs']} | เปลี่ยน -{d['stock_out_exchange_pcs']} | รับตีกลับ +{d['stock_in_return_pcs']}"
        )
    return "\n".join(lines)


def check_stock_3way_auto_alert() -> Dict[str, Any]:
    """Run hourly inside ads_monitor_loop: alert Owner DM (and Office Group if configured) on new shrinkage or daily gap."""
    st = get_settings()
    now = datetime.now(BKK)
    last_slot = st.get("stock_3way_last_alert_slot", "")
    # Run at most once per 2-hour slot during business hours (10:00 - 21:59)
    slot = f"{now.strftime('%Y-%m-%d')}-{now.hour // 2}"
    if now.hour < 10 or now.hour > 21 or last_slot == slot:
        return {"skipped": True}
    rep = run_stock_3way_audit(force_refresh=True)
    update_setting("stock_3way_last_alert_slot", slot)
    if not rep.get("red_flags"):
        return {"ok": True, "alerted": False}
    msg = format_stock_3way_telegram(rep)
    from telegram_notifier import _send_tg
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if tok:
        owner_id = (st.get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()
        office_id = (st.get("TELEGRAM_OFFICE_LOPBURI_CHAT_ID") or os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256")).strip()
        _send_tg(tok, owner_id, msg)
        if office_id and office_id != owner_id:
            _send_tg(tok, office_id, msg)
    return {"ok": True, "alerted": True, "flags": len(rep["red_flags"])}


_RT: Dict[str, float] = {"last_run": 0.0}


def check_stock_3way_realtime() -> Dict[str, Any]:
    """Near-real-time watcher (called every loop tick, self-throttled to ~8 min, 08:00-22:59 BKK).
    Re-downloads OneDrive + re-reads Telegram/MyOrder, alerts Owner DM + Office Lopburi ONLY for NEW red flags
    (dedupe by flag text). Full digest at 10:00 and 18:00."""
    import hashlib
    now = datetime.now(BKK)
    if now.hour < 8 or now.hour > 22:
        return {"skipped": "quiet_hours"}
    if time.time() - _RT["last_run"] < 480:
        return {"skipped": "throttle"}
    _RT["last_run"] = time.time()
    rep = run_stock_3way_audit(force_refresh=True)
    st = get_settings()
    try:
        seen = set(json.loads(st.get("stock_3way_seen") or "[]"))
    except Exception:
        seen = set()
    flags = rep.get("red_flags") or []
    keys = {hashlib.md5(f.encode("utf-8")).hexdigest()[:12]: f for f in flags}
    new_flags = [f for k, f in keys.items() if k not in seen]
    update_setting("stock_3way_seen", json.dumps(list(keys.keys())))

    digest_slot = f"{now.strftime('%Y-%m-%d')}-{now.hour}"
    send_digest = now.hour in (10, 18) and st.get("stock_3way_digest_slot", "") != digest_slot
    if not new_flags and not send_digest:
        return {"ok": True, "alerted": False, "flags": len(flags)}
    if send_digest:
        update_setting("stock_3way_digest_slot", digest_slot)
        msg = format_stock_3way_telegram(rep)
    else:
        lines = ["🆕 ตรวจพบความผิดปกติใหม่ (3-Way Audit: OneDrive ↔ Telegram ↔ MyOrder)", f"เวลา {now.strftime('%d/%m %H:%M')}", ""]
        lines += [f"• {f}" for f in new_flags]
        msg = "\n".join(lines)
    from telegram_notifier import _send_tg
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if tok:
        owner_id = (st.get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()
        office_id = (st.get("TELEGRAM_OFFICE_LOPBURI_CHAT_ID") or os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256")).strip()
        _send_tg(tok, owner_id, msg)
        if office_id and office_id != owner_id:
            _send_tg(tok, office_id, msg)
    return {"ok": True, "alerted": True, "new": len(new_flags), "digest": send_digest}
