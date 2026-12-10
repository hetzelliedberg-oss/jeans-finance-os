"""Order-by-Order Cross-Audit Engine: Page/Telegram (finance_hub.db) <-> MyOrder.ai."""

import csv
import io
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from db import BKK_TZ, get_conn, utc_now_iso


def _norm_phone(s: str) -> str:
    digits = re.sub(r"\D", "", str(s or ""))
    if digits.startswith("66") and len(digits) >= 11:
        digits = "0" + digits[2:]
    return digits[-10:] if len(digits) >= 9 else digits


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
        """
    )


def parse_myorder_excel_bytes(file_bytes: bytes, filename: str = "") -> List[Dict[str, Any]]:
    """Parse MyOrder exported .xlsx or .csv into normalized order dicts."""
    rows: List[Dict[str, str]] = []
    if (filename or "").lower().endswith(".csv"):
        text = file_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        rows = [dict(r) for r in reader]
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


def run_myorder_cross_audit(orders_in: List[Dict[str, Any]], days_back: int = 3) -> Dict[str, Any]:
    """Upsert synced MyOrder rows and run 5-point Order-by-Order Cross-Audit against finance_hub.db."""
    now_dt = datetime.now(BKK_TZ)
    now_iso = utc_now_iso()

    with get_conn() as conn:
        _ensure_myorder_tables(conn)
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
            # Use tracking_no (globally unique) or date+phone+amount as PK so MyOrder's 1..N row index never overwrites prior months!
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

        date_to = now_dt.strftime("%Y-%m-%d")
        date_from = (now_dt - timedelta(days=max(1, days_back) - 1)).strftime("%Y-%m-%d")
        my_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM myorder_sync WHERE order_date >= ? ORDER BY order_date DESC, order_no DESC",
                (date_from,),
            ).fetchall()
        ]

    # Load real online orders from finance_hub.db for the same window
    page_rows: List[Dict[str, Any]] = []
    for fin_path in (
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "finance_hub.db"),
        "/opt/render/project/src/data/finance_hub.db",
    ):
        if os.path.exists(fin_path):
            try:
                fconn = sqlite3.connect(fin_path, timeout=5.0)
                fconn.row_factory = sqlite3.Row
                for r in fconn.execute(
                    """
                    SELECT id, order_date, customer_name, phone, total_sales, payment_method, sender_name, raw_text
                    FROM orders
                    WHERE source_channel = 'online' AND order_date >= ?
                    ORDER BY order_date DESC, id DESC
                    """,
                    (date_from,),
                ).fetchall():
                    ph = _norm_phone(r["phone"] or "")
                    if not ph:
                        m_p = re.search(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}", r["raw_text"] or "")
                        if m_p:
                            ph = _norm_phone(m_p.group(0))
                    page_rows.append(
                        {
                            "id": r["id"],
                            "order_date": r["order_date"],
                            "customer_name": r["customer_name"] or r["sender_name"] or "-",
                            "phone": ph,
                            "amount": int(round(float(r["total_sales"] or 0))),
                            "payment_method": _norm_payment(r["payment_method"] or ""),
                        }
                    )
                fconn.close()
                break
            except Exception:
                pass

    my_by_phone: Dict[str, List[Dict[str, Any]]] = {}
    for m in my_rows:
        if m["phone"]:
            my_by_phone.setdefault(m["phone"], []).append(m)

    matched = 0
    missing_in_myorder: List[Dict[str, Any]] = []
    mismatches: List[Dict[str, Any]] = []
    for p in page_rows:
        cand_list = my_by_phone.get(p["phone"], []) if p["phone"] else []
        if not cand_list:
            missing_in_myorder.append(p)
        else:
            matched += 1
            best = cand_list[0]
            if (best["amount"] > 0 and abs(best["amount"] - p["amount"]) >= 20) or (
                best["payment_method"] != p["payment_method"]
            ):
                mismatches.append(
                    {
                        "order_no": best["order_no"],
                        "customer_name": best["customer_name"],
                        "phone": p["phone"],
                        "page_amount": p["amount"],
                        "myorder_amount": best["amount"],
                        "page_pay": p["payment_method"],
                        "myorder_pay": best["payment_method"],
                        "order_date": p["order_date"],
                    }
                )

    not_shipped: List[Dict[str, Any]] = []
    returned: List[Dict[str, Any]] = []
    unpaid: List[Dict[str, Any]] = []
    for m in my_rows:
        ps = m.get("parcel_status") or ""
        pay_st = m.get("payment_status") or ""
        trk = m.get("tracking_no") or ""
        age_days = 0
        try:
            age_days = (now_dt.date() - datetime.strptime(m["order_date"], "%Y-%m-%d").date()).days
        except Exception:
            pass

        if any(k in ps for k in ("ตีกลับ", "คืนผู้ส่ง", "นำจ่ายไม่สำเร็จ", "ยกเลิก")):
            returned.append(m)
        if (not trk) or (age_days >= 1 and any(k in ps for k in ("พิมพ์ใบส่งของแล้ว", "รอจัดส่ง", "รอรับพัสดุ"))):
            not_shipped.append(m)
        if age_days >= 2 and "รอชำระเงิน" in pay_st:
            unpaid.append(m)

    report = {
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "synced_at": now_iso,
        "total_page_orders": len(page_rows),
        "total_myorder_orders": len(my_rows),
        "matched_count": matched,
        "missing_in_myorder": missing_in_myorder[:30],
        "not_shipped": not_shipped[:30],
        "mismatches": mismatches[:30],
        "returned": returned[:30],
        "unpaid": unpaid[:30],
        "counts": {
            "missing_in_myorder": len(missing_in_myorder),
            "not_shipped": len(not_shipped),
            "mismatches": len(mismatches),
            "returned": len(returned),
            "unpaid": len(unpaid),
        },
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
                len(page_rows),
                len(my_rows),
                matched,
                len(missing_in_myorder),
                len(not_shipped),
                len(mismatches),
                len(returned),
                len(unpaid),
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
    """Day-by-day + Order-by-Order Forensic Cross-Audit across any date range (e.g. 2026-11-01 to 2026-12-10)."""
    with get_conn() as conn:
        _ensure_myorder_tables(conn)
        my_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM myorder_sync WHERE order_date >= ? AND order_date <= ? ORDER BY order_date DESC, order_no DESC",
                (date_from, date_to),
            ).fetchall()
        ]
        min_max = conn.execute("SELECT MIN(order_date), MAX(order_date), COUNT(*) FROM myorder_sync").fetchone()

    page_rows: List[Dict[str, Any]] = []
    for fin_path in (
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "finance_hub.db"),
        "/opt/render/project/src/data/finance_hub.db",
    ):
        if os.path.exists(fin_path):
            try:
                fconn = sqlite3.connect(fin_path, timeout=5.0)
                fconn.row_factory = sqlite3.Row
                for r in fconn.execute(
                    """
                    SELECT id, order_date, customer_name, phone, total_sales, payment_method, sender_name, raw_text
                    FROM orders
                    WHERE source_channel = 'online' AND order_date >= ? AND order_date <= ?
                    ORDER BY order_date DESC, id DESC
                    """,
                    (date_from, date_to),
                ).fetchall():
                    ph = _norm_phone(r["phone"] or "")
                    if not ph:
                        m_p = re.search(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}", r["raw_text"] or "")
                        if m_p:
                            ph = _norm_phone(m_p.group(0))
                    page_rows.append(
                        {
                            "id": r["id"],
                            "order_date": r["order_date"],
                            "customer_name": r["customer_name"] or r["sender_name"] or "-",
                            "phone": ph,
                            "amount": int(round(float(r["total_sales"] or 0))),
                            "payment_method": _norm_payment(r["payment_method"] or ""),
                        }
                    )
                fconn.close()
                break
            except Exception:
                pass

    my_by_phone: Dict[str, List[Dict[str, Any]]] = {}
    for m in my_rows:
        if m["phone"]:
            my_by_phone.setdefault(m["phone"], []).append(m)

    daily: Dict[str, Dict[str, Any]] = {}
    missing_list: List[Dict[str, Any]] = []
    mismatch_list: List[Dict[str, Any]] = []
    matched = 0
    missing_baht = 0

    for p in page_rows:
        dt = p["order_date"]
        drec = daily.setdefault(dt, {"date": dt, "tg_orders": 0, "tg_sales": 0, "my_orders": 0, "matched": 0, "missing": 0, "missing_sales": 0, "mismatches": 0})
        drec["tg_orders"] += 1
        drec["tg_sales"] += p["amount"]
        cands = my_by_phone.get(p["phone"], []) if p["phone"] else []
        if not cands:
            drec["missing"] += 1
            drec["missing_sales"] += p["amount"]
            missing_baht += p["amount"]
            missing_list.append(p)
        else:
            matched += 1
            drec["matched"] += 1
            best = cands[0]
            if best["amount"] >= 100 and abs(best["amount"] - p["amount"]) >= 20:
                drec["mismatches"] += 1
                mismatch_list.append({
                    "order_date": dt,
                    "order_no": best["order_no"],
                    "customer_name": best["customer_name"],
                    "phone": p["phone"],
                    "tg_amount": p["amount"],
                    "my_amount": best["amount"],
                    "diff": best["amount"] - p["amount"],
                })

    for m in my_rows:
        dt = m["order_date"]
        drec = daily.setdefault(dt, {"date": dt, "tg_orders": 0, "tg_sales": 0, "my_orders": 0, "matched": 0, "missing": 0, "missing_sales": 0, "mismatches": 0})
        drec["my_orders"] += 1

    return {
        "ok": True,
        "date_from": date_from,
        "date_to": date_to,
        "myorder_db_coverage": {"min_date": min_max[0], "max_date": min_max[1], "total_synced": min_max[2]},
        "total_tg_orders": len(page_rows),
        "total_tg_sales": sum(p["amount"] for p in page_rows),
        "total_myorder_orders": len(my_rows),
        "matched_count": matched,
        "missing_count": len(missing_list),
        "missing_sales": missing_baht,
        "mismatch_count": len(mismatch_list),
        "daily_breakdown": sorted(daily.values(), key=lambda x: x["date"], reverse=True),
        "missing_orders": missing_list[:100],
        "mismatches": mismatch_list[:50],
    }
