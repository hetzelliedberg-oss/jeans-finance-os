"""Jeans Around Audit Factory: 8-Point Zero-False-Positive Order-by-Order Cross-Audit Engine.
Cross-checks Telegram Online Orders (finance_hub.db) <-> MyOrder.ai (myorder_sync) <-> Payment/Shipping integrity.
"""

import csv
import io
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from db import BKK_TZ, get_conn, utc_now_iso


def _norm_phone(s: str) -> str:
    digits = re.sub(r"\D", "", str(s or ""))
    if digits.startswith("66") and len(digits) >= 11:
        digits = "0" + digits[2:]
    return digits[-10:] if len(digits) >= 9 else digits


def _norm_name(s: str) -> str:
    t = str(s or "").replace("เเ", "แ")
    t = re.sub(r"[\u200b-\u200f\ufeff]", "", t)
    t = re.sub(r"\([^)]*\)", "", t)
    t = t.strip().lower()
    t = re.sub(r"^(คุณ|นางสาว|นาง|นาย|น\.?ส\.?|ดร\.|ผศ\.ดร\.|ผศ\.|พี่|แม่|ผู้รับ)\s*", "", t)
    t = re.sub(r"[\s\.\-\_\*]+", "", t)
    if t in ("", "เก่า", "ลคเก่า", "ลูกค้าเก่า", "miw", "som", "ส้ม", "mew", "แอดมินเพจ"):
        return ""
    return t


def _norm_date(s: str) -> str:
    txt = str(s or "").strip()
    if not txt:
        return datetime.now(BKK_TZ).strftime("%Y-%m-%d")
    m_ymd = re.search(r"(\d{4})-(\d{2})-(\d{2})", txt)
    if m_ymd:
        return f"{m_ymd.group(1)}-{m_ymd.group(2)}-{m_ymd.group(3)}"
    m_dmy = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y > 2400:
            y -= 543
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return datetime.now(BKK_TZ).strftime("%Y-%m-%d")


def _norm_payment(raw_amt_or_pay: str) -> str:
    t = str(raw_amt_or_pay or "").upper()
    if "COD" in t or "ปลายทาง" in t:
        return "ปลายทาง"
    if "BANK" in t or "โอน" in t or "TRANSFER" in t:
        return "โอน"
    return "ปลายทาง"


def _norm_amount(val: Any) -> int:
    m = re.search(r"[\d,]+(?:\.\d+)?", str(val or ""))
    if not m:
        return 0
    try:
        return int(round(float(m.group(0).replace(",", ""))))
    except Exception:
        return 0


def _parse_date_obj(s: str):
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _get_fin_hub_path() -> Optional[str]:
    for p in (
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "finance_hub.db"),
        "/opt/render/project/src/data/finance_hub.db",
    ):
        if os.path.exists(p):
            return p
    return None


def _ensure_myorder_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS myorder_sync (
            order_no TEXT PRIMARY KEY,
            customer_name TEXT,
            phone TEXT,
            tracking_no TEXT,
            parcel_status TEXT,
            amount INTEGER DEFAULT 0,
            payment_method TEXT,
            payment_status TEXT,
            order_date TEXT,
            raw_date TEXT,
            synced_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS myorder_audit_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date_from TEXT,
            date_to TEXT,
            total_page_orders INTEGER DEFAULT 0,
            total_myorder_orders INTEGER DEFAULT 0,
            matched_count INTEGER DEFAULT 0,
            missing_in_myorder_count INTEGER DEFAULT 0,
            not_shipped_count INTEGER DEFAULT 0,
            mismatch_count INTEGER DEFAULT 0,
            returned_count INTEGER DEFAULT 0,
            unpaid_count INTEGER DEFAULT 0,
            report_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS myorder_wallet_sync (
            tx_key TEXT PRIMARY KEY,
            tx_date TEXT,
            tx_datetime TEXT,
            page_type TEXT,
            description TEXT,
            item_count INTEGER DEFAULT 0,
            amount REAL DEFAULT 0,
            amount_note TEXT,
            balance REAL DEFAULT 0,
            status TEXT,
            synced_at TEXT NOT NULL
        );
        """
    )


def _get_persistent_conn() -> Tuple[sqlite3.Connection, bool]:
    """Prefer finance_hub.db so myorder_sync persists alongside orders across restarts; fallback to chatbot.db."""
    fp = _get_fin_hub_path()
    if fp:
        c = sqlite3.connect(fp, timeout=10.0)
        c.row_factory = sqlite3.Row
        _ensure_myorder_tables(c)
        return c, True
    return None, False


def find_returned_customer_history(customer_name: str = "", phone: str = "") -> List[Dict[str, Any]]:
    """Return all past 'พัสดุตีกลับ' rows from myorder_sync matching customer phone or normalized name."""
    ph = _norm_phone(phone)
    nm = _norm_name(customer_name)
    if not ph and len(nm) < 5:
        return []
    conn, ok = _get_persistent_conn()
    if not ok or conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT order_date, customer_name, phone, tracking_no, amount, parcel_status FROM myorder_sync WHERE parcel_status LIKE '%ตีกลับ%' ORDER BY order_date DESC LIMIT 1000"
        ).fetchall()
        hits: List[Dict[str, Any]] = []
        seen_trk = set()
        for r in rows:
            r_ph = _norm_phone(r["phone"] or "")
            r_nm = _norm_name(r["customer_name"] or "")
            matched = (
                (ph and len(ph) >= 9 and r_ph == ph)
                or (len(nm) >= 6 and len(r_nm) >= 6 and nm == r_nm)
                or (len(nm) >= 9 and len(r_nm) >= 9 and (nm in r_nm or r_nm in nm))
            )
            if matched:
                k = r["tracking_no"] or f"{r['order_date']}_{r['amount']}"
                if k not in seen_trk:
                    seen_trk.add(k)
                    hits.append(dict(r))
        return hits
    except Exception:
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def find_latest_parcel_for_customer(customer_name: str = "", phone: str = "", days: int = 21) -> Optional[Dict[str, Any]]:
    """Zero-egress lookup in myorder_sync for a customer's latest real parcel (last N days) so AI never leaves tracking queries on Read!"""
    ph = _norm_phone(phone)
    nm = _norm_name(customer_name)
    if not ph and len(nm) < 4:
        return None
    conn, ok = _get_persistent_conn()
    if not ok or conn is None:
        return None
    try:
        d_from = (datetime.now(BKK_TZ) - timedelta(days=max(1, days))).strftime("%Y-%m-%d")
        rows = conn.execute(
            "SELECT order_date, customer_name, phone, tracking_no, parcel_status, amount FROM myorder_sync "
            "WHERE order_date >= ? AND tracking_no != '' AND parcel_status NOT LIKE '%ยกเลิก%' "
            "ORDER BY order_date DESC LIMIT 1500",
            (d_from,),
        ).fetchall()
        for r in rows:
            r_ph = _norm_phone(r["phone"] or "")
            r_nm = _norm_name(r["customer_name"] or "")
            if (ph and len(ph) >= 9 and r_ph == ph) or (len(nm) >= 4 and r_nm and (nm == r_nm or (len(nm) >= 6 and (nm in r_nm or r_nm in nm)))):
                return dict(r)
        return None
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _upsert_myorder_rows_to_conn(conn: sqlite3.Connection, orders_in: List[Dict[str, Any]], now_iso: str) -> int:
    _ensure_myorder_tables(conn)
    count = 0
    for o in orders_in:
        order_no = str(o.get("order_no") or "").strip()
        if not order_no:
            continue
        phone = _norm_phone(o.get("phone") or "")
        raw_trk = str(o.get("tracking_no") or "").strip()
        m_trk = re.search(r"[A-Z]{2}\d{9}TH|TH\d{10,}", raw_trk.upper())
        trk = m_trk.group(0) if m_trk else raw_trk
        amt = _norm_amount(o.get("amount"))
        pay_m = _norm_payment(o.get("payment_method") or str(o.get("amount") or ""))
        odate = _norm_date(o.get("order_date") or o.get("raw_date") or "")
        pk = trk if len(trk) >= 10 else f"{odate}_{phone}_{amt}_{order_no}"
        conn.execute(
            """
            INSERT INTO myorder_sync (
                order_no, customer_name, phone, tracking_no, parcel_status,
                amount, payment_method, payment_status, order_date, raw_date, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_no) DO UPDATE SET
                customer_name=excluded.customer_name,
                phone=COALESCE(NULLIF(excluded.phone,''), myorder_sync.phone),
                tracking_no=COALESCE(NULLIF(excluded.tracking_no,''), myorder_sync.tracking_no),
                parcel_status=COALESCE(NULLIF(excluded.parcel_status,''), myorder_sync.parcel_status),
                amount=CASE WHEN excluded.amount > 0 THEN excluded.amount ELSE myorder_sync.amount END,
                payment_method=excluded.payment_method,
                payment_status=COALESCE(NULLIF(excluded.payment_status,''), myorder_sync.payment_status),
                order_date=excluded.order_date,
                raw_date=excluded.raw_date,
                synced_at=excluded.synced_at
            """,
            (
                pk,
                str(o.get("customer_name") or "-").strip(),
                phone,
                trk,
                str(o.get("parcel_status") or "").strip(),
                amt,
                pay_m,
                str(o.get("payment_status") or "").strip(),
                odate,
                str(o.get("raw_date") or odate).strip(),
                now_iso,
            ),
        )
        count += 1
    return count


def _load_myorder_rows(date_from: str, date_to: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load merged MyOrder rows from finance_hub.db + chatbot.db within [date_from-1d, date_to+3d]."""
    d_from_ext = date_from
    d_to_ext = date_to
    try:
        d_from_ext = (datetime.strptime(date_from, "%Y-%m-%d").date() - timedelta(days=1)).strftime("%Y-%m-%d")
        d_to_ext = (datetime.strptime(date_to, "%Y-%m-%d").date() + timedelta(days=3)).strftime("%Y-%m-%d")
    except Exception:
        pass

    merged: Dict[str, Dict[str, Any]] = {}
    cov = {"min_date": None, "max_date": None, "total_synced": 0}

    # 1. Read from finance_hub.db (persistent)
    fconn, ok = _get_persistent_conn()
    if ok and fconn:
        try:
            for r in fconn.execute(
                "SELECT * FROM myorder_sync WHERE order_date >= ? AND order_date <= ? ORDER BY order_date DESC",
                (d_from_ext, d_to_ext),
            ).fetchall():
                d = dict(r)
                merged[d["order_no"]] = d
            mm = fconn.execute("SELECT MIN(order_date), MAX(order_date), COUNT(*) FROM myorder_sync").fetchone()
            if mm and mm[2]:
                cov = {"min_date": mm[0], "max_date": mm[1], "total_synced": int(mm[2])}
        finally:
            fconn.close()

    # 2. Merge from chatbot.db
    with get_conn() as conn:
        _ensure_myorder_tables(conn)
        for r in conn.execute(
            "SELECT * FROM myorder_sync WHERE order_date >= ? AND order_date <= ? ORDER BY order_date DESC",
            (d_from_ext, d_to_ext),
        ).fetchall():
            d = dict(r)
            merged.setdefault(d["order_no"], d)
        mm = conn.execute("SELECT MIN(order_date), MAX(order_date), COUNT(*) FROM myorder_sync").fetchone()
        if mm and mm[2] and int(mm[2]) > cov["total_synced"]:
            cov = {"min_date": mm[0], "max_date": mm[1], "total_synced": int(mm[2])}

    return list(merged.values()), cov


def _load_telegram_orders(date_from: str, date_to: str) -> List[Dict[str, Any]]:
    fp = _get_fin_hub_path()
    if not fp:
        return []
    out: List[Dict[str, Any]] = []
    try:
        fconn = sqlite3.connect(fp, timeout=5.0)
        fconn.row_factory = sqlite3.Row
        for r in fconn.execute(
            """
            SELECT id, order_date, order_time, customer_name, phone, total_sales, payment_method, sender_name, raw_text
            FROM orders
            WHERE source_channel IN ('online', 'live', 'live_fb', 'order_live') AND order_date >= ? AND order_date <= ?
            ORDER BY order_date DESC, order_time DESC, id DESC
            """,
            (date_from, date_to),
        ).fetchall():
            raw = r["raw_text"] or ""
            ph = _norm_phone(r["phone"] or "")
            if not ph:
                m_p = re.search(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}", raw)
                if m_p:
                    ph = _norm_phone(m_p.group(0))
            m_adm = re.search(r"admin\s*[:：]\s*([^\n]+)", raw, re.I)
            adm = (m_adm.group(1).strip().lower() if m_adm else (r["sender_name"] or "-").strip().lower()).split()[0]
            sku_line = ""
            for ln in raw.splitlines():
                if any(k in ln for k in ("จำนวน", "AR", "XRP", "XP", "JA", "JN")):
                    sku_line = ln.strip()[:70]
                    break
            # Extract REAL recipient name & FB name from raw_text so we NEVER show 'เก่า**'
            real_name = (r["customer_name"] or "").strip()
            m_real = re.search(r"ชื่อ\s*[:：]\s*([^\n]+)", raw)
            if m_real and len(m_real.group(1).strip()) >= 2:
                real_name = m_real.group(1).strip()
            m_fb = re.search(r"(?:facebook|fb)\s*[:：]\s*([^\n]+)", raw, re.I)
            fb_str = m_fb.group(1).strip() if m_fb else ""
            if (not real_name or "เก่า" in real_name) and fb_str:
                real_name = fb_str
            display_name = f"{real_name} (FB: {fb_str})" if (fb_str and fb_str.lower() not in real_name.lower()) else (real_name or r["sender_name"] or "-")
            otime = str(r["order_time"] or "").strip()
            time_hhmm = ""
            m_tm = re.search(r"(\d{2}:\d{2})", otime)
            if m_tm:
                time_hhmm = m_tm.group(1)
            out.append(
                {
                    "id": r["id"],
                    "order_date": r["order_date"],
                    "order_time": time_hhmm,
                    "customer_name": display_name,
                    "norm_name": _norm_name(real_name or fb_str),
                    "phone": ph,
                    "amount": int(round(float(r["total_sales"] or 0))),
                    "payment_method": _norm_payment(r["payment_method"] or ""),
                    "admin": adm,
                    "sku": sku_line,
                }
            )
        fconn.close()
    except Exception:
        pass
    return out


def parse_myorder_excel_bytes(file_bytes: bytes, filename: str = "") -> List[Dict[str, Any]]:
    """Parse MyOrder exported .xlsx or .csv into normalized order dicts."""
    rows: List[Dict[str, str]] = []
    if (filename or "").lower().endswith(".csv"):
        text = file_bytes.decode("utf-8-sig", errors="replace")
        rows = [dict(r) for r in csv.DictReader(io.StringIO(text))]
    else:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
        data = list(ws.iter_rows(values_only=True))
        if len(data) >= 2:
            headers = [str(h or "").strip() for h in data[0]]
            for r in data[1:]:
                if not any(r):
                    continue
                rows.append({headers[i]: str(r[i] if i < len(r) and r[i] is not None else "").strip() for i in range(len(headers))})

    def pick(row: Dict[str, str], keys: tuple) -> str:
        for k, v in row.items():
            kl = k.lower()
            if any(cand in kl for cand in keys) and str(v).strip():
                return str(v).strip()
        return ""

    out: List[Dict[str, Any]] = []
    for idx, r in enumerate(rows, 1):
        order_no = pick(r, ("คำสั่งซื้อ", "order", "เลขที่", "รหัส")) or f"XLS_{idx}"
        cname = pick(r, ("ชื่อลูกค้า", "ผู้รับ", "customer", "name"))
        phone = _norm_phone(pick(r, ("เบอร์", "โทร", "phone", "tel")))
        tracking = pick(r, ("เลขพัสดุ", "การจัดส่ง", "tracking", "ems"))
        m_trk = re.search(r"[A-Z]{2}\d{9}TH|TH\d{10,}", tracking.upper())
        if m_trk:
            tracking = m_trk.group(0)
        p_status = pick(r, ("สถานะพัสดุ", "parcel", "ขนส่ง"))
        amt_raw = pick(r, ("ยอดเงิน", "ยอดรวม", "amount", "total", "ราคา"))
        pay_raw = pick(r, ("ช่องทางชำระ", "วิธีชำระ", "payment")) or amt_raw
        pay_status = pick(r, ("การดำเนินการ", "สถานะชำระ", "สถานะโอน", "paid"))
        dt_raw = pick(r, ("วันที่สั่งซื้อ", "วันที่", "date", "created"))
        if not phone and not cname:
            continue
        out.append(
            {
                "order_no": order_no,
                "customer_name": cname or "-",
                "phone": phone,
                "tracking_no": tracking,
                "parcel_status": p_status,
                "amount": _norm_amount(amt_raw),
                "payment_method": _norm_payment(pay_raw),
                "payment_status": pay_status,
                "order_date": _norm_date(dt_raw),
                "raw_date": dt_raw,
            }
        )
    return out


def run_audit_factory(date_from: str, date_to: str) -> Dict[str, Any]:
    """8-Point Zero-False-Positive Audit Factory Engine:
    - +-3 day rollover window (fixes end-of-month false missing)
    - Split-shipment SUM grouping (fixes false underpaid alerts like 1,090+300=1,390)
    - Name-match fallback for no-phone Telegram orders
    - Detects all 8 red-flag buckets + money integrity score."""
    now_dt = datetime.now(BKK_TZ)
    my_rows, cov = _load_myorder_rows(date_from, date_to)
    tg_rows = _load_telegram_orders(date_from, date_to)

    my_by_phone: Dict[str, List[Dict[str, Any]]] = {}
    my_by_name: Dict[str, List[Dict[str, Any]]] = {}
    for m in my_rows:
        if m.get("phone"):
            my_by_phone.setdefault(m["phone"], []).append(m)
        nn = _norm_name(m.get("customer_name") or "")
        if nn:
            my_by_name.setdefault(nn, []).append(m)

    paid_not_shipped: List[Dict[str, Any]] = []
    cod_not_shipped: List[Dict[str, Any]] = []
    real_underpaid: List[Dict[str, Any]] = []
    split_shipments: List[Dict[str, Any]] = []
    exact_dups_tg: List[Dict[str, Any]] = []
    payment_swaps: List[Dict[str, Any]] = []
    daily: Dict[str, Dict[str, Any]] = {}

    # Pre-index TG order dates per phone so delayed split-shipment check never steals another TG order's box!
    tg_dates_by_phone: Dict[str, List[datetime]] = {}
    for p in tg_rows:
        if p["phone"]:
            do = _parse_date_obj(p["order_date"])
            if do:
                tg_dates_by_phone.setdefault(p["phone"], []).append(do)

    matched_total = 0
    matched_by_name = 0
    tg_seen_dup: Dict[Tuple[str, str, int, str], Dict[str, Any]] = {}

    # Pre-group same-day multi-order customers (phone + order_date) for strict 1-to-1 bill matching!
    tg_by_phone_date: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for p in tg_rows:
        if p.get("phone"):
            tg_by_phone_date.setdefault((p["phone"], p["order_date"]), []).append(p)
    consumed_mo_keys: set = set()

    # Process exact-amount matching bills first within each (phone, date) so Order #1 (999) consumes MO 999 before Order #2 (1100) checks remaining MO bills
    def _mo_key(m: Dict[str, Any]) -> str:
        return str(m.get("tracking_no") or m.get("order_no") or id(m))

    for p in tg_rows:
        dt = p["order_date"]
        d_obj = _parse_date_obj(dt)
        drec = daily.setdefault(
            dt,
            {"date": dt, "tg_orders": 0, "tg_sales": 0, "my_orders": 0, "matched": 0, "missing": 0, "missing_sales": 0, "underpaid": 0},
        )
        drec["tg_orders"] += 1
        drec["tg_sales"] += p["amount"]

        # Exact same-day duplicate check (same phone + same amount + same SKU)
        if p["phone"] and p["sku"]:
            dkey = (dt, p["phone"], p["amount"], p["sku"])
            if dkey in tg_seen_dup:
                exact_dups_tg.append({"order_date": dt, "phone": p["phone"], "customer_name": p["customer_name"], "amount": p["amount"], "sku": p["sku"], "admin": p["admin"]})
            else:
                tg_seen_dup[dkey] = p

        # Match MyOrder within [-1 day, +3 days] window by phone FIRST, then [+4..+14 days] ONLY if not matched!
        # NEVER match an old order from a different month/year (prevents VIP cross-order false positives like Ratchanee!).
        cands: List[Dict[str, Any]] = []
        used_name_fallback = False
        if p["phone"] and p["phone"] in my_by_phone:
            for m in my_by_phone[p["phone"]]:
                md = _parse_date_obj(m.get("order_date") or "")
                if d_obj and md and -1 <= (md - d_obj).days <= 3:
                    cands.append(m)
            # Delayed pre-order fallback: [+4..+14 days] ONLY (never backwards into prior months/years!)
            if not cands and d_obj:
                for m in my_by_phone[p["phone"]]:
                    md = _parse_date_obj(m.get("order_date") or "")
                    if md and 4 <= (md - d_obj).days <= 14:
                        cands.append(m)
            # Exact-amount delayed pre-order fallback (+15..+45 days ONLY when amount matches within ±5฿!)
            if not cands and d_obj:
                for m in my_by_phone[p["phone"]]:
                    md = _parse_date_obj(m.get("order_date") or "")
                    if md and 15 <= (md - d_obj).days <= 45 and abs(int(m.get("amount") or 0) - p["amount"]) <= 5:
                        cands.append(m)
        if not cands and p["norm_name"] and p["norm_name"] in my_by_name:
            for m in my_by_name[p["norm_name"]]:
                md = _parse_date_obj(m.get("order_date") or "")
                if d_obj and md and -1 <= (md - d_obj).days <= 14:
                    cands.append(m)
                    used_name_fallback = True
        if not cands and p["norm_name"] and len(p["norm_name"]) >= 5 and d_obj:
            pn = p["norm_name"]
            for m_name, m_list in my_by_name.items():
                if not m_name or len(m_name) < 4:
                    continue
                if m_name in pn or pn in m_name:
                    for m in m_list:
                        md = _parse_date_obj(m.get("order_date") or "")
                        if md and -1 <= (md - d_obj).days <= 3 and abs(int(m.get("amount") or 0) - p["amount"]) <= 20:
                            cands.append(m)
                            used_name_fallback = True
                    if cands:
                        break

        # Strict 1-to-1 Multi-Order Matching when a customer has 2+ TG bills on the same day (e.g., 999 + 1,100):
        # - Case A: MyOrder has 2 separate bills (999 & 1,100) -> each TG bill consumes its exact MyOrder bill 1-to-1!
        # - Case B: MyOrder only has 1 bill (999) -> Bill #1 matches 999, Bill #2 (1,100) has 0 remaining MO bills -> flagged as MISSING (paid_not_shipped / cod_not_shipped), NEVER falsely as underpaid!
        # - Case C: MyOrder combined both into 1 box (2,099) -> sum(TG) == sum(MO) -> both matched!
        same_day_siblings = tg_by_phone_date.get((p.get("phone") or "", dt), []) if p.get("phone") else []
        is_combined_box_match = False
        if len(same_day_siblings) >= 2 and cands:
            tracked_pool = [m for m in cands if m.get("tracking_no")] or cands
            uniq_pool = {_mo_key(m): m for m in tracked_pool}
            tg_day_sum = sum(int(s.get("amount") or 0) for s in same_day_siblings)
            mo_pool_sum = sum(int(m.get("amount") or 0) for m in uniq_pool.values())
            if abs(tg_day_sum - mo_pool_sum) <= 20:
                is_combined_box_match = True
            else:
                avail = [m for k, m in uniq_pool.items() if k not in consumed_mo_keys]
                exact_m = next((m for m in avail if abs(int(m.get("amount") or 0) - int(p.get("amount") or 0)) <= 20), None)
                if exact_m is not None:
                    consumed_mo_keys.add(_mo_key(exact_m))
                    cands = [exact_m]
                else:
                    # Only take an unconsumed bill if it isn't reserved for an exact-match sibling on the same day!
                    sibling_amounts = [int(s.get("amount") or 0) for s in same_day_siblings if s is not p]
                    non_reserved = [m for m in avail if not any(abs(int(m.get("amount") or 0) - sa) <= 20 for sa in sibling_amounts)]
                    if non_reserved:
                        consumed_mo_keys.add(_mo_key(non_reserved[0]))
                        cands = [non_reserved[0]]
                    else:
                        cands = []

        if not cands:
            drec["missing"] += 1
            drec["missing_sales"] += p["amount"]
            if p["payment_method"] == "โอน":
                paid_not_shipped.append(p)
            else:
                cod_not_shipped.append(p)
            continue

        matched_total += 1
        drec["matched"] += 1
        if used_name_fallback:
            matched_by_name += 1

        # Split-shipment aware amount check: sum ONLY bills that have a tracking_no (ignore unshipped draft bills!)
        tracked_cands = [m for m in cands if m.get("tracking_no")]
        active_cands = tracked_cands if tracked_cands else cands
        # Deduplicate by tracking_no
        uniq_active = { (m.get("tracking_no") or m["order_no"]): m for m in active_cands }
        mo_sum = sum(int(m.get("amount") or 0) for m in uniq_active.values())

        # Payment method swap check (TG โอน <-> MyOrder ปลายทาง) — ONLY same-order date window [-1..+7 days] AND amount within ±100฿!
        mo_methods = {m.get("payment_method") for m in uniq_active.values() if m.get("payment_method") and int(m.get("amount") or 0) >= 100}
        if len(mo_methods) == 1 and d_obj:
            first_m = list(uniq_active.values())[0]
            fmd = _parse_date_obj(first_m.get("order_date") or "")
            same_order_window = bool(fmd and -1 <= (fmd - d_obj).days <= 7)
            mo_pm = next(iter(mo_methods))
            tg_pm = p.get("payment_method") or ""
            if same_order_window and abs(mo_sum - p["amount"]) <= 100 and ((tg_pm == "โอน" and mo_pm == "ปลายทาง") or (tg_pm == "ปลายทาง" and mo_pm == "โอน")):
                payment_swaps.append(
                    {
                        "order_date": dt,
                        "myorder_date": first_m.get("order_date") or "",
                        "customer_name": p["customer_name"],
                        "phone": p["phone"],
                        "admin": p["admin"],
                        "amount": p["amount"],
                        "myorder_amount": mo_sum,
                        "tg_method": tg_pm,
                        "myorder_method": mo_pm,
                        "swap_type": "TGโอน→MOปลายทาง" if tg_pm == "โอน" else "TGปลายทาง→MOโอน",
                        "tracking_no": first_m.get("tracking_no") or first_m["order_no"],
                        "parcel_status": first_m.get("parcel_status") or "",
                        "payment_status": first_m.get("payment_status") or "",
                    }
                )

        # Delayed Split-Shipment check (+4 to +45 days): e.g. Sarinya 3,960 on 31/03 + 2,580 on 22/04 = 6,540!
        delayed_matched = False
        if mo_sum >= 300 and (p["amount"] - mo_sum) >= 50 and p["phone"] and p["phone"] in my_by_phone and d_obj:
            shortfall_need = p["amount"] - mo_sum
            other_tg_dates = [td for td in tg_dates_by_phone.get(p["phone"], []) if td != d_obj]
            later_cands = []
            for lm in my_by_phone[p["phone"]]:
                lk = lm.get("tracking_no") or lm["order_no"]
                if lk in uniq_active:
                    continue
                lmd = _parse_date_obj(lm.get("order_date") or "")
                if not lmd:
                    continue
                diff_d = (lmd - d_obj).days
                if 4 <= diff_d <= 45 and int(lm.get("amount") or 0) >= 50:
                    # Make sure this later MyOrder bill isn't matching a separate TG order on that later date
                    if not any(-1 <= (lmd - otd).days <= 3 for otd in other_tg_dates):
                        later_cands.append((diff_d, lm))
            # Check single delayed box or sum of delayed boxes matching shortfall
            for diff_d, lm in later_cands:
                if abs(int(lm.get("amount") or 0) - shortfall_need) <= 20:
                    uniq_active[lm.get("tracking_no") or lm["order_no"]] = lm
                    mo_sum += int(lm.get("amount") or 0)
                    delayed_matched = True
                    break
            if not delayed_matched and len(later_cands) >= 2:
                tot_later = sum(int(lm.get("amount") or 0) for _, lm in later_cands)
                if abs(tot_later - shortfall_need) <= 20:
                    for _, lm in later_cands:
                        uniq_active[lm.get("tracking_no") or lm["order_no"]] = lm
                    mo_sum += tot_later
                    delayed_matched = True

        # Zipcode parse guard (e.g., 10700 / 10150 when admin left amount blank in TG)
        is_zipcode_bug = (p["amount"] >= 10000 and mo_sum <= 3000)

        if len(uniq_active) >= 2 and abs(mo_sum - p["amount"]) <= 20:
            split_shipments.append(
                {
                    "order_date": dt,
                    "customer_name": p["customer_name"],
                    "phone": p["phone"],
                    "tg_amount": p["amount"],
                    "myorder_sum": mo_sum,
                    "box_count": len(uniq_active),
                    "delayed_split": delayed_matched,
                    "trackings": [m.get("tracking_no") or m["order_no"] for m in uniq_active.values()],
                }
            )
        elif not is_zipcode_bug and not is_combined_box_match and mo_sum >= 300 and (p["amount"] - mo_sum) >= 50:
            first_m = list(uniq_active.values())[0]
            drec["underpaid"] += 1
            real_underpaid.append(
                {
                    "order_date": dt,
                    "myorder_date": first_m.get("order_date") or "",
                    "customer_name": p["customer_name"],
                    "phone": p["phone"],
                    "admin": p["admin"],
                    "tg_amount": p["amount"],
                    "myorder_amount": mo_sum,
                    "shortfall": p["amount"] - mo_sum,
                    "order_no": first_m["order_no"],
                }
            )

    # Scan MyOrder rows inside [date_from, date_to] for shipping, money collection, lifecycle & EXTRA/EXCHANGE red flags
    stuck_printed: List[Dict[str, Any]] = []
    no_tracking_ghost: List[Dict[str, Any]] = []
    cod_unpaid_overdue: List[Dict[str, Any]] = []
    returned_or_cancelled: List[Dict[str, Any]] = []
    extra_in_myorder: List[Dict[str, Any]] = []
    exchange_1baht: List[Dict[str, Any]] = []
    # 4 Real-Time MyOrder Lifecycle Buckets requested by Owner
    myorder_issues: List[Dict[str, Any]] = []
    myorder_paid_in: List[Dict[str, Any]] = []
    myorder_delivered: List[Dict[str, Any]] = []
    my_in_range = 0

    tg_phones_set = {p["phone"] for p in tg_rows if p["phone"]}
    tg_names_set = {p["norm_name"] for p in tg_rows if p["norm_name"]}

    for m in my_rows:
        md_str = m.get("order_date") or ""
        if not (date_from <= md_str <= date_to):
            continue
        my_in_range += 1
        drec = daily.setdefault(
            md_str,
            {"date": md_str, "tg_orders": 0, "tg_sales": 0, "my_orders": 0, "matched": 0, "missing": 0, "missing_sales": 0, "underpaid": 0},
        )
        drec["my_orders"] += 1

        # Extract HH:MM time from MyOrder raw_date if present
        m_tm = re.search(r"(\d{2}:\d{2})", str(m.get("raw_date") or ""))
        if m_tm:
            m["order_time"] = m_tm.group(1)

        ps = m.get("parcel_status") or ""
        pay_st = m.get("payment_status") or ""
        trk = m.get("tracking_no") or ""
        amt_m = int(m.get("amount") or 0)
        md_obj = _parse_date_obj(md_str)
        age_days = (now_dt.date() - md_obj).days if md_obj else 0

        is_already_done = ("ชำระเงินแล้ว" in pay_st) or any(k in ps for k in ("รับพัสดุ", "นำจ่ายสำเร็จ", "จ่ายเงิน COD", "เซ็นรับ", "จัดส่งสำเร็จ"))
        if any(k in ps for k in ("ตีกลับ", "คืนผู้ส่ง", "ยกเลิก")):
            returned_or_cancelled.append(m)
        elif any(k in ps for k in ("ติดปัญหา", "นำจ่ายไม่สำเร็จ", "ไม่สำเร็จ", "ปฏิเสธ", "ติดต่อไม่ได้", "เลื่อน")):
            myorder_issues.append(m)
        elif not trk and age_days >= 1 and not is_already_done:
            no_tracking_ghost.append(m)
            myorder_issues.append(m)
        elif age_days >= 2 and any(k in ps for k in ("พิมพ์ใบส่งของแล้ว", "รอจัดส่ง", "รอรับพัสดุ")):
            stuck_printed.append(m)
            myorder_issues.append(m)

        if "ชำระเงินแล้ว" in pay_st:
            myorder_paid_in.append(m)
        if any(k in ps for k in ("รับพัสดุ", "นำจ่ายสำเร็จ", "จ่ายเงิน COD", "เซ็นรับ", "จัดส่งสำเร็จ")):
            myorder_delivered.append(m)

        is_signed_cod = any(k in ps for k in ("รับพัสดุ", "นำจ่ายสำเร็จ", "เซ็นรับ", "จัดส่งสำเร็จ"))
        cod_min_days = 7 if is_signed_cod else 5
        if (
            age_days >= cod_min_days
            and "รอชำระเงิน" in pay_st
            and m.get("payment_method") == "ปลายทาง"
            and not any(k in ps for k in ("ตีกลับ", "คืนผู้ส่ง", "ยกเลิก", "พิมพ์ใบส่งของแล้ว"))
        ):
            cod_unpaid_overdue.append(m)

        # Reverse audit (MyOrder -> Telegram): catch 1-baht free exchanges/reships & extra MyOrder bills not in TG!
        if 0 < amt_m <= 50:
            exchange_1baht.append(m)
        elif m.get("phone") and m["phone"] not in tg_phones_set and _norm_name(m.get("customer_name") or "") not in tg_names_set:
            extra_in_myorder.append(m)

    tg_cnt = len(tg_rows)
    tg_sales = sum(p["amount"] for p in tg_rows)
    fulfillment_pct = round((matched_total / tg_cnt * 100.0), 1) if tg_cnt > 0 else 100.0
    leak_baht = (
        sum(x["amount"] for x in paid_not_shipped)
        + sum(x["shortfall"] for x in real_underpaid)
        + sum(int(x.get("amount") or 0) for x in stuck_printed)
    )
    # Honest Data Completeness Check so UI NEVER shows misleading green '0' when MyOrder isn't synced for this range!
    if my_in_range == 0 and tg_cnt > 0:
        sync_health = "MISSING_MYORDER"
        sync_warning = f"ยังไม่มีข้อมูล MyOrder ช่วง {date_from} ถึง {date_to} (MyOrder = 0 บิล จาก Telegram {tg_cnt} บิล) — ตัวเลข 0 ในหมวด MyOrder ยังสรุปไม่ได้ว่าไม่มีปัญหา! กรุณาล้างช่องค้นหาบนหน้า MyOrder แล้วกด 'สั่ง Chrome กวาด MyOrder' หรืออัปโหลด Excel"
    elif tg_cnt > 0 and my_in_range < tg_cnt * 0.6:
        sync_health = "PARTIAL"
        sync_warning = f"ข้อมูล MyOrder ช่วงนี้ยังไม่ครบ ({my_in_range} บิล จาก Telegram {tg_cnt} บิล = {round(my_in_range/tg_cnt*100)}%) — กวาดเพิ่มใน MyOrder หรืออัปโหลด Excel เพื่อให้ผล Audit ครบ 100%"
    else:
        sync_health = "COMPLETE"
        sync_warning = ""

    return {
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "generated_at": utc_now_iso(),
        "sync_health": sync_health,
        "sync_warning": sync_warning,
        "myorder_db_coverage": cov,
        "summary": {
            "tg_orders": tg_cnt,
            "tg_sales": tg_sales,
            "myorder_orders": my_in_range,
            "matched_count": matched_total,
            "matched_by_name": matched_by_name,
            "fulfillment_pct": fulfillment_pct,
            "urgent_leak_baht": leak_baht,
        },
        "lifecycle": {
            "issues_count": len(myorder_issues),
            "issues_baht": sum(int(x.get("amount") or 0) for x in myorder_issues),
            "returned_count": len(returned_or_cancelled),
            "returned_baht": sum(int(x.get("amount") or 0) for x in returned_or_cancelled),
            "paid_in_count": len(myorder_paid_in),
            "paid_in_baht": sum(int(x.get("amount") or 0) for x in myorder_paid_in),
            "paid_in_transfer": sum(1 for x in myorder_paid_in if x.get("payment_method") == "โอน"),
            "paid_in_cod": sum(1 for x in myorder_paid_in if x.get("payment_method") != "โอน"),
            "delivered_count": len(myorder_delivered),
            "delivered_baht": sum(int(x.get("amount") or 0) for x in myorder_delivered),
            "delivered_transfer": sum(1 for x in myorder_delivered if x.get("payment_method") == "โอน"),
            "delivered_cod": sum(1 for x in myorder_delivered if x.get("payment_method") != "โอน"),
        },
        "counts": {
            "myorder_issues": len(myorder_issues),
            "myorder_paid_in": len(myorder_paid_in),
            "myorder_delivered": len(myorder_delivered),
            "paid_not_shipped": len(paid_not_shipped),
            "cod_not_shipped": len(cod_not_shipped),
            "stuck_printed": len(stuck_printed),
            "no_tracking_ghost": len(no_tracking_ghost),
            "real_underpaid": len(real_underpaid),
            "cod_unpaid_overdue": len(cod_unpaid_overdue),
            "returned_or_cancelled": len(returned_or_cancelled),
            "split_shipments": len(split_shipments),
            "exact_dups_tg": len(exact_dups_tg),
            "payment_swaps": len(payment_swaps),
            "exchange_1baht": len(exchange_1baht),
            "extra_in_myorder": len(extra_in_myorder),
        },
        "buckets": {
            "myorder_issues": myorder_issues[:80],
            "myorder_paid_in": myorder_paid_in[:80],
            "myorder_delivered": myorder_delivered[:80],
            "paid_not_shipped": paid_not_shipped[:60],
            "cod_not_shipped": cod_not_shipped[:80],
            "stuck_printed": stuck_printed[:60],
            "no_tracking_ghost": no_tracking_ghost[:60],
            "real_underpaid": real_underpaid[:80],
            "cod_unpaid_overdue": cod_unpaid_overdue[:60],
            "returned_or_cancelled": returned_or_cancelled[:60],
            "split_shipments": split_shipments[:100],
            "exact_dups_tg": exact_dups_tg[:40],
            "payment_swaps": payment_swaps[:100],
            "exchange_1baht": exchange_1baht[:60],
            "extra_in_myorder": extra_in_myorder[:60],
        },
        "daily_breakdown": sorted(daily.values(), key=lambda x: x["date"], reverse=True),
    }


def run_myorder_cross_audit(orders_in: List[Dict[str, Any]], days_back: int = 3) -> Dict[str, Any]:
    """Upsert synced MyOrder rows into BOTH persistent finance_hub.db and chatbot.db, then run Audit Factory."""
    now_dt = datetime.now(BKK_TZ)
    now_iso = utc_now_iso()

    if orders_in:
        fconn, ok = _get_persistent_conn()
        if ok and fconn:
            try:
                _upsert_myorder_rows_to_conn(fconn, orders_in, now_iso)
                fconn.commit()
            finally:
                fconn.close()
        with get_conn() as conn:
            _upsert_myorder_rows_to_conn(conn, orders_in, now_iso)

    date_to = now_dt.strftime("%Y-%m-%d")
    date_from = (now_dt - timedelta(days=max(1, days_back) - 1)).strftime("%Y-%m-%d")
    fac = run_audit_factory(date_from, date_to)

    # Backward-compatible report shape for existing /api/myorder-audit/latest & Chrome badge
    missing_all = fac["buckets"]["paid_not_shipped"] + fac["buckets"]["cod_not_shipped"]
    not_shipped_all = fac["buckets"]["stuck_printed"] + fac["buckets"]["no_tracking_ghost"]
    report = {
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "synced_at": now_iso,
        "total_page_orders": fac["summary"]["tg_orders"],
        "total_myorder_orders": fac["summary"]["myorder_orders"],
        "matched_count": fac["summary"]["matched_count"],
        "fulfillment_pct": fac["summary"]["fulfillment_pct"],
        "missing_in_myorder": missing_all[:30],
        "not_shipped": not_shipped_all[:30],
        "mismatches": fac["buckets"]["real_underpaid"][:30],
        "returned": fac["buckets"]["returned_or_cancelled"][:30],
        "unpaid": fac["buckets"]["cod_unpaid_overdue"][:30],
        "counts": {
            "missing_in_myorder": fac["counts"]["paid_not_shipped"] + fac["counts"]["cod_not_shipped"],
            "not_shipped": fac["counts"]["stuck_printed"] + fac["counts"]["no_tracking_ghost"],
            "mismatches": fac["counts"]["real_underpaid"],
            "returned": fac["counts"]["returned_or_cancelled"],
            "unpaid": fac["counts"]["cod_unpaid_overdue"],
        },
        "factory": fac,
    }

    with get_conn() as conn:
        _ensure_myorder_tables(conn)
        conn.execute(
            """
            INSERT INTO myorder_audit_runs (
                date_from, date_to, total_page_orders, total_myorder_orders, matched_count,
                missing_in_myorder_count, not_shipped_count, mismatch_count, returned_count, unpaid_count,
                report_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                date_from,
                date_to,
                report["total_page_orders"],
                report["total_myorder_orders"],
                report["matched_count"],
                report["counts"]["missing_in_myorder"],
                report["counts"]["not_shipped"],
                report["counts"]["mismatches"],
                report["counts"]["returned"],
                report["counts"]["unpaid"],
                json.dumps(report, ensure_ascii=False),
                now_iso,
            ),
        )
    return report


def get_latest_myorder_audit() -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        _ensure_myorder_tables(conn)
        row = conn.execute("SELECT report_json FROM myorder_audit_runs ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        try:
            return json.loads(row["report_json"])
        except Exception:
            return None


def run_myorder_range_audit(date_from: str, date_to: str) -> Dict[str, Any]:
    """Legacy wrapper delegating to zero-false-positive Audit Factory engine."""
    fac = run_audit_factory(date_from, date_to)
    missing_all = fac["buckets"]["paid_not_shipped"] + fac["buckets"]["cod_not_shipped"]
    return {
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "myorder_db_coverage": fac["myorder_db_coverage"],
        "total_tg_orders": fac["summary"]["tg_orders"],
        "total_tg_sales": fac["summary"]["tg_sales"],
        "total_myorder_orders": fac["summary"]["myorder_orders"],
        "matched_count": fac["summary"]["matched_count"],
        "missing_count": fac["counts"]["paid_not_shipped"] + fac["counts"]["cod_not_shipped"],
        "missing_sales": sum(x["amount"] for x in missing_all),
        "mismatch_count": fac["counts"]["real_underpaid"],
        "daily_breakdown": fac["daily_breakdown"],
        "missing_orders": missing_all[:100],
        "mismatches": fac["buckets"]["real_underpaid"][:50],
        "factory": fac,
    }


def _parse_float_signed(val: Any) -> float:
    m = re.search(r"([+-]?\s*[\d,]+(?:\.\d+)?)", str(val or ""))
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(",", "").replace(" ", ""))
    except Exception:
        return 0.0


def upsert_wallet_rows(rows_in: List[Dict[str, Any]], page_type: str = "wallet") -> int:
    now_iso = utc_now_iso()
    saved = 0

    def _do_upsert(conn: sqlite3.Connection) -> int:
        _ensure_myorder_tables(conn)
        cnt = 0
        for r in rows_in:
            dt_raw = str(r.get("tx_datetime") or "").strip()
            if not dt_raw:
                continue
            tx_date = _norm_date(dt_raw)
            desc = str(r.get("description") or "").strip()
            icnt = int(r.get("item_count") or 0)
            amt = _parse_float_signed(r.get("amount"))
            bal = _parse_float_signed(r.get("balance"))
            anote = str(r.get("amount_note") or "").strip()
            st = str(r.get("status") or "").strip()
            pt = str(r.get("page_type") or page_type or "wallet").strip()
            tx_key = f"{pt}|{dt_raw}|{desc[:60]}|{amt:.2f}|{bal:.2f}"
            conn.execute(
                """
                INSERT INTO myorder_wallet_sync (
                    tx_key, tx_date, tx_datetime, page_type, description,
                    item_count, amount, amount_note, balance, status, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tx_key) DO UPDATE SET
                    status=COALESCE(NULLIF(excluded.status,''), myorder_wallet_sync.status),
                    amount_note=COALESCE(NULLIF(excluded.amount_note,''), myorder_wallet_sync.amount_note),
                    synced_at=excluded.synced_at
                """,
                (tx_key, tx_date, dt_raw, pt, desc, icnt, amt, anote, bal, st, now_iso),
            )
            cnt += 1
        conn.commit()
        return cnt

    pconn, ok = _get_persistent_conn()
    if ok and pconn is not None:
        try:
            saved = _do_upsert(pconn)
        finally:
            pconn.close()
    with get_conn() as conn:
        if saved == 0:
            saved = _do_upsert(conn)
        else:
            _do_upsert(conn)
    return saved


def build_wallet_audit_report(days: int = 30) -> Dict[str, Any]:
    now_dt = datetime.now(BKK_TZ)
    d_to = now_dt.strftime("%Y-%m-%d")
    d_from = (now_dt - timedelta(days=max(1, days) - 1)).strftime("%Y-%m-%d")
    rows: List[Dict[str, Any]] = []
    mo_daily_counts: Dict[str, int] = {}

    pconn, ok = _get_persistent_conn()
    conn_use = pconn if (ok and pconn is not None) else None
    try:
        if conn_use is not None:
            _ensure_myorder_tables(conn_use)
            rows = [
                dict(r)
                for r in conn_use.execute(
                    "SELECT * FROM myorder_wallet_sync WHERE tx_date >= ? AND tx_date <= ? ORDER BY tx_date DESC, tx_datetime DESC",
                    (d_from, d_to),
                ).fetchall()
            ]
            for mr in conn_use.execute(
                "SELECT order_date, COUNT(DISTINCT tracking_no) AS c FROM myorder_sync WHERE order_date >= ? AND order_date <= ? AND tracking_no != '' GROUP BY order_date",
                (d_from, d_to),
            ).fetchall():
                mo_daily_counts[mr["order_date"]] = int(mr["c"] or 0)
        else:
            with get_conn() as c2:
                _ensure_myorder_tables(c2)
                rows = [
                    dict(r)
                    for r in c2.execute(
                        "SELECT * FROM myorder_wallet_sync WHERE tx_date >= ? AND tx_date <= ? ORDER BY tx_date DESC, tx_datetime DESC",
                        (d_from, d_to),
                    ).fetchall()
                ]
    finally:
        if pconn is not None:
            pconn.close()

    overcharged_base: List[Dict[str, Any]] = []
    extra_surcharges: List[Dict[str, Any]] = []
    cancelled_rows: List[Dict[str, Any]] = []
    refund_rows: List[Dict[str, Any]] = []
    cod_rows: List[Dict[str, Any]] = []
    daily_charged_pcs: Dict[str, int] = {}
    daily_charged_baht: Dict[str, float] = {}
    total_base_pcs = 0
    total_base_baht = 0.0
    total_surcharge_baht = 0.0
    total_cancelled_baht = 0.0
    total_refunded_baht = 0.0

    SURCHARGE_KW = ("ส่วนต่าง", "น้ำหนัก", "ห่างไกล", "พื้นที่ห่างไกล", "ค่าปรับ", "หักเพิ่ม", "ปรับยอด", "ค่าบริการเพิ่ม")
    for r in rows:
        desc = r.get("description") or ""
        anote = r.get("amount_note") or ""
        amt = float(r.get("amount") or 0.0)
        icnt = int(r.get("item_count") or 0)
        dt = r.get("tx_date") or ""

        if "สร้างเลขพัสดุ" in desc and icnt > 0:
            total_base_pcs += icnt
            total_base_baht += abs(amt)
            daily_charged_pcs[dt] = daily_charged_pcs.get(dt, 0) + icnt
            daily_charged_baht[dt] = daily_charged_baht.get(dt, 0.0) + abs(amt)
            unit_rate = round(abs(amt) / icnt, 2)
            if abs(unit_rate - 19.0) > 0.05:
                overcharged_base.append({**r, "unit_rate": unit_rate, "expected": round(icnt * 19.0, 2), "diff": round(abs(amt) - icnt * 19.0, 2)})
        if any(k in desc for k in SURCHARGE_KW):
            total_surcharge_baht += abs(amt)
            extra_surcharges.append(r)
        if "ยกเลิกพัสดุ" in desc:
            total_cancelled_baht += abs(amt)
            cancelled_rows.append(r)
        if ("คืนเงิน" in desc and "ยกเลิกพัสดุ" not in desc) or (amt < 0 and ("คืน" in desc or "ยกเลิก" in desc or "คืนเงิน" in anote)):
            total_refunded_baht += abs(amt)
            refund_rows.append(r)
        if "cod" in desc.lower() or "ปลายทาง" in desc:
            cod_rows.append(r)

    daily_vs_mo: List[Dict[str, Any]] = []
    over_count_days: List[Dict[str, Any]] = []
    for dt in sorted(daily_charged_pcs.keys(), reverse=True):
        w_pcs = daily_charged_pcs[dt]
        m_pcs = mo_daily_counts.get(dt, 0)
        diff = w_pcs - m_pcs
        rec = {"date": dt, "wallet_charged_pcs": w_pcs, "wallet_charged_baht": round(daily_charged_baht.get(dt, 0.0), 2), "myorder_unique_trackings": m_pcs, "diff_pcs": diff}
        daily_vs_mo.append(rec)
        if diff > 2:
            over_count_days.append(rec)

    unrefunded_cancel_baht = round(max(0.0, total_cancelled_baht - total_refunded_baht), 2)
    total_red_flags = len(overcharged_base) + len(extra_surcharges) + (1 if unrefunded_cancel_baht >= 19.0 else 0) + len(over_count_days)

    return {
        "ok": True,
        "date_from": d_from,
        "date_to": d_to,
        "total_wallet_rows": len(rows),
        "summary": {
            "total_base_pcs": total_base_pcs,
            "total_base_baht": round(total_base_baht, 2),
            "avg_rate_per_parcel": round(total_base_baht / total_base_pcs, 2) if total_base_pcs else 0.0,
            "overcharged_base_count": len(overcharged_base),
            "extra_surcharges_count": len(extra_surcharges),
            "total_surcharge_baht": round(total_surcharge_baht, 2),
            "cancelled_count": len(cancelled_rows),
            "total_cancelled_baht": round(total_cancelled_baht, 2),
            "total_refunded_baht": round(total_refunded_baht, 2),
            "unrefunded_cancel_baht": unrefunded_cancel_baht,
            "over_count_days": len(over_count_days),
            "total_red_flags": total_red_flags,
        },
        "overcharged_base": overcharged_base[:50],
        "extra_surcharges": extra_surcharges[:50],
        "cancelled_rows": cancelled_rows[:50],
        "refund_rows": refund_rows[:50],
        "cod_rows": cod_rows[:50],
        "daily_vs_myorder": daily_vs_mo[:31],
    }
