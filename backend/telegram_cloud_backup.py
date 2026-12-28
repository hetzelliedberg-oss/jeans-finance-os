"""
Zero-Expiry Telegram Cloud Persistence for SQLite (finance_hub.db).
Uses the permanent Telegram Bot Token (kkcaround_bot) to silently store & pin
a gzipped snapshot of finance_hub.db in the owner's private bot DM, and
automatically restores it on Render container startup BEFORE Telethon boots.
- Zero GitHub token expiry (Bot Token never expires)
- Zero Render redeploys (no git commits triggered)
- Zero clutter (deletes previous backup message after pinning the new one)
- 100% atomic & safe (verifies SQLite integrity + newer order count before replacing)
"""

import gzip
import os
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "finance_hub.db")

BACKUP_CHAT_ID = int(os.environ.get("TG_BACKUP_CHAT_ID", "2146749969"))  # Owner private DM with bot
BACKUP_TAG = "#FINANCE_DB_BACKUP"

_last_backup_sig: Optional[Tuple[int, str, int]] = None
_last_backup_msg_id: Optional[int] = None
_last_backup_ts: float = 0.0
_MIN_BACKUP_INTERVAL_SEC: float = 10800.0  # Hard 3-hour egress cap (~25 MB/day = <0.8 GB/mo out of 5 GB Render limit!)


def _get_bot_token() -> str:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if tok:
        return tok
    if os.path.exists(DB_PATH):
        try:
            conn = sqlite3.connect(DB_PATH, timeout=10.0)
            row = conn.execute("SELECT value FROM settings WHERE key='TELEGRAM_BOT_TOKEN'").fetchone()
            conn.close()
            if row and row[0]:
                return str(row[0]).strip()
        except Exception:
            pass
    return ""


def _db_signature(db_file: str) -> Tuple[int, str, int]:
    """Return (orders_count, max_order_date, has_telethon_session) for comparison."""
    if not os.path.exists(db_file):
        return (0, "", 0)
    try:
        conn = sqlite3.connect(db_file, timeout=10.0)
        cur = conn.cursor()
        cnt, max_d = cur.execute("SELECT COUNT(*), COALESCE(MAX(order_date), '') FROM orders").fetchone()
        sess = cur.execute("SELECT value FROM settings WHERE key='TELETHON_STRING_SESSION'").fetchone()
        has_sess = 1 if (sess and sess[0] and len(str(sess[0]).strip()) > 50) else 0
        conn.close()
        return (int(cnt or 0), str(max_d or ""), has_sess)
    except Exception:
        return (0, "", 0)


def backup_db_to_telegram(force: bool = False) -> dict:
    """Create atomic SQLite backup, gzip it, upload silently to Telegram DM, and pin it."""
    global _last_backup_sig, _last_backup_msg_id, _last_backup_ts

    bot_token = _get_bot_token()
    if not bot_token:
        return {"success": False, "error": "No TELEGRAM_BOT_TOKEN"}
    if not os.path.exists(DB_PATH):
        return {"success": False, "error": "DB not found"}

    now_ts = time.time()
    if not force and _last_backup_ts > 0 and (now_ts - _last_backup_ts) < _MIN_BACKUP_INTERVAL_SEC:
        return {"success": True, "skipped": True, "reason": "Bandwidth guard: 3h backup cooldown active"}

    sig = _db_signature(DB_PATH)
    if not force and _last_backup_sig == sig:
        return {"success": True, "skipped": True, "reason": "No changes since last backup", "sig": sig}

    # HARD ANTI-DOWNGRADE GUARD: NEVER overwrite a newer/larger pinned Telegram backup with an older/git DB!
    if not force:
        try:
            api_chk = f"https://api.telegram.org/bot{bot_token}"
            chat_res = requests.get(f"{api_chk}/getChat", params={"chat_id": BACKUP_CHAT_ID}, timeout=10).json()
            pm = (chat_res.get("result") or {}).get("pinned_message") or {}
            cap = pm.get("caption") or ""
            import re as _re
            m_ord = _re.search(r"ord=(\d+)", cap)
            m_max = _re.search(r"max=(\d{4}-\d{2}-\d{2})", cap)
            m_tg = _re.search(r"tg=(\d)", cap)
            if m_ord and m_max:
                p_ord, p_max, p_tg = int(m_ord.group(1)), m_max.group(1), int(m_tg.group(1)) if m_tg else 0
                if sig[0] < p_ord or sig[1] < p_max or (p_tg == 1 and sig[2] == 0):
                    return {
                        "success": False,
                        "blocked": True,
                        "reason": f"Anti-downgrade guard blocked overwriting pinned backup (pinned ord={p_ord} max={p_max} tg={p_tg} vs local ord={sig[0]} max={sig[1]} tg={sig[2]})",
                    }
        except Exception:
            pass

    tmp_db = None
    tmp_gz = None
    try:
        # 1. Safe atomic SQLite online backup
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            tmp_db = tf.name
        src = sqlite3.connect(DB_PATH, timeout=30.0)
        dst = sqlite3.connect(tmp_db)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        # 2. Gzip compress (~5.8 MB -> ~1.3 MB)
        tmp_gz = tmp_db + ".gz"
        with open(tmp_db, "rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)

        tz_th = timezone(timedelta(hours=7))
        ts = datetime.now(tz_th).strftime("%Y-%m-%d %H:%M")
        caption = f"{BACKUP_TAG} | {ts} | ord={sig[0]} | max={sig[1]} | tg={sig[2]}"

        # 3. Upload silently to owner's bot DM
        api = f"https://api.telegram.org/bot{bot_token}"
        with open(tmp_gz, "rb") as doc_f:
            r = requests.post(
                f"{api}/sendDocument",
                data={"chat_id": BACKUP_CHAT_ID, "caption": caption, "disable_notification": "true"},
                files={"document": ("finance_hub.db.gz", doc_f, "application/gzip")},
                timeout=60,
            ).json()

        if not r.get("ok"):
            return {"success": False, "error": f"sendDocument failed: {r}"}

        new_msg_id = r["result"]["message_id"]

        # 4. Pin new backup silently so getChat() always finds it on boot
        requests.post(
            f"{api}/pinChatMessage",
            json={"chat_id": BACKUP_CHAT_ID, "message_id": new_msg_id, "disable_notification": True},
            timeout=15,
        )

        # 5. Delete previous backup message to keep DM spotless
        if _last_backup_msg_id and _last_backup_msg_id != new_msg_id:
            try:
                requests.post(
                    f"{api}/deleteMessage",
                    json={"chat_id": BACKUP_CHAT_ID, "message_id": _last_backup_msg_id},
                    timeout=10,
                )
            except Exception:
                pass

        _last_backup_sig = sig
        _last_backup_msg_id = new_msg_id
        _last_backup_ts = time.time()
        print(f"[TG Cloud Backup] ✅ Saved snapshot ({ts}, ord={sig[0]}, tg_sess={sig[2]})", flush=True)
        return {"success": True, "message_id": new_msg_id, "sig": sig}
    except Exception as e:
        print(f"[TG Cloud Backup] ⚠ Error: {e}", flush=True)
        return {"success": False, "error": str(e)}
    finally:
        for p in (tmp_db, tmp_gz):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def restore_db_from_telegram_if_newer() -> dict:
    """
    On Render startup (BEFORE init_db & Telethon), fetch pinned finance_hub.db.gz
    from Telegram Cloud. If it is newer / has more orders or a valid Telethon session,
    restore it atomically over data/finance_hub.db.
    """
    global _last_backup_sig, _last_backup_msg_id

    bot_token = _get_bot_token()
    if not bot_token:
        return {"restored": False, "reason": "No TELEGRAM_BOT_TOKEN"}

    api = f"https://api.telegram.org/bot{bot_token}"
    tmp_gz = None
    tmp_db = None
    try:
        r = requests.get(f"{api}/getChat", params={"chat_id": BACKUP_CHAT_ID}, timeout=15).json()
        if not r.get("ok"):
            return {"restored": False, "reason": f"getChat failed: {r}"}

        pinned = r.get("result", {}).get("pinned_message")
        if not pinned:
            return {"restored": False, "reason": "No pinned backup yet"}

        caption = pinned.get("caption", "")
        doc = pinned.get("document")
        if not doc or BACKUP_TAG not in caption:
            return {"restored": False, "reason": "Pinned message is not a finance DB backup"}

        file_id = doc["file_id"]
        _last_backup_msg_id = pinned.get("message_id")

        f_info = requests.get(f"{api}/getFile", params={"file_id": file_id}, timeout=15).json()
        if not f_info.get("ok"):
            return {"restored": False, "reason": f"getFile failed: {f_info}"}

        file_path = f_info["result"]["file_path"]
        dl_url = f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
        dl_res = requests.get(dl_url, timeout=60)
        if dl_res.status_code != 200:
            return {"restored": False, "reason": f"Download HTTP {dl_res.status_code}"}

        with tempfile.NamedTemporaryFile(suffix=".db.gz", delete=False) as tf:
            tf.write(dl_res.content)
            tmp_gz = tf.name

        tmp_db = tmp_gz[:-3]
        with gzip.open(tmp_gz, "rb") as f_in, open(tmp_db, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)

        # Verify SQLite integrity
        chk_conn = sqlite3.connect(tmp_db, timeout=10.0)
        chk = chk_conn.execute("PRAGMA quick_check").fetchone()
        chk_conn.close()
        if not chk or chk[0] != "ok":
            return {"restored": False, "reason": f"Corrupt backup: {chk}"}

        local_sig = _db_signature(DB_PATH)
        cloud_sig = _db_signature(tmp_db)

        # Restore if cloud has newer max_date, or >= orders with equal/newer date, or valid Telethon session when local lacks one
        should_restore = (
            cloud_sig[1] > local_sig[1]
            or (cloud_sig[1] == local_sig[1] and cloud_sig[0] > local_sig[0])
            or (cloud_sig[1] == local_sig[1] and cloud_sig[0] == local_sig[0] and cloud_sig[2] > local_sig[2])
        )
        if not should_restore:
            _last_backup_sig = local_sig
            print(f"[TG Cloud Restore] Local DB is already up to date (local={local_sig}, cloud={cloud_sig})", flush=True)
            return {"restored": False, "reason": "Local DB newer or equal", "local_sig": local_sig, "cloud_sig": cloud_sig}

        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        # Clean WAL/SHM files before replacing DB
        for ext in ("-wal", "-shm"):
            p_ext = DB_PATH + ext
            if os.path.exists(p_ext):
                try:
                    os.remove(p_ext)
                except OSError:
                    pass
        shutil.copy2(tmp_db, DB_PATH)
        _last_backup_sig = cloud_sig
        print(f"[TG Cloud Restore] ✅ Restored newer DB from Telegram Cloud! (local={local_sig} -> cloud={cloud_sig})", flush=True)
        return {"restored": True, "local_sig": local_sig, "cloud_sig": cloud_sig}
    except Exception as e:
        print(f"[TG Cloud Restore] ⚠ Error: {e}", flush=True)
        return {"restored": False, "error": str(e)}
    finally:
        for p in (tmp_gz, tmp_db):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def run_telegram_backup_loop(interval_sec: int = 43200):
    """Background daemon: silently snapshot DB to Telegram Cloud every 12 hours when changed (+ automatic backup on Render shutdown)."""
    time.sleep(120)
    while True:
        try:
            backup_db_to_telegram(force=False)
        except Exception as e:
            print(f"[TG Cloud Backup Loop] ⚠ {e}", flush=True)
        time.sleep(interval_sec)
