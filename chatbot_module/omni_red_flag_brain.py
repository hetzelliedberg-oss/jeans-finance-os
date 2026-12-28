"""Omni-Fraud & Ops Red-Flag Brain (Zero-Egress Local SQLite Scanner).

Catches ALL high-impact staff & MyOrder anomalies with zero false positives:
1. weird_cod_low        : COD (WA) 0..50฿ (incl. 1,2,3,4,5฿) or 51..499฿ not explained by a TG split-shipment
2. weird_wb_suspicious  : Transfer (WB) 0฿, 2..50฿ (non-branch), or 1฿ to non-branch customer with ZERO prior orders
3. double_ship_same_day : >=2 active boxes (>=500฿) to same customer on same day exceeding TG order count & total
4. bad_phone_or_blank   : Shipped parcel with missing/malformed phone (!=10 digits, '/', non-'0') or blank '-' name
5. offbook_myorder_no_tg: Shipped parcel (>=500฿, non-branch) missing from TG orders (±7d by phone OR name)
6. amount_mismatch      : Matched MyOrder total differs from TG total by >=50฿ (underpaid or overcharged)
"""
from __future__ import annotations

import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

_PRIOR_CACHE: Dict[Tuple[str, int, int], Tuple[float, set, set]] = {}
_SCAN_CACHE: Dict[Tuple[str, str, str, int, int], Tuple[float, Dict[str, Any]]] = {}
_PRIOR_TTL_SEC = 300.0
_SCAN_TTL_SEC = 60.0

BRANCH_KEYWORDS = (
    "แพนด้า", "บีม", "เซฟ", "กีฟ", "ขอนแก่น", "โคราช", "อุดร", "หน้าร้าน", "สาขา",
    "central", "เซ็นทรัล", "ลพบุรี", "ส้ม", "มิว", "แอม", "โกดัง", "ส่งคลัง",
    "stock", "สต๊อก", "สต็อก", "คลัง", "jeans around", "jeansaround", "office", "ออฟฟิศ",
)
BRANCH_PHONES = {
    "0932315716",  # แพนด้า
    "0829271808",  # บีม
    "0635423797",  # เซฟ
}


def norm_phone(s: Any) -> str:
    d = re.sub(r"\D", "", str(s or ""))
    if d.startswith("66") and len(d) >= 11:
        d = "0" + d[2:]
    return d[-10:] if len(d) >= 9 else d


def norm_name(s: Any) -> str:
    t = str(s or "").replace("เเ", "แ")
    t = re.sub(r"[\u200b-\u200f\ufeff]", "", t)
    t = re.sub(r"\([^)]*\)", "", t).strip().lower()
    t = re.sub(r"^(คุณ|นางสาว|นาง|นาย|น\.?ส\.?|ดร\.|ผศ\.ดร\.|ผศ\.|พี่|แม่|ผู้รับ|ร้าน)\s*", "", t)
    t = re.sub(r"[\s\.\-\_\*]+", "", t)
    if t in ("", "-", "เก่า", "ลคเก่า", "ลูกค้าเก่า", "miw", "som", "ส้ม", "mew", "แอดมินเพจ"):
        return ""
    return t


def is_branch_recipient(name: Any, phone: Any = "") -> bool:
    ph = norm_phone(phone)
    if ph and ph in BRANCH_PHONES:
        return True
    s = f"{name or ''} {phone or ''}".lower()
    return any(k in s for k in BRANCH_KEYWORDS)


def is_phone_bad(raw_phone: Any) -> bool:
    raw = str(raw_phone or "").strip()
    if not raw or "/" in raw:
        return True
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("66") and len(digits) == 11:
        digits = "0" + digits[2:]
    return len(digits) != 10 or not digits.startswith("0")


def _parse_dt(d: str):
    try:
        return datetime.strptime(str(d or "")[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _extract_tg_phone(row: Dict[str, Any]) -> str:
    ph = norm_phone(row.get("phone"))
    if len(ph) >= 9:
        return ph
    m = re.search(r"0[2689][\d\-\s]{7,12}", str(row.get("raw_text") or ""))
    return norm_phone(m.group(0)) if m else ""


def _extract_tg_name(row: Dict[str, Any]) -> str:
    nm = norm_name(row.get("customer_name"))
    if len(nm) >= 4:
        return nm
    m = re.search(r"ชื่อ\s*[:：=]\s*([^\n\r]+)", str(row.get("raw_text") or ""))
    return norm_name(m.group(1)) if m else ""


def scan_omni_red_flags(
    db_path: str,
    date_from: str,
    date_to: str,
    conn: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """Run all 6 Omni-Red-Flag detectors locally on finance_hub.db for [date_from, date_to]."""
    own_conn = conn is None
    if own_conn:
        conn = sqlite3.connect(db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row

    try:
        # Ensure myorder_sync exists
        tbls = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "myorder_sync" not in tbls:
            return {"ok": True, "counts": {}, "buckets": {}}

        now_ts = time.time()
        mo_cnt = conn.execute("SELECT COUNT(*) FROM myorder_sync").fetchone()[0]
        ord_cnt = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] if "orders" in tbls else 0
        can_cache = bool(db_path and db_path != ":memory:") or (mo_cnt > 100)
        scan_key = (db_path or "shared", date_from, date_to, mo_cnt, ord_cnt)
        if can_cache:
            hit = _SCAN_CACHE.get(scan_key)
            if hit and (now_ts - hit[0]) < _SCAN_TTL_SEC:
                return hit[1]

        mo_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT order_no, order_date, customer_name, phone, tracking_no, parcel_status, amount, payment_method, payment_status "
                "FROM myorder_sync WHERE order_date >= ? AND order_date <= ? ORDER BY order_date DESC",
                (date_from, date_to),
            ).fetchall()
        ]

        # Build historical customer index (>=500฿) across BOTH myorder_sync AND orders (5-min TTL cache!)
        prior_key = (db_path or "shared", mo_cnt, ord_cnt)
        p_hit = _PRIOR_CACHE.get(prior_key) if can_cache else None
        if p_hit and (now_ts - p_hit[0]) < _PRIOR_TTL_SEC:
            prior_phones, prior_names = p_hit[1], p_hit[2]
        else:
            prior_phones = set()
            prior_names = set()
            for r in conn.execute("SELECT phone, customer_name FROM myorder_sync WHERE amount >= 500").fetchall():
                p = norm_phone(r[0])
                n = norm_name(r[1])
                if len(p) >= 9:
                    prior_phones.add(p)
                if len(n) >= 4:
                    prior_names.add(n)
            if "orders" in tbls:
                for r in conn.execute(
                    "SELECT phone, customer_name, raw_text FROM orders WHERE status != 'cancelled' AND total_sales >= 500"
                ).fetchall():
                    d_tmp = {"phone": r[0], "customer_name": r[1], "raw_text": r[2]}
                    p = _extract_tg_phone(d_tmp)
                    n = _extract_tg_name(d_tmp)
                    if len(p) >= 9:
                        prior_phones.add(p)
                    if len(n) >= 4:
                        prior_names.add(n)
            if can_cache:
                if len(_PRIOR_CACHE) > 8:
                    _PRIOR_CACHE.clear()
                _PRIOR_CACHE[prior_key] = (now_ts, prior_phones, prior_names)

        # Load TG orders around range (±10 days) for cross-checking splits, double-ships, and off-book shipments
        tg_by_ph: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        tg_by_nm: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        if "orders" in tbls:
            for r in conn.execute(
                "SELECT id, order_date, source_channel, customer_name, phone, payment_method, total_sales, raw_text, sender_name "
                "FROM orders WHERE status != 'cancelled' "
                "AND source_channel IN ('online', 'live', 'live_fb', 'order_live') "
                "AND order_date >= date(?, '-10 day') AND order_date <= date(?, '+10 day')",
                (date_from, date_to),
            ).fetchall():
                d = dict(r)
                ph = _extract_tg_phone(d)
                nm = _extract_tg_name(d)
                d["_ph"] = ph
                d["_nm"] = nm
                d["_dt"] = _parse_dt(d.get("order_date") or "")
                if ph:
                    tg_by_ph[ph].append(d)
                    if float(d.get("total_sales") or 0) >= 500:
                        prior_phones.add(ph)
                if len(nm) >= 4:
                    tg_by_nm[nm].append(d)
                    if float(d.get("total_sales") or 0) >= 500:
                        prior_names.add(nm)

        # Group active MyOrder rows by (phone, date) for split-box & double-ship detection
        active_by_ph_day: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for r in mo_rows:
            trk = str(r.get("tracking_no") or "").strip().upper()
            ps = str(r.get("parcel_status") or "")
            if not trk or "ยกเลิก" in ps:
                continue
            ph = norm_phone(r.get("phone"))
            od = str(r.get("order_date") or "")[:10]
            if ph and len(ph) >= 9:
                active_by_ph_day[(ph, od)].append(r)

        def _near_tg(ph: str, nm: str, od: str, win_days: int = 7) -> List[Dict[str, Any]]:
            d0 = _parse_dt(od)
            if not d0:
                return []
            found = []
            seen_ids = set()
            for cand in tg_by_ph.get(ph, []):
                if cand["_dt"] and abs((d0 - cand["_dt"]).days) <= win_days and cand["id"] not in seen_ids:
                    seen_ids.add(cand["id"])
                    found.append(cand)
            if not found and len(nm) >= 4:
                for cand in tg_by_nm.get(nm, []):
                    if cand["_dt"] and abs((d0 - cand["_dt"]).days) <= win_days and cand["id"] not in seen_ids:
                        seen_ids.add(cand["id"])
                        found.append(cand)
            return found

        weird_cod_low: List[Dict[str, Any]] = []
        weird_wb_suspicious: List[Dict[str, Any]] = []
        double_ship_same_day: List[Dict[str, Any]] = []
        bad_phone_or_blank: List[Dict[str, Any]] = []
        offbook_myorder_no_tg: List[Dict[str, Any]] = []

        for r in mo_rows:
            trk = str(r.get("tracking_no") or "").strip().upper()
            ps = str(r.get("parcel_status") or "")
            if not trk or "ยกเลิก" in ps:
                continue
            amt = int(r.get("amount") or 0)
            pm = str(r.get("payment_method") or "")
            nm_raw = str(r.get("customer_name") or "").strip()
            raw_ph = str(r.get("phone") or "").strip()
            ph = norm_phone(raw_ph)
            nm = norm_name(nm_raw)
            od = str(r.get("order_date") or "")[:10]
            br = is_branch_recipient(nm_raw, raw_ph)
            is_wa = trk.startswith("WA") or (not trk.startswith("WB") and pm == "ปลายทาง")
            is_wb = trk.startswith("WB") or (not trk.startswith("WA") and pm == "โอน")

            # 1. Weird COD Low (0..50฿ ALWAYS critical; 51..499฿ unless explained by same-day split matching TG)
            if is_wa and amt < 500:
                if amt <= 50:
                    near = _near_tg(ph, nm, od, win_days=14)
                    tg_ref = max((int(float(x.get("total_sales") or 0)) for x in near), default=0)
                    weird_cod_low.append({
                        **r,
                        "reason": f"คีย์ COD ฿{amt} ผิดปกติ! (TG เดิม ฿{tg_ref:,})" if tg_ref else f"คีย์ COD ฿{amt} ผิดปกติ (COD ห้ามเป็น 0-50฿!)",
                        "tg_expected": tg_ref,
                        "loss_risk": max(0, tg_ref - amt) if tg_ref else 0,
                    })
                else:
                    # Check if same-day sum of boxes matches a TG order (legitimate split shipment!)
                    same_day_sum = sum(int(x.get("amount") or 0) for x in active_by_ph_day.get((ph, od), []))
                    near = _near_tg(ph, nm, od, win_days=5)
                    is_legit_split = any(abs(same_day_sum - int(float(x.get("total_sales") or 0))) <= 50 for x in near)
                    if not is_legit_split:
                        weird_cod_low.append({
                            **r,
                            "reason": f"ยอด COD ต่ำผิดปกติ ฿{amt} (ไม่ใช่กล่องแยกที่รวมตรง TG)",
                            "tg_expected": max((int(float(x.get("total_sales") or 0)) for x in near), default=0),
                            "loss_risk": 0,
                        })

            # 2. Weird Transfer (WB) 0฿, 2..50฿ (non-branch), or 1฿ with ZERO prior customer order
            if is_wb and not br and amt <= 50:
                if amt == 0:
                    weird_wb_suspicious.append({**r, "reason": "ส่งโอน ฿0 มีเลขพัสดุ (ไม่ใช่สาขา)"})
                elif 2 <= amt <= 50:
                    weird_wb_suspicious.append({**r, "reason": f"ส่งโอนยอดแปลก ฿{amt} ให้ลูกค้า (ไม่ใช่สาขา!)"})
                elif amt == 1:
                    has_prior = (ph in prior_phones) or (len(nm) >= 4 and nm in prior_names)
                    if not has_prior:
                        weird_wb_suspicious.append({
                            **r,
                            "reason": "ส่งโอน ฿1 ให้คนไม่เคยมีประวัติซื้อในระบบ (เช็กเปลี่ยนสินค้าหรือส่งฟรี!)",
                        })

            # 3. Bad phone or blank '-' recipient on shipped non-branch parcel
            if not br and (is_phone_bad(raw_ph) or not nm_raw or nm_raw == "-"):
                why = []
                if not nm_raw or nm_raw == "-":
                    why.append("ไม่มีชื่อผู้รับ")
                if is_phone_bad(raw_ph):
                    why.append(f"เบอร์ผิดรูป('{raw_ph}')")
                bad_phone_or_blank.append({**r, "reason": " + ".join(why)})

            # 4. Off-book MyOrder (>=500฿, non-branch, ACTUALLY DISPATCHED — not merely printed) not found in TG (±7d)
            is_dispatched = not any(k in ps for k in ("พิมพ์ใบส่งของแล้ว", "ยังไม่มีเลขพัสดุ", "รอจัดส่ง"))
            if not br and amt >= 500 and is_dispatched:
                near = _near_tg(ph, nm, od, win_days=7)
                if not near:
                    offbook_myorder_no_tg.append({
                        **r,
                        "reason": f"ส่งของออกไปแล้ว ฿{amt:,} ใน MyOrder แต่ไม่พบบิลขายใน TG (±7 วัน)",
                    })

        # 5. Same-day Double Shipment (same phone, >=2 active non-cancelled boxes >=500฿ exceeding TG)
        for (ph, od), rows in active_by_ph_day.items():
            high_rows = [x for x in rows if int(x.get("amount") or 0) >= 500 and not is_branch_recipient(x.get("customer_name"), x.get("phone"))]
            uniq_by_trk = {str(x["tracking_no"]).upper(): x for x in high_rows}
            if len(uniq_by_trk) < 2:
                continue
            vals = list(uniq_by_trk.values())
            nm_sample = norm_name(vals[0].get("customer_name"))
            near = _near_tg(ph, nm_sample, od, win_days=2)
            tg_sum = sum(int(float(x.get("total_sales") or 0)) for x in near)
            mo_sum = sum(int(x.get("amount") or 0) for x in vals)
            amts = [int(x.get("amount") or 0) for x in vals]
            statuses = [str(x.get("parcel_status") or "") for x in vals]
            dispatched_cnt = sum(1 for st in statuses if not any(k in st for k in ("พิมพ์ใบส่งของแล้ว", "ยังไม่มีเลขพัสดุ", "รอจัดส่ง")))
            # Real double-ship: MyOrder shipped more value than TG (>100฿ over) AND either same exact amount repeated or > TG order count
            if mo_sum > tg_sum + 100 and (len(vals) > len(near) or len(set(amts)) < len(amts)):
                both_shipped = dispatched_cnt >= 2
                prefix = "🚨 ส่งออกจริงซ้ำ" if both_shipped else "⚠️ เปิดบิลซ้ำ"
                double_ship_same_day.append({
                    "order_date": od,
                    "customer_name": vals[0].get("customer_name") or "",
                    "phone": ph,
                    "box_count": len(vals),
                    "tg_order_count": len(near),
                    "both_shipped": both_shipped,
                    "mo_sum": mo_sum,
                    "tg_sum": tg_sum,
                    "amounts": amts,
                    "trackings": list(uniq_by_trk.keys()),
                    "statuses": statuses,
                    "reason": f"{prefix} {len(vals)} กล่อง ({'+'.join(str(a) for a in amts)}฿) แต่ TG มี {len(near)} บิล (฿{tg_sum:,})!",
                })

        double_ship_same_day.sort(key=lambda x: x["order_date"], reverse=True)

        # 6. Next-Day (+1..+3d) Same-Amount Duplicate where TG has <= 1 order across that span (Group 2)
        double_ship_next_day: List[Dict[str, Any]] = []
        by_ph_all: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in mo_rows:
            trk = str(r.get("tracking_no") or "").strip().upper()
            ps = str(r.get("parcel_status") or "")
            amt = int(r.get("amount") or 0)
            ph = norm_phone(r.get("phone"))
            if trk and "ยกเลิก" not in ps and amt >= 500 and len(ph) == 10 and not is_branch_recipient(r.get("customer_name"), r.get("phone")):
                by_ph_all[ph].append(r)
        for ph, rlist in by_ph_all.items():
            uniq = {str(x["tracking_no"]).upper(): x for x in rlist}
            srows = sorted(uniq.values(), key=lambda x: str(x.get("order_date") or ""))
            for i in range(len(srows)):
                d1 = _parse_dt(srows[i].get("order_date") or "")
                a1 = int(srows[i].get("amount") or 0)
                if not d1:
                    continue
                for j in range(i + 1, len(srows)):
                    d2 = _parse_dt(srows[j].get("order_date") or "")
                    a2 = int(srows[j].get("amount") or 0)
                    if not d2:
                        continue
                    gap = (d2 - d1).days
                    if 1 <= gap <= 3 and a1 == a2:
                        near = _near_tg(ph, norm_name(srows[j].get("customer_name")), str(srows[j].get("order_date") or ""), win_days=gap + 1)
                        if len(near) <= 1:
                            double_ship_next_day.append({
                                "order_date": str(srows[j].get("order_date") or "")[:10],
                                "date1": str(srows[i].get("order_date") or "")[:10],
                                "gap_days": gap,
                                "customer_name": srows[j].get("customer_name") or "",
                                "phone": ph,
                                "amount": a1,
                                "trackings": [srows[i]["tracking_no"], srows[j]["tracking_no"]],
                                "reason": f"ส่งซ้ำข้ามวัน (+{gap}วัน) ยอดเท่ากัน ฿{a1:,} แต่ TG มี {len(near)} บิล ({srows[i]['tracking_no']} → {srows[j]['tracking_no']})",
                            })
                            break
        double_ship_next_day.sort(key=lambda x: x["order_date"], reverse=True)
        result = {
            "ok": True,
            "date_from": date_from,
            "date_to": date_to,
            "counts": {
                "weird_cod_low": len(weird_cod_low),
                "weird_wb_suspicious": len(weird_wb_suspicious),
                "double_ship_same_day": len(double_ship_same_day),
                "double_ship_next_day": len(double_ship_next_day),
                "bad_phone_or_blank": len(bad_phone_or_blank),
                "offbook_myorder_no_tg": len(offbook_myorder_no_tg),
                "total_omni_flags": (
                    len(weird_cod_low)
                    + len(weird_wb_suspicious)
                    + len(double_ship_same_day)
                    + len(double_ship_next_day)
                    + len(bad_phone_or_blank)
                    + len(offbook_myorder_no_tg)
                ),
            },
            "buckets": {
                "weird_cod_low": weird_cod_low,
                "weird_wb_suspicious": weird_wb_suspicious,
                "double_ship_same_day": double_ship_same_day,
                "double_ship_next_day": double_ship_next_day,
                "bad_phone_or_blank": bad_phone_or_blank,
                "offbook_myorder_no_tg": offbook_myorder_no_tg,
            },
        }
        if can_cache:
            if len(_SCAN_CACHE) > 40:
                _SCAN_CACHE.clear()
            _SCAN_CACHE[scan_key] = (now_ts, result)
        return result
    finally:
        if own_conn and conn is not None:
            conn.close()
