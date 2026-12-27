"""24/7 Cloud-Direct Thailand Post Official API Tracking Sync (Runs on Render V3 even when ALL local PCs are OFF).

Uses Thailand Post Official Track & Trace REST API (https://track.thailandpost.co.th/developer — FREE):
  1. POST https://trackapi.thailandpost.co.th/post/api/v1/authenticate/token
  2. POST https://trackapi.thailandpost.co.th/post/api/v1/track  (batch up to 50 barcodes/call)

Updates `myorder_sync.parcel_status` + `synced_at` directly in local SQLite (`finance_hub.db`) for all active
WA...TH / WB...TH parcels from the last 21 days so Delivery-Fail, At-Branch >=3d, Signed-COD-Unpaid >=5d, and
Returned alerts fire 24/7 with ZERO local PC / Chrome required!
"""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from db import get_settings, update_setting

BKK = timezone(timedelta(hours=7))
AUTH_URL = "https://trackapi.thailandpost.co.th/post/api/v1/authenticate/token"
TRACK_URL = "https://trackapi.thailandpost.co.th/post/api/v1/track"

_TOKEN_CACHE: Dict[str, Any] = {"token": "", "expires_ts": 0.0}
_LAST_POLL_TS: float = 0.0


def get_thaipost_api_key() -> str:
    st = get_settings()
    return (st.get("THAIPOST_API_TOKEN") or os.getenv("THAIPOST_API_TOKEN", "") or "").strip()


def _get_session_token(api_key: str) -> Optional[str]:
    now = time.time()
    if _TOKEN_CACHE["token"] and now < _TOKEN_CACHE["expires_ts"] - 300:
        return _TOKEN_CACHE["token"]
    try:
        r = requests.post(
            AUTH_URL,
            headers={"Authorization": f"Token {api_key}", "Content-Type": "application/json"},
            json={},
            timeout=12,
        )
        if r.status_code != 200:
            return None
        data = r.json() or {}
        tok = (data.get("token") or "").strip()
        if not tok:
            return None
        _TOKEN_CACHE["token"] = tok
        # Official token lasts up to 30 days; refresh conservatively every 12h
        _TOKEN_CACHE["expires_ts"] = now + 12 * 3600
        return tok
    except Exception:
        return None


def map_thaipost_status(status_code: str, status_desc: str, delivery_desc: str = "") -> str:
    """Map official Thailand Post status code + description onto canonical MyOrder parcel_status strings."""
    code = str(status_code or "").strip()
    desc = f"{status_desc or ''} {delivery_desc or ''}".strip()
    if code == "203" or any(k in desc for k in ("ส่งคืนผู้ฝาก", "ตีคืน", "ตีกลับ", "คืนผู้ส่ง")):
        return "พัสดุตีกลับ"
    if code == "501" or "นำจ่ายสำเร็จ" in desc:
        return "รับพัสดุ"
    if code == "401" or any(k in desc for k in ("นำจ่ายไม่สำเร็จ", "ไม่สำเร็จ", "ออกใบแจ้ง", "ติดต่อผู้รับไม่ได้", "เลื่อน")):
        return "นำจ่ายไม่สำเร็จ"
    if code == "206" or "ถึงที่ทำการไปรษณีย์" in desc or "ไปรษณีย์ปลายทาง" in desc:
        return "พัสดุถึงสาขาปลายทาง"
    if code == "301" or "อยู่ระหว่างการนำจ่าย" in desc:
        return "กำลังนำส่ง"
    if code in ("102", "103", "201", "204", "205", "207"):
        return "ระหว่างขนส่ง"
    return (status_desc or "").strip()


def sync_active_parcels_from_thaipost(force: bool = False, max_barcodes: int = 150) -> Dict[str, Any]:
    """Poll Thailand Post Official API for active un-finalized WA/WB parcels (last 21 days). Self-throttled to 30 min."""
    global _LAST_POLL_TS
    api_key = get_thaipost_api_key()
    if not api_key:
        return {"ok": False, "skipped": "no_thaipost_token"}

    now_bkk = datetime.now(BKK)
    if not force:
        if now_bkk.hour < 7 or now_bkk.hour >= 23:
            return {"ok": True, "skipped": "night_window"}
        if time.time() - _LAST_POLL_TS < 1800:
            return {"ok": True, "skipped": "throttle_30m"}

    from myorder_audit import _get_fin_hub_path
    fin_path = _get_fin_hub_path()
    if not fin_path or not os.path.exists(fin_path):
        return {"ok": False, "error": "no_fin_hub_db"}

    sess_tok = _get_session_token(api_key)
    if not sess_tok:
        return {"ok": False, "error": "thaipost_auth_failed"}

    d_from = (now_bkk - timedelta(days=21)).strftime("%Y-%m-%d")
    con = sqlite3.connect(fin_path, timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT order_no, tracking_no, parcel_status, payment_status
            FROM myorder_sync
            WHERE order_date >= ?
              AND (tracking_no LIKE 'WA%TH' OR tracking_no LIKE 'WB%TH')
              AND parcel_status NOT LIKE '%จ่ายเงิน COD%'
              AND parcel_status NOT LIKE '%ตีกลับ%'
              AND parcel_status NOT LIKE '%ยกเลิก%'
              AND NOT (tracking_no LIKE 'WB%TH' AND parcel_status LIKE '%รับพัสดุ%')
            ORDER BY order_date DESC
            LIMIT ?
            """,
            (d_from, max_barcodes),
        ).fetchall()

        barcodes = []
        by_trk: Dict[str, sqlite3.Row] = {}
        for r in rows:
            trk = str(r["tracking_no"] or "").strip().upper()
            if len(trk) == 13 and trk.endswith("TH") and trk not in by_trk:
                by_trk[trk] = r
                barcodes.append(trk)

        if not barcodes:
            _LAST_POLL_TS = time.time()
            return {"ok": True, "checked": 0, "updated": 0}

        now_iso = datetime.now(BKK).isoformat()
        updated = 0
        checked = 0
        # Batch 50 barcodes per call (respects 15 req / 3s rate limit with zero risk!)
        for i in range(0, len(barcodes), 50):
            batch = barcodes[i : i + 50]
            try:
                resp = requests.post(
                    TRACK_URL,
                    headers={"Authorization": f"Token {sess_tok}", "Content-Type": "application/json"},
                    json={"status": "all", "language": "TH", "barcode": batch},
                    timeout=18,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json() or {}
                items_map = (payload.get("response") or {}).get("items") or {}
                for trk, events in items_map.items():
                    checked += 1
                    if not isinstance(events, list) or not events:
                        continue
                    latest = events[-1]
                    new_status = map_thaipost_status(
                        latest.get("status", ""),
                        latest.get("status_description", ""),
                        latest.get("delivery_description", ""),
                    )
                    if not new_status:
                        continue
                    old_row = by_trk.get(trk.upper())
                    old_status = str(old_row["parcel_status"] or "") if old_row else ""
                    # Never downgrade 'จ่ายเงิน COD'
                    if "จ่ายเงิน COD" in old_status:
                        continue
                    if new_status != old_status:
                        con.execute(
                            "UPDATE myorder_sync SET parcel_status = ?, synced_at = ? WHERE tracking_no = ?",
                            (new_status, now_iso, trk.upper()),
                        )
                        updated += 1
                    else:
                        con.execute(
                            "UPDATE myorder_sync SET synced_at = ? WHERE tracking_no = ?",
                            (now_iso, trk.upper()),
                        )
                con.commit()
            except Exception:
                continue
            if i + 50 < len(barcodes):
                time.sleep(0.4)

        _LAST_POLL_TS = time.time()
        update_setting("last_thaipost_cloud_sync", now_iso)
        return {"ok": True, "checked": checked, "updated": updated, "synced_at": now_iso}
    finally:
        con.close()
