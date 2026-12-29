import os
import sys
import re
import json
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from fastapi import FastAPI, UploadFile, File, Form, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse
from pydantic import BaseModel

# Ensure backend directory is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from backend.database import (
    init_db, get_db_connection, get_sku_cost_map,
    get_settings, update_setting
)
from backend.parser import parse_order_message
from backend.finance_engine import calculate_pnl
from backend.fb_ads_client import fetch_and_sync_fb_ads, get_fb_ads_summary, ads_sync_instance
from backend.order_importer import (
    save_order_to_db, import_telegram_export_json,
    import_pasted_text
)
from backend.migrate_and_import_fb_page import audit_page_vs_telegram
from backend.telegram_bot import telegram_bot_instance
from backend.telethon_client import telethon_manager
from backend.onedrive_engine import (
    download_onedrive_file, parse_excel_bytes, parse_csv_bytes,
    save_onedrive_closings, reconcile_closings_vs_system, parse_pasted_closing_text
)

from backend.telegram_cloud_backup import (
    restore_db_from_telegram_if_newer,
    backup_db_to_telegram,
    run_telegram_backup_loop,
)

# Restore latest DB snapshot from Telegram Cloud BEFORE init_db / Telethon starts (3 retries against transient boot hiccups!)
for _r_try in range(3):
    _r_res = restore_db_from_telegram_if_newer()
    if _r_res.get("restored") or _r_res.get("skipped"):
        break
    import time as _rt; _rt.sleep(2)

# Initialize database & schema
init_db()

app = FastAPI(title="Jeans Around Finance OS", version="1.0.0")
app.add_middleware(GZipMiddleware, minimum_size=500)

# CORS middleware
_cors_origins = os.environ.get("CORS_ORIGINS", "").split(",") if os.environ.get("CORS_ORIGINS") else ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=(_cors_origins != ["*"]),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Active production master: jeans-finance-os-v3.onrender.com restored after gma9 suspended (Dec 15, 2026)
_IS_LEGACY_RENDER = False
if _IS_LEGACY_RENDER:
    print("[LEGACY RENDER GUARD] Legacy service detected — all workers DISABLED to prevent collision with gma9.", flush=True)
else:
    # Start background workers: Telegram bot, FB Ads auto-sync, and Telethon Live Listener
    telegram_bot_instance.start()
    ads_sync_instance.start()
    telethon_manager.start()

# ─── PRODUCTION KEEPALIVE + AUTO DB BACKUP ───────────────────────────────────
import threading, time, base64, requests as _req

_space_host = os.environ.get("SPACE_HOST", "")
RENDER_URL = os.environ.get("RENDER_EXTERNAL_URL") or (f"https://{_space_host}" if _space_host else "http://localhost:8055")
GH_TOKEN   = os.environ.get("GH_TOKEN", "")
GH_REPO    = os.environ.get("GH_REPO", "hetzelliedberg-oss/jeans-finance-os")
DB_PATH    = os.path.join(BASE_DIR, "data", "finance_hub.db")

def _keepalive_loop():
    """Ping own /api/health every 10 min → Free cloud stays awake 24/7 (single service <= 744h/mo < 750h limit)"""
    time.sleep(30)
    print(f"[Keepalive] Started → pinging {RENDER_URL} every 10 min", flush=True)
    while True:
        try:
            _req.get(f"{RENDER_URL}/api/health", timeout=15)
            print(f"[Keepalive] ✅ {datetime.now().strftime('%H:%M')}", flush=True)
        except Exception as e:
            print(f"[Keepalive] ⚠ {e}", flush=True)
        time.sleep(600)

def _backup_db_to_github():
    """Push DB binary to GitHub every 2 hours with [skip render] so backups NEVER trigger Render restarts"""
    import sqlite3, tempfile
    while True:
        time.sleep(7200)
        now = datetime.now()

        token = GH_TOKEN or get_settings().get("GH_TOKEN", "")
        if not token:
            print("[DB Backup] No GH_TOKEN set, skipping", flush=True)
            continue
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                tmp_path = tmp.name
            src_conn = sqlite3.connect(DB_PATH, timeout=30.0)
            dst_conn = sqlite3.connect(tmp_path)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

            with open(tmp_path, "rb") as f:
                content = base64.b64encode(f.read()).decode()
            
            api = f"https://api.github.com/repos/{GH_REPO}/contents/data/finance_hub.db"
            headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"}
            
            # Get current SHA
            r = _req.get(api, headers=headers, timeout=15)
            sha = r.json().get("sha", "")
            
            payload = {
                "message": f"[auto] DB backup {datetime.now().strftime('%Y-%m-%d %H:%M')} [skip render]",
                "content": content,
                "branch": "main"
            }
            if sha:
                payload["sha"] = sha
            
            r2 = _req.put(api, headers=headers, json=payload, timeout=30)
            if r2.status_code in (200, 201):
                print(f"[DB Backup] ✅ Backed up to GitHub at {datetime.now().strftime('%H:%M')}", flush=True)
            else:
                print(f"[DB Backup] ⚠ GitHub API {r2.status_code}: {r2.text[:100]}", flush=True)
        except Exception as e:
            print(f"[DB Backup] ⚠ {e}", flush=True)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

if not _IS_LEGACY_RENDER:
    threading.Thread(target=_keepalive_loop, daemon=True, name="keepalive").start()
    threading.Thread(target=_backup_db_to_github, daemon=True, name="db-backup").start()
    threading.Thread(target=run_telegram_backup_loop, daemon=True, name="tg-cloud-backup").start()

def _auto_cloud_sync_loop():
    """If running locally on PC or Mac, auto-pull latest data from Central Cloud Hub every 5 min"""
    if "onrender.com" in RENDER_URL:
        return
    time.sleep(10)
    print("[AutoSync] Local machine active → auto-syncing with Central Cloud Hub every 5 min...", flush=True)
    while True:
        try:
            from hub_sync import pull_from_cloud
            pull_from_cloud()
        except Exception as e:
            print(f"[AutoSync] ⚠ {e}", flush=True)
        time.sleep(300)

# Auto cloud sync disabled on local instance to prevent ID collision overwrites
# threading.Thread(target=_auto_cloud_sync_loop, daemon=True, name="auto-cloud-sync").start()
# ─────────────────────────────────────────────────────────────────────────────



# Pydantic models
class ScanTextRequest(BaseModel):
    text: str
    channel: str = "online"
    date: Optional[str] = None


class SkuCostItem(BaseModel):
    sku: str
    cost: float
    category: Optional[str] = "Jeans"
    note: Optional[str] = ""


class SettingsUpdateRequest(BaseModel):
    settings: Dict[str, Any]


class AdsSyncRequest(BaseModel):
    since_date: str
    until_date: str


class StorefrontDailyEntry(BaseModel):
    date: str
    sales: float
    pieces: int
    orders_count: Optional[int] = 0
    note: Optional[str] = "ยอดขายประจำวัน"
    channel: Optional[str] = "kkc"


class TelegramPhoneRequest(BaseModel):
    phone: str


class TelegramCodeRequest(BaseModel):
    code: str
    password: Optional[str] = ""


class TelegramSyncRequest(BaseModel):
    chat_id: Any
    channel: str = "storefront_kkc"
    since_date: Optional[str] = "2026-08-01"


class OneDriveLinkRequest(BaseModel):
    url: str
    channel: Optional[str] = "storefront_kkc"


class PasteClosingRequest(BaseModel):
    text: str
    channel: Optional[str] = "storefront_kkc"


# ---------------- API ENDPOINTS ---------------- #

@app.get("/api/health")
def health_check():
    return {"status": "ok", "timestamp": datetime.now().isoformat()}


@app.get("/api/ping-version")
def ping_version():
    """Ultra-tiny (~35 bytes) change-detection token so UI updates in <2s with ~98% less bandwidth."""
    conn = get_db_connection()
    try:
        o = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(total_sales),0) FROM orders").fetchone()
        a = conn.execute("SELECT COUNT(*), COALESCE(ROUND(SUM(total_spend),2),0) FROM daily_fb_ads").fetchone()
        return {"v": f"{o[0]}:{o[1]}:{int(o[2])}:{a[0]}:{a[1]}"}
    finally:
        conn.close()


@app.on_event("shutdown")
def _backup_on_shutdown():
    """Silently save latest DB to Telegram Cloud right before Render recycles/restarts container."""
    try:
        backup_db_to_telegram(force=False)
    except Exception:
        pass


@app.get("/api/audit")
def get_audit_report(
    start_date: Optional[str] = "2026-08-01",
    end_date: Optional[str] = "2026-09-13"
):
    """Reconcile and audit orders between Facebook Page chat and Telegram"""
    res = audit_page_vs_telegram(start_date, end_date)
    return res


@app.get("/api/pnl")
def get_pnl_report(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    channel: str = "consolidated"
):
    """
    Get full P&L statement, KPI cards, admin leaderboard, and SKU breakdown
    channel: 'consolidated' | 'online' | 'kkc'
    """
    today_str = datetime.now().strftime("%Y-%m-%d")
    s_date = start_date or today_str
    e_date = end_date or s_date
    res = calculate_pnl(s_date, e_date, channel)
    return res


def _enrich_orders_with_myorder(conn, orders_list: list) -> dict:
    """Zero-bandwidth local SQLite join: attach live MyOrder delivery/COD/Red-Flag status onto every Finance OS order."""
    summary = {
        "paid_in": 0, "delivered": 0, "signed_wait_cod": 0, "in_transit": 0,
        "at_branch": 0, "delivery_fail": 0, "returned": 0, "stuck_printed": 0,
        "not_in_myorder": 0, "swap_flag": 0,
    }
    if not orders_list:
        return summary
    import re
    from datetime import datetime, timedelta, timezone

    def _nph(s):
        d = re.sub(r"\D", "", str(s or ""))
        if d.startswith("66") and len(d) >= 11:
            d = "0" + d[2:]
        return d[-10:] if len(d) >= 9 else d

    def _nnm(s):
        t = str(s or "").replace("เเ", "แ")
        t = re.sub(r"[\u200b-\u200f\ufeff]", "", t)
        t = re.sub(r"\([^)]*\)", "", t).strip().lower()
        t = re.sub(r"^(คุณ|นางสาว|นาง|นาย|น\.?ส\.?|ดร\.|ผศ\.|พี่|แม่|ผู้รับ|ร้าน)\s*", "", t)
        return re.sub(r"[\s\.\-\_\*]+", "", t)

    dates = [str(o.get("order_date") or "")[:10] for o in orders_list if o.get("order_date")]
    if not dates:
        return summary
    try:
        d_min = (datetime.strptime(min(dates), "%Y-%m-%d") - timedelta(days=2)).strftime("%Y-%m-%d")
        d_max = (datetime.strptime(max(dates), "%Y-%m-%d") + timedelta(days=14)).strftime("%Y-%m-%d")
    except Exception:
        d_min, d_max = "2026-01-01", "2027-12-31"

    by_ph, by_nm = {}, {}
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT order_date, customer_name, phone, tracking_no, parcel_status, payment_status, payment_method, amount "
            "FROM myorder_sync WHERE order_date >= ? AND order_date <= ? ORDER BY order_date DESC",
            (d_min, d_max),
        )
        for r in cur.fetchall():
            row = dict(r)
            ph = _nph(row.get("phone"))
            nm = _nnm(row.get("customer_name"))
            if ph:
                by_ph.setdefault(ph, []).append(row)
            if len(nm) >= 4:
                by_nm.setdefault(nm, []).append(row)
    except Exception:
        return summary

    today_bkk = datetime.now(timezone(timedelta(hours=7))).date()

    def _days_between(d1, d2):
        try:
            return (datetime.strptime(d2[:10], "%Y-%m-%d").date() - datetime.strptime(d1[:10], "%Y-%m-%d").date()).days
        except Exception:
            return 999

    for o in orders_list:
        ch = str(o.get("source_channel") or "").lower()
        if ch not in ("online", "live", "live_fb", "order_live"):
            o["mo_state"] = "STOREFRONT"
            o["mo_status"] = "หน้าร้านรับของเลย"
            o["mo_tracking"] = ""
            o["mo_flag"] = ""
            continue

        raw_txt = str(o.get("raw_text") or "")
        is_returning = ("ลูกค้าเก่า" in raw_txt) or ("เก่า*" in str(o.get("customer_name") or ""))
        o["is_returning"] = is_returning
        # Always surface the REAL customer name & phone (never display bare 'เก่า**'!)
        m_real_nm = re.search(r"ชื่อ\s*[:：=]\s*([^\n\r]+)", raw_txt)
        real_nm = m_real_nm.group(1).strip() if m_real_nm else ""
        if real_nm and (not o.get("customer_name") or "เก่า" in str(o.get("customer_name") or "")):
            o["customer_name"] = real_nm

        ph = _nph(o.get("phone"))
        if not ph:
            m_ph = re.search(r"0[2689][\d\-\s]{7,12}", raw_txt)
            ph = _nph(m_ph.group(0)) if m_ph else ""
        if ph and not o.get("phone"):
            o["phone"] = ph

        nm = _nnm(o.get("customer_name"))
        if len(nm) < 4 or nm in ("เก่า", "ลูกค้าเก่า"):
            if real_nm:
                nm = _nnm(real_nm)

        odate = str(o.get("order_date") or "")[:10]
        tg_amt = float(o.get("total_sales") or 0)
        cands = []
        if ph and ph in by_ph:
            cands.extend(by_ph[ph])
        if not cands and len(nm) >= 4:
            if nm in by_nm:
                cands.extend(by_nm[nm])
            else:
                for k, v in by_nm.items():
                    if len(k) >= 5 and (nm in k or k in nm):
                        cands.extend(v)
                        break

        best = None
        best_score = 9999
        for c in cands:
            diff = _days_between(odate, str(c.get("order_date") or ""))
            if -1 <= diff <= 12:
                mo_amt = float(c.get("amount") or 0)
                amt_pen = 0 if (tg_amt > 0 and abs(mo_amt - tg_amt) <= 50) else 25
                neg_pen = 40 if diff < 0 else 0  # Avoid matching a returning VIP's older parcel from yesterday!
                score = abs(diff) * 10 + neg_pen + amt_pen + (0 if c.get("tracking_no") else 50)
                if score < best_score:
                    best_score = score
                    best = c

        if best and (not o.get("customer_name") or "เก่า" in str(o.get("customer_name") or "")) and best.get("customer_name"):
            o["customer_name"] = best.get("customer_name")

        try:
            age_days = (today_bkk - datetime.strptime(odate, "%Y-%m-%d").date()).days
        except Exception:
            age_days = 0

        if not best:
            o["mo_state"] = "NOT_IN_MYORDER"
            o["mo_status"] = "ยังไม่เปิดบิลใน MyOrder"
            o["mo_tracking"] = ""
            o["mo_flag"] = "ยังไม่เปิดบิล >48 ชม.!" if age_days >= 2 else ""
            summary["not_in_myorder"] += 1
            continue

        trk = str(best.get("tracking_no") or "").strip().upper()
        ps = str(best.get("parcel_status") or "").strip()
        pstat = str(best.get("payment_status") or "").strip()
        o["mo_tracking"] = trk
        o["mo_status"] = ps or "เปิดบิลแล้ว"
        flags = []

        # Detect COD <-> Transfer swap risk + Weird COD/Amount Mismatch + Same-Day Double Ship
        tg_pay = str(o.get("payment_method") or "")
        mo_amt = float(best.get("amount") or 0)
        if tg_pay == "ปลายทาง" and trk.startswith("WB"):
            flags.append("สลับ COD→โอน (เสี่ยงส่งฟรี!)")
            summary["swap_flag"] += 1
        elif tg_pay == "โอน" and trk.startswith("WA"):
            flags.append("โอนแล้วแต่ส่งผิดเป็น COD!")
            summary["swap_flag"] += 1

        # Weird low COD (1..499฿) or Underpaid/Mismatch (>=50฿) not explained by same-day split
        same_day_cands = [
            c for c in cands
            if str(c.get("order_date") or "")[:10] == str(best.get("order_date") or "")[:10]
            and c.get("tracking_no")
            and "ยกเลิก" not in str(c.get("parcel_status") or "")
        ]
        same_day_sum = sum(float(c.get("amount") or 0) for c in same_day_cands)
        if trk.startswith("WA") and 0 < mo_amt <= 50:
            flags.append(f"🚨 คีย์ COD ฿{int(mo_amt)} ผิดปกติ! (TG ฿{int(tg_amt):,})")
        elif tg_amt >= 500 and mo_amt > 0 and (tg_amt - mo_amt) >= 50 and abs(same_day_sum - tg_amt) > 50:
            flags.append(f"ยอด MO ฿{int(mo_amt):,} ต่ำกว่า TG ฿{int(tg_amt):,}!")
        # Same-day double shipment (2+ active boxes >=500฿ with same phone on same day exceeding TG!)
        uniq_hi_trks = {str(c.get("tracking_no") or "").upper() for c in same_day_cands if float(c.get("amount") or 0) >= 500}
        if len(uniq_hi_trks) >= 2 and same_day_sum > tg_amt + 100:
            flags.append(f"👯 ส่งซ้ำ {len(uniq_hi_trks)} กล่องวันเดียว (รวม ฿{int(same_day_sum):,})!")

        if "ตีกลับ" in ps or "ยกเลิก" in ps:
            o["mo_state"] = "RETURNED"
            flags.append("เช็กของกลับโกดัง+กลุ่มตีกลับ!")
            summary["returned"] += 1
        elif any(k in ps for k in ("นำจ่ายไม่สำเร็จ", "มีปัญหา", "สูญหาย", "เสียหาย", "ติดต่อไม่ได้")):
            o["mo_state"] = "DELIVERY_FAIL"
            flags.append("กีฟรีบโทรตามก่อนตีกลับ!")
            summary["delivery_fail"] += 1
        elif "จ่ายเงิน COD" in ps:
            o["mo_state"] = "PAID_IN"
            summary["paid_in"] += 1
        elif "รับพัสดุ" in ps:
            if trk.startswith("WA") and "ชำระเงินแล้ว" not in pstat:
                o["mo_state"] = "SIGNED_WAIT_COD"
                if age_days >= 5:
                    flags.append(f"เซ็นรับ {age_days} วัน เงิน COD ยังไม่เข้า!")
                summary["signed_wait_cod"] += 1
            else:
                o["mo_state"] = "DELIVERED"
                summary["delivered"] += 1
        elif "ถึงสาขาปลายทาง" in ps:
            o["mo_state"] = "AT_BRANCH"
            if age_days >= 3:
                flags.append(f"ค้างสาขา {age_days} วัน รีบโทรตาม!")
            summary["at_branch"] += 1
        elif any(k in ps for k in ("กำลังนำส่ง", "ระหว่าง", "รับเข้าระบบ", "อยู่ระหว่าง")):
            o["mo_state"] = "IN_TRANSIT"
            summary["in_transit"] += 1
        elif not trk:
            o["mo_state"] = "GHOST_NO_TRK"
            flags.append("ยังไม่มีเลขพัสดุ!")
            summary["stuck_printed"] += 1
        else:
            o["mo_state"] = "PRINTED_ONLY"
            if age_days >= 2:
                flags.append(f"พิมพ์ค้าง {age_days} วันยังไม่ส่ง!")
            summary["stuck_printed"] += 1

        o["mo_flag"] = " | ".join(flags)
    return summary


@app.get("/api/orders")
def get_orders_list(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    channel: Optional[str] = None,
    admin: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 100,
    offset: int = 0
):
    """List orders with their items for the given criteria"""
    conn = get_db_connection()
    cur = conn.cursor()

    conditions = ["status != 'cancelled'"]
    params = []

    if start_date:
        conditions.append("order_date >= ?")
        params.append(start_date)
    if end_date:
        conditions.append("order_date <= ?")
        params.append(end_date)
    if channel and channel != "consolidated" and channel != "all":
        if channel in ["kkc", "storefront_kkc"]:
            conditions.append("source_channel IN ('kkc', 'storefront_kkc')")
        elif channel in ["korat", "storefront_korat"]:
            conditions.append("source_channel IN ('korat', 'storefront_korat')")
        elif channel in ["udn", "storefront_udn", "udon"]:
            conditions.append("source_channel IN ('udn', 'storefront_udn', 'udon')")
        elif channel in ["live", "live_fb", "order_live"]:
            conditions.append("source_channel IN ('live', 'live_fb', 'order_live')")
        else:
            conditions.append("source_channel = ?")
            params.append(channel)
    if admin:
        conditions.append("sender_name = ?")
        params.append(admin)
    if search:
        conditions.append("(raw_text LIKE ? OR sender_name LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])

    where_clause = " WHERE " + " AND ".join(conditions)

    # Count total
    cur.execute(f"SELECT COUNT(*) FROM orders {where_clause}", params)
    total_count = cur.fetchone()[0]

    # Query rows
    query = f"""
        SELECT * FROM orders
        {where_clause}
        ORDER BY order_date DESC, id DESC
        LIMIT ? OFFSET ?
    """
    cur.execute(query, params + [limit, offset])
    order_rows = cur.fetchall()

    orders_list = [dict(r) for r in order_rows]
    if orders_list:
        oid_list = [o["id"] for o in orders_list]
        placeholders = ",".join("?" for _ in oid_list)
        cur.execute(f"SELECT * FROM order_items WHERE order_id IN ({placeholders})", oid_list)
        items_by_oid = {}
        for it in cur.fetchall():
            it_d = dict(it)
            items_by_oid.setdefault(it_d["order_id"], []).append(it_d)
        for o in orders_list:
            o["items"] = items_by_oid.get(o["id"], [])

    mo_summary = _enrich_orders_with_myorder(conn, orders_list)
    omni_flags = {"counts": {}, "highlights": []}
    try:
        import sys as _sys
        _cm_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chatbot_module")
        if _cm_dir not in _sys.path:
            _sys.path.insert(0, _cm_dir)
        from omni_red_flag_brain import scan_omni_red_flags
        _d_from = start_date or (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d")
        _d_to = end_date or datetime.now().strftime("%Y-%m-%d")
        _ores = scan_omni_red_flags("", _d_from, _d_to, conn=conn)
        _ob = _ores.get("buckets") or {}
        _hl = []
        for _tag, _k in [
            ("🚨 COD 1–499฿", "weird_cod_low"),
            ("👯 ส่งซ้ำวันเดียว", "double_ship_same_day"),
            ("🕵️ โอน 0–50฿ นอกสาขา", "weird_wb_suspicious"),
            ("📞 ไม่มีชื่อ/เบอร์ผิด", "bad_phone_or_blank"),
            ("🕳️ ส่ง MO ไม่ลง TG", "offbook_myorder_no_tg"),
        ]:
            for _x in (_ob.get(_k) or [])[:8]:
                _trk = _x.get("tracking_no") or ", ".join(_x.get("trackings") or [])
                _hl.append({
                    "tag": _tag,
                    "date": _x.get("order_date") or "",
                    "customer": _x.get("customer_name") or "-",
                    "phone": _x.get("phone") or "",
                    "tracking": _trk,
                    "reason": _x.get("reason") or "",
                })
        omni_flags = {"counts": _ores.get("counts") or {}, "highlights": _hl[:30]}
    except Exception:
        pass
    conn.close()
    return {
        "total": total_count,
        "limit": limit,
        "offset": offset,
        "mo_summary": mo_summary,
        "omni_flags": omni_flags,
        "orders": orders_list
    }


@app.get("/api/omni-red-flags")
def get_omni_red_flags_api(days: int = 30, start_date: Optional[str] = None, end_date: Optional[str] = None):
    """Zero-egress 10-pillar Omni-Fraud & Ops Red-Flag report directly from local SQLite."""
    import sys as _sys
    _cm_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chatbot_module")
    if _cm_dir not in _sys.path:
        _sys.path.insert(0, _cm_dir)
    from omni_red_flag_brain import scan_omni_red_flags
    d_to = end_date or datetime.now().strftime("%Y-%m-%d")
    d_from = start_date or (datetime.now() - timedelta(days=max(1, days))).strftime("%Y-%m-%d")
    conn = get_db_connection()
    try:
        return scan_omni_red_flags("", d_from, d_to, conn=conn)
    finally:
        conn.close()


class OrderUpdateRequest(BaseModel):
    order_date: Optional[str] = None
    total_sales: Optional[float] = None
    total_pieces: Optional[int] = None
    payment_method: Optional[str] = None
    cod_amount: Optional[float] = None
    transfer_amount: Optional[float] = None
    cogs_total: Optional[float] = None
    source_channel: Optional[str] = None
    status: Optional[str] = None


@app.patch("/api/orders/{order_id}")
def update_order_by_id(order_id: int, req: OrderUpdateRequest):
    conn = get_db_connection()
    cur = conn.cursor()
    updates = []
    params = []
    for k, v in req.dict(exclude_unset=True).items():
        if v is not None:
            updates.append(f"{k} = ?")
            params.append(v)
    if updates:
        params.append(order_id)
        cur.execute(f"UPDATE orders SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    conn.close()
    return {"success": True, "order_id": order_id}


@app.delete("/api/orders/{order_id}")
def delete_order_by_id(order_id: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()
    return {"success": True, "deleted_order_id": order_id}



@app.post("/api/storefront/daily-entry")
def record_storefront_daily_entry(req: StorefrontDailyEntry):
    """Record daily sales and pieces for Storefront (KKC, Korat, UDN)"""
    conn = get_db_connection()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    ch = "korat" if req.channel in ["korat", "storefront_korat"] else ("udn" if req.channel in ["udn", "storefront_udn", "udon"] else "kkc")
    store_name = "หน้าร้านเซนทรัล โคราช" if ch == "korat" else ("หน้าร้านเซนทรัล อุดรธานี" if ch == "udn" else "หน้าร้านเซนทรัล KKC")
    sku_name = f"{ch.upper()}_STORE"
    msg_id = f"{ch}_daily_{req.date}"

    # Average jean cost estimate if not itemized
    sku_cost_map = get_sku_cost_map()
    avg_cost = sum(sku_cost_map.values()) / max(len(sku_cost_map), 1) if sku_cost_map else 495.0
    total_cogs = round(req.pieces * avg_cost, 2)
    orders_cnt = req.orders_count if req.orders_count > 0 else max(req.pieces, 1)

    # Check existing entry for this day
    cur.execute("SELECT id FROM orders WHERE source_channel = ? AND message_id = ?", (ch, msg_id))
    existing = cur.fetchone()

    if existing:
        oid = existing["id"]
        cur.execute("""
            UPDATE orders SET
                total_pieces = ?, total_sales = ?, transfer_amount = ?,
                cogs_total = ?, raw_text = ?, sender_name = ?
            WHERE id = ?
        """, (req.pieces, req.sales, req.sales, total_cogs, req.note, store_name, oid))
        cur.execute("DELETE FROM order_items WHERE order_id = ?", (oid,))
    else:
        cur.execute("""
            INSERT INTO orders (
                source_channel, message_id, sender_name, order_date, order_time,
                raw_text, total_pieces, total_sales, payment_method, cod_amount,
                transfer_amount, cogs_total, commission_amount, status, created_at,
                customer_name, platform
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?, 'โอน', 0.0,
                ?, ?, 0.0, 'completed', ?,
                'ลูกค้าหน้าร้าน', 'storefront'
            )
        """, (ch, msg_id, store_name, req.date, f"{req.date} 21:00:00", req.note, req.pieces, req.sales, req.sales, total_cogs, now_str))
        oid = cur.lastrowid

    # Insert default item
    cur.execute("""
        INSERT INTO order_items (order_id, sku, size, color, quantity, unit_cost, total_cost)
        VALUES (?, ?, 'ALL', '', ?, ?, ?)
    """, (oid, sku_name, req.pieces, avg_cost, total_cogs))

    conn.commit()
    conn.close()
    return {"success": True, "channel": ch, "date": req.date, "sales": req.sales, "pieces": req.pieces, "cogs": total_cogs}


@app.post("/api/orders/scan-text")
def scan_pasted_text(req: ScanTextRequest):
    """Parse text pasted from Telegram and save orders"""
    res = import_pasted_text(req.text, req.channel, req.date or "")
    return res


@app.post("/api/orders/upload-export")
async def upload_telegram_export(
    file: UploadFile = File(...),
    channel: str = Form("online")
):
    """Upload result.json from Telegram Desktop export"""
    content = await file.read()
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = content.decode("cp874", errors="ignore")

    res = import_telegram_export_json(text, channel)
    return res


# ---------------- TELEGRAM HUB ENDPOINTS ---------------- #

@app.get("/api/telegram/status")
def telegram_status():
    """Check Telethon authorization and connection status"""
    return telethon_manager.get_status()


@app.post("/api/telegram/login/phone")
def telegram_request_code(req: TelegramPhoneRequest):
    """Request OTP verification code for Telegram account"""
    return telethon_manager.request_login_code(req.phone)


@app.post("/api/telegram/login/code")
def telegram_verify_code(req: TelegramCodeRequest):
    """Submit OTP code to finish Telegram sign-in and immediately persist session to Telegram Cloud"""
    res = telethon_manager.verify_login_code(req.code, req.password or "")
    if res.get("success"):
        threading.Thread(target=backup_db_to_telegram, kwargs={"force": True}, daemon=True).start()
    return res


@app.post("/api/admin/tg-backup")
def trigger_telegram_cloud_backup():
    """Manually trigger an immediate silent DB snapshot to Telegram Cloud"""
    return backup_db_to_telegram(force=True)


@app.post("/api/admin/tg-restore")
def trigger_telegram_cloud_restore():
    """Manually trigger immediate restore from pinned Telegram Cloud DB snapshot"""
    return restore_db_from_telegram_if_newer()


@app.get("/api/telegram/dialogs")
def telegram_list_dialogs():
    """List Telegram groups/channels to select for sync"""
    return telethon_manager.list_dialogs()


@app.get("/api/telegram/recent-messages")
def telegram_recent_messages(chat_id: int, limit: int = 40):
    """Fetch raw recent messages from Telegram chat"""
    return telethon_manager.get_recent_messages(chat_id, limit)


@app.get("/api/telegram/download-media")
def telegram_download_media(chat_id: int, msg_id: int, out_path: str, serve: int = 0):
    """Download media file from Telegram message safely inside data/media"""
    media_root = os.path.realpath(os.path.join(BASE_DIR, "data", "media"))
    os.makedirs(media_root, exist_ok=True)
    safe_name = os.path.basename(out_path)
    target_path = os.path.realpath(os.path.join(media_root, safe_name))
    if not target_path.startswith(media_root + os.sep) and target_path != media_root:
        raise HTTPException(status_code=400, detail="Invalid out_path")
    p = telethon_manager.download_media_msg(chat_id, msg_id, target_path)
    if serve and p and os.path.exists(p):
        return FileResponse(p)
    return {"path": p, "found": bool(p)}


@app.post("/api/telegram/sync")
def telegram_sync_group(req: TelegramSyncRequest):
    """Sync past messages from selected group into orders table"""
    if req.channel in ["kkc", "storefront_kkc"]:
        ch = "kkc"
    elif req.channel in ["korat", "storefront_korat"]:
        ch = "korat"
    elif req.channel in ["udn", "storefront_udn", "udon"]:
        ch = "udn"
    elif req.channel in ["live", "live_fb", "order_live"]:
        ch = "live"
    else:
        ch = "online"
    res = telethon_manager.sync_group_history(req.chat_id, ch, req.since_date or "2026-08-01")
    return res


@app.get("/api/telegram/bot-check")
def telegram_bot_check():
    """Verify Telegram Bot Token, check getMe, and verify Privacy Mode"""
    settings = get_settings()
    token = settings.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return {"configured": False, "message": "ยังไม่ได้ระบุ Bot Token"}

    import requests
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10)
        data = r.json()
        if not data.get("ok"):
            return {"configured": True, "valid": False, "message": "Bot Token ไม่ถูกต้อง", "error": data.get("description")}

        bot_info = data.get("result", {})
        can_read = bot_info.get("can_read_all_group_messages", False)
        bot_username = bot_info.get("username", "")

        return {
            "configured": True,
            "valid": True,
            "bot_username": bot_username,
            "can_read_all_group_messages": can_read,
            "privacy_mode": "Enabled" if not can_read else "Disabled",
            "message": "บอทเชื่อมต่อสำเร็จ"
        }
    except Exception as e:
        return {"configured": True, "valid": False, "error": str(e)}


# ---------------- ONEDRIVE CLOSING & AUDIT ENDPOINTS ---------------- #

@app.post("/api/onedrive/sync-link")
def onedrive_sync_from_link(req: OneDriveLinkRequest):
    """Download daily closing Excel/CSV from OneDrive link and save to database"""
    try:
        content = download_onedrive_file(req.url)
        try:
            closings = parse_excel_bytes(content)
        except Exception:
            closings = parse_csv_bytes(content)

        if not closings:
            return {"success": False, "error": "ไม่พบข้อมูลแถวรายงานปิดวันในไฟล์ หรือโครงสร้างไฟล์ไม่ถูกต้อง"}

        if req.channel and req.channel != "both":
            if req.channel in ["kkc", "storefront_kkc"]:
                ch = "storefront_kkc"
            elif req.channel in ["korat", "storefront_korat"]:
                ch = "storefront_korat"
            elif req.channel in ["udn", "storefront_udn", "udon"]:
                ch = "storefront_udn"
            else:
                ch = "online"
            for c in closings:
                c["channel"] = ch

        count = save_onedrive_closings(closings, req.url)
        return {"success": True, "imported_closings": count, "data": closings}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/onedrive/upload")
async def onedrive_upload_file(
    file: UploadFile = File(...),
    channel: str = Form("storefront_kkc")
):
    """Upload Excel/CSV file from local machine as fallback"""
    content = await file.read()
    try:
        try:
            closings = parse_excel_bytes(content)
        except Exception:
            closings = parse_csv_bytes(content)

        if not closings:
            return {"success": False, "error": "ไม่พบข้อมูลแถวรายงานปิดวัน"}

        if channel in ["kkc", "storefront_kkc"]:
            ch = "storefront_kkc"
        elif channel in ["korat", "storefront_korat"]:
            ch = "storefront_korat"
        elif channel in ["udn", "storefront_udn", "udon"]:
            ch = "storefront_udn"
        else:
            ch = "online"
        for c in closings:
            c["channel"] = ch

        count = save_onedrive_closings(closings, file.filename)
        return {"success": True, "imported_closings": count, "data": closings}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/onedrive/paste-text")
def onedrive_paste_closing_text(req: PasteClosingRequest):
    """Parse and import pasted closing table text (e.g. from Excel/closing report)"""
    try:
        if req.channel in ["kkc", "storefront_kkc"]:
            ch = "storefront_kkc"
        elif req.channel in ["korat", "storefront_korat"]:
            ch = "storefront_korat"
        elif req.channel in ["udn", "storefront_udn", "udon"]:
            ch = "storefront_udn"
        else:
            ch = "online"
        closings = parse_pasted_closing_text(req.text, ch)
        if not closings:
            return {"success": False, "error": "ไม่พบข้อมูลแถววันที่ในข้อความที่วาง กรุณาตรวจสอบรูปแบบ"}
        count = save_onedrive_closings(closings, "Pasted Text Report")
        return {"success": True, "imported_closings": count, "data": closings}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/onedrive/reconcile")
def onedrive_reconcile_report(
    start_date: Optional[str] = "2026-08-01",
    end_date: Optional[str] = "2026-09-13",
    channel: str = "online"
):
    """Reconcile daily orders between Telegram/Chat and OneDrive Closing Report"""
    return reconcile_closings_vs_system(start_date, end_date, channel)


@app.post("/api/ads/sync")
def sync_facebook_ads(req: AdsSyncRequest):
    """Manually trigger sync of Facebook Ads spend"""
    res = fetch_and_sync_fb_ads(req.since_date, req.until_date)
    return res


@app.get("/api/sku-costs")
def list_sku_costs():
    """List all SKU cost entries"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM sku_costs ORDER BY sku ASC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


@app.post("/api/sku-costs")
def save_sku_cost(item: SkuCostItem):
    """Add or update an SKU cost and automatically update order_items and orders COGS"""
    conn = get_db_connection()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_sku = item.sku.strip().upper()
    cur.execute("""
        INSERT INTO sku_costs (sku, cost, category, note, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(sku) DO UPDATE SET
            cost = excluded.cost,
            category = excluded.category,
            note = excluded.note,
            updated_at = excluded.updated_at
    """, (clean_sku, item.cost, item.category or "Jeans", item.note or "", now_str))

    # Auto-update order_items where SKU matches exact or starts with this base SKU (e.g. XRP69 -> XRP69ดำ, XRP69ฟ้า)
    cur.execute("""
        UPDATE order_items
        SET unit_cost = ?, total_cost = quantity * ?
        WHERE UPPER(sku) = ? OR UPPER(sku) LIKE ?
    """, (item.cost, item.cost, clean_sku, f"{clean_sku}%"))

    # Recalculate cogs_total in orders table for affected orders
    cur.execute("""
        UPDATE orders
        SET cogs_total = (
            SELECT COALESCE(SUM(total_cost), 0.0)
            FROM order_items
            WHERE order_items.order_id = orders.id
        )
        WHERE id IN (
            SELECT DISTINCT order_id FROM order_items
            WHERE UPPER(sku) = ? OR UPPER(sku) LIKE ?
        )
    """, (clean_sku, f"{clean_sku}%"))

    conn.commit()
    conn.close()
    return {"success": True, "sku": clean_sku, "cost": item.cost}


@app.post("/api/sku-costs/recalculate")
def recalculate_all_order_costs():
    """Recalculate unit_cost and total_cost for all order_items and orders using current sku_costs map"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT sku, cost FROM sku_costs")
    cost_map = {r["sku"].upper(): float(r["cost"]) for r in cur.fetchall()}

    cur.execute("SELECT id, sku, quantity FROM order_items")
    items = cur.fetchall()
    updated_items = 0

    for it in items:
        item_id = it["id"]
        raw_sku = (it["sku"] or "").strip().upper()
        qty = it["quantity"] or 1

        cost = cost_map.get(raw_sku, 0.0)
        if cost == 0.0:
            m = re.match(r"^([A-Z]+)(\d+)", raw_sku)
            if m:
                base_sku = f"{m.group(1)}{m.group(2)}"
                cost = cost_map.get(base_sku, 0.0)

        if cost > 0:
            cur.execute("""
                UPDATE order_items
                SET unit_cost = ?, total_cost = ?
                WHERE id = ?
            """, (cost, cost * qty, item_id))
            updated_items += 1

    # Recalculate all orders cogs_total
    cur.execute("""
        UPDATE orders
        SET cogs_total = (
            SELECT COALESCE(SUM(total_cost), 0.0)
            FROM order_items
            WHERE order_items.order_id = orders.id
        )
    """)
    conn.commit()
    conn.close()
    return {"success": True, "updated_items_count": updated_items}


@app.post("/api/orders/reparse-date")
def reparse_orders_for_date(order_date: str):
    """Re-parse raw_text for all orders on a given YYYY-MM-DD using the latest parser & sku_costs map."""
    from parser import parse_order_message

    sku_map = get_sku_cost_map()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, source_channel, raw_text, order_date, order_time, message_id FROM orders WHERE order_date = ?",
        (order_date.strip(),),
    )
    rows = cur.fetchall()
    updated = 0
    for r in rows:
        oid = r["id"]
        rt = r["raw_text"] or ""
        if not rt.strip():
            continue
        parsed = parse_order_message(
            rt,
            r["source_channel"] or "online",
            sku_map,
            order_date=r["order_date"] or order_date,
            order_time=r["order_time"] or "",
            message_id=r["message_id"],
        )
        if not parsed:
            continue
        cur.execute(
            "UPDATE orders SET total_pieces = ?, total_sales = ?, cogs_total = ?, cod_amount = ?, transfer_amount = ?, payment_method = ? WHERE id = ?",
            (
                int(parsed.get("total_pieces") or 0),
                float(parsed.get("total_sales") or 0),
                float(parsed.get("cogs_total") or 0),
                float(parsed.get("cod_amount") or 0),
                float(parsed.get("transfer_amount") or 0),
                parsed.get("payment_method") or "",
                oid,
            ),
        )
        cur.execute("DELETE FROM order_items WHERE order_id = ?", (oid,))
        for it in (parsed.get("items") or []):
            cur.execute(
                "INSERT INTO order_items (order_id, sku, size, color, quantity, unit_cost, total_cost) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    oid,
                    it.get("sku", ""),
                    it.get("size", ""),
                    it.get("color", ""),
                    int(it.get("quantity") or 1),
                    float(it.get("unit_cost") or 0),
                    float(it.get("total_cost") or 0),
                ),
            )
        updated += 1
    conn.commit()
    conn.close()
    return {"ok": True, "order_date": order_date, "checked": len(rows), "updated": updated}


@app.delete("/api/sku-costs/{sku}")
def delete_sku_cost(sku: str):
    """Delete SKU from master table"""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM sku_costs WHERE sku = ?", (sku.upper(),))
    conn.commit()
    conn.close()
    return {"success": True, "deleted": sku}


SECRET_SETTING_KEYS = {
    "FB_ACCESS_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELETHON_STRING_SESSION",
    "GH_TOKEN",
    "GEMINI_API_KEY",
    "PENDING_PHONE_CODE_HASH",
}


def _mask_secret(val: Any) -> str:
    s = str(val or "")
    if len(s) > 20:
        return f"{s[:8]}...{s[-6:]}"
    if len(s) > 6:
        return f"{s[:3]}...{s[-2:]}"
    return "***" if s else ""


@app.get("/api/settings")
def get_all_settings():
    """Get all settings with secret tokens masked"""
    settings = get_settings()
    masked_settings = {
        k: (_mask_secret(v) if k in SECRET_SETTING_KEYS and v else v)
        for k, v in settings.items()
    }
    return {
        "settings": masked_settings,
        "fb_token_masked": _mask_secret(settings.get("FB_ACCESS_TOKEN", ""))
    }


@app.post("/api/settings")
def save_settings(req: SettingsUpdateRequest):
    """Update settings, ignoring masked secret placeholders"""
    updated = []
    for k, v in req.settings.items():
        if k in SECRET_SETTING_KEYS and isinstance(v, str) and ("..." in v or v == "***"):
            continue
        update_setting(k, v)
        updated.append(k)
    return {"success": True, "updated": updated}


class AiChatRequest(BaseModel):
    prompt: str
    model: Optional[str] = None


@app.post("/api/ai/chat")
def ai_chat_endpoint(req: AiChatRequest):
    """Query the upgraded AI CFO & Growth Strategist engine"""
    from backend.ai_engine import execute_chat_query
    return execute_chat_query(req.prompt, model_name=req.model)


# ---------------- MOUNT UNIFIED AI CHATBOT + ADS MONITOR (/chatbot + /webhook) ---------------- #
_chatbot_dir = os.path.join(BASE_DIR, "chatbot_module")
if os.path.isdir(_chatbot_dir):
    import asyncio as _asyncio
    from fastapi import Request as _Request

    # Hydrate shared env vars from Finance OS SQLite settings if not already set in os.environ
    try:
        _fin_settings = get_settings()
        for _k in [
            "FB_ACCESS_TOKEN", "AD_ACCOUNT_ID", "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_ONLINE_CHAT_ID", "TELEGRAM_KKC_CHAT_ID",
            "TELEGRAM_KORAT_CHAT_ID", "TELEGRAM_UDN_CHAT_ID",
        ]:
            if not os.environ.get(_k) and _fin_settings.get(_k):
                os.environ[_k] = str(_fin_settings[_k])
    except Exception as _e:
        print(f"[Unified] Env hydrate warning: {_e}", flush=True)

    if _chatbot_dir not in sys.path:
        sys.path.insert(0, _chatbot_dir)

    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("chatbot_app_mod", os.path.join(_chatbot_dir, "app.py"))
        _cb_mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_cb_mod)

        app.mount("/chatbot", _cb_mod.app)

        # Expose Facebook Webhook directly at root /webhook (GET verify + POST events)
        @app.get("/webhook")
        async def _root_webhook_get(request: _Request):
            return await _cb_mod.verify_webhook(
                hub_mode=request.query_params.get("hub.mode"),
                hub_verify_token=request.query_params.get("hub.verify_token"),
                hub_challenge=request.query_params.get("hub.challenge"),
            )

        @app.post("/webhook")
        async def _root_webhook_post(request: _Request):
            return await _cb_mod.receive_webhook(request)

        _cb_bg_tasks = []

        async def _self_keepalive_loop():
            """Ping public Render HTTPS URL every 8m so Render Free Tier never idles out even when Local PC is off."""
            import urllib.request as _ureq
            _pub = (os.getenv("RENDER_EXTERNAL_URL") or "https://jeans-finance-os-gma9.onrender.com").rstrip("/")
            await _asyncio.sleep(60)
            while True:
                try:
                    await _asyncio.to_thread(lambda: _ureq.urlopen(f"{_pub}/api/health", timeout=15).read())
                except Exception:
                    pass
                await _asyncio.sleep(480)

        @app.on_event("startup")
        async def _start_chatbot_workers():
            if _IS_LEGACY_RENDER:
                print("[LEGACY RENDER GUARD] Chatbot workers skipped on legacy Render.", flush=True)
                return
            _cb_mod.init_db()
            _cb_mod.meta_client.reload_env()
            for _fn in [
                _cb_mod.poller_loop,
                _cb_mod.followup_loop,
                _cb_mod.learner_loop,
                _cb_mod.self_grill_loop,
                _cb_mod.ads_monitor_loop,
                _self_keepalive_loop,
            ]:
                _cb_bg_tasks.append(_asyncio.create_task(_fn()))
            print("[Unified] ✅ AI Chatbot + Ads Monitor + Telegram Notify + 24/7 Self-Keepalive started at /chatbot & /webhook", flush=True)

        @app.on_event("shutdown")
        async def _stop_chatbot_workers():
            for _t in _cb_bg_tasks:
                _t.cancel()
    except Exception as _cb_err:
        print(f"[Unified] ⚠ Chatbot mount skipped: {_cb_err}", flush=True)


# ---------------- SERVE STATIC FRONTEND ---------------- #
frontend_dir = os.path.join(BASE_DIR, "frontend")
if os.path.exists(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

    @app.get("/")
    def serve_index():
        response = FileResponse(os.path.join(frontend_dir, "index.html"))
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response



if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app:app", host="127.0.0.1", port=8055, reload=True)
