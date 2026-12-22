import os
import sys
import re
import asyncio
import threading
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import Channel, Chat
from telethon.errors import SessionPasswordNeededError

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SESSION_PATH = os.path.join(BASE_DIR, "data", "telethon_user")

# Standard Telegram client credentials (can be overridden via settings)
DEFAULT_API_ID = 2040
DEFAULT_API_HASH = "b18441a1ff607e10a989891a5462e627"

from backend.database import get_settings, update_setting, get_sku_cost_map, get_db_connection
from backend.parser import parse_order_message, extract_business_date
from backend.order_importer import save_order_to_db


KNOWN_BOT_IDS = {8582637848}  # kkcaround_bot


def _is_bot_message(sender: Any, msg: Any = None) -> bool:
    """Ignore Telegram bot messages (e.g. kkcaround_bot) so only human admin orders count."""
    if msg is not None:
        if getattr(msg, "via_bot_id", None) is not None:
            return True
        if getattr(msg, "sender_id", None) in KNOWN_BOT_IDS:
            return True
    if sender is not None:
        if getattr(sender, "id", None) in KNOWN_BOT_IDS or getattr(sender, "bot", False):
            return True
        uname = (getattr(sender, "username", "") or "").lower()
        fname = (getattr(sender, "first_name", "") or "").lower()
        if uname.endswith("bot") or "kkcaround_bot" in uname or "kkcaround_bot" in fname:
            return True
    return False


class TelethonManager:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.client: Optional[TelegramClient] = None
        self.is_connected = False
        self.phone_code_hash = ""
        self.phone_number = ""
        self.worker_thread = threading.Thread(target=self._run_loop, daemon=True)
        self.worker_thread.start()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _get_credentials(self):
        settings = get_settings()
        api_id_val = settings.get("TELEGRAM_API_ID", "").strip()
        api_hash_val = settings.get("TELEGRAM_API_HASH", "").strip()

        api_id = int(api_id_val) if api_id_val and api_id_val.isdigit() else DEFAULT_API_ID
        api_hash = api_hash_val if api_hash_val else DEFAULT_API_HASH
        return api_id, api_hash

    async def _ensure_client(self, force_new=False):
        if self.client is None or force_new:
            api_id, api_hash = self._get_credentials()
            settings = get_settings()
            string_session = (os.environ.get("TELETHON_STRING_SESSION", "").strip() or settings.get("TELETHON_STRING_SESSION", "").strip()) if not force_new else ""
            if string_session and string_session != "None":
                self.client = TelegramClient(StringSession(string_session), api_id, api_hash, loop=self.loop)
            elif os.path.exists(SESSION_PATH + ".session") and not force_new:
                self.client = TelegramClient(SESSION_PATH, api_id, api_hash, loop=self.loop)
            else:
                self.client = TelegramClient(StringSession(""), api_id, api_hash, loop=self.loop)

        if not self.client.is_connected():
            try:
                await self.client.connect()
            except Exception as e:
                err_str = str(e)
                if "AuthKeyDuplicatedError" in type(e).__name__ or "used under two different IP" in err_str:
                    print("[Telethon] Warning: Session revoked (AuthKeyDuplicated). Resetting session...", flush=True)
                    update_setting("TELETHON_STRING_SESSION", "")
                    if os.path.exists(SESSION_PATH + ".session"):
                        try:
                            os.remove(SESSION_PATH + ".session")
                        except Exception:
                            pass
                    api_id, api_hash = self._get_credentials()
                    self.client = TelegramClient(StringSession(""), api_id, api_hash, loop=self.loop)
                    await self.client.connect()
                else:
                    raise e

    def get_status(self) -> Dict[str, Any]:
        """Check if client is currently logged in"""
        async def _check():
            try:
                await self._ensure_client()
                is_auth = await self.client.is_user_authorized()
                user_info = {}
                if is_auth:
                    me = await self.client.get_me()
                    user_info = {
                        "id": me.id,
                        "first_name": me.first_name,
                        "username": me.username or "",
                        "phone": me.phone or ""
                    }
                return {
                    "connected": True,
                    "authorized": is_auth,
                    "user": user_info,
                    "phone": self.phone_number,
                    "has_pending_otp": bool(self.phone_code_hash)
                }
            except Exception as e:
                return {"connected": False, "authorized": False, "error": str(e)}

        future = asyncio.run_coroutine_threadsafe(_check(), self.loop)
        return future.result(timeout=15)

    def request_login_code(self, phone: str) -> Dict[str, Any]:
        """Send OTP code to user's Telegram app/SMS with Thai number auto-formatting"""
        clean_phone = re.sub(r'[\s\-()]', '', phone.strip())
        if clean_phone.startswith("0"):
            clean_phone = "+66" + clean_phone[1:]
        elif not clean_phone.startswith("+"):
            clean_phone = "+" + clean_phone

        async def _req():
            try:
                await self._ensure_client()
                res = await self.client.send_code_request(clean_phone)
                self.phone_number = clean_phone
                self.phone_code_hash = res.phone_code_hash
                session_str = self.client.session.save()
                update_setting("TELETHON_STRING_SESSION", session_str)
                update_setting("PENDING_PHONE_NUMBER", clean_phone)
                update_setting("PENDING_PHONE_CODE_HASH", res.phone_code_hash)
                return {"success": True, "phone_code_hash": res.phone_code_hash, "phone": clean_phone}
            except Exception as e:
                return {"success": False, "error": str(e)}

        future = asyncio.run_coroutine_threadsafe(_req(), self.loop)
        return future.result(timeout=20)

    def verify_login_code(self, code: str, password: str = "") -> Dict[str, Any]:
        """Verify code and finish authorization"""
        clean_code = code.strip().replace(" ", "").replace("-", "")
        settings = get_settings()
        phone_num = self.phone_number or settings.get("PENDING_PHONE_NUMBER", "")
        code_hash = self.phone_code_hash or settings.get("PENDING_PHONE_CODE_HASH", "")

        async def _verify():
            try:
                await self._ensure_client()
                try:
                    await self.client.sign_in(phone=phone_num, code=clean_code, phone_code_hash=code_hash)
                except SessionPasswordNeededError:
                    if not password:
                        return {"success": False, "requires_password": True, "error": "บัญชีนี้เปิดใช้งาน 2FA กรุณากรอกรหัสผ่าน 2-Step Verification ในช่อง 2FA"}
                    await self.client.sign_in(password=password)

                me = await self.client.get_me()
                try:
                    self._register_listener()
                    if not getattr(self, "_sync_loop_started", False):
                        self._sync_loop_started = True
                        asyncio.create_task(self._auto_sync_loop())
                except Exception:
                    pass

                try:
                    session_str = StringSession.save(self.client.session)
                    if session_str:
                        update_setting("TELETHON_STRING_SESSION", session_str)
                        print(f"[Telethon] Permanent StringSession saved to database ({len(session_str)} chars)", flush=True)
                except Exception as ex:
                    print(f"[Telethon] Warning: Could not save session string: {ex}", flush=True)

                user_info = {
                    "id": me.id,
                    "first_name": me.first_name,
                    "username": me.username or "",
                    "phone": me.phone or ""
                }
                return {"success": True, "user": user_info}
            except Exception as e:
                return {"success": False, "error": str(e)}

        future = asyncio.run_coroutine_threadsafe(_verify(), self.loop)
        return future.result(timeout=25)

    def list_dialogs(self) -> List[Dict[str, Any]]:
        """List groups that user belongs to"""
        async def _dialogs():
            try:
                await self._ensure_client()
                if not await self.client.is_user_authorized():
                    return []
                dialogs = await self.client.get_dialogs(limit=50)
                results = []
                for d in dialogs:
                    if d.is_group or d.is_channel:
                        results.append({
                            "id": d.id,
                            "title": d.title,
                            "is_online_group": "ออนไลน์" in d.title or "office" in d.title.lower(),
                            "is_kkc_group": "ขอนแก่น" in d.title or "kkc" in d.title.lower(),
                            "is_korat_group": "โคราช" in d.title or "korat" in d.title.lower(),
                            "is_udn_group": "อุดร" in d.title or "udn" in d.title.lower(),
                            "is_live_group": "ไลฟ" in d.title or "live" in d.title.lower() or getattr(d, "id", 0) in (-4576838432, 4576838432)
                        })
                return results
            except Exception as e:
                print("Error listing dialogs:", e)
                return []

        future = asyncio.run_coroutine_threadsafe(_dialogs(), self.loop)
        return future.result(timeout=20)

    def get_recent_messages(self, chat_id: Any, limit: int = 40) -> List[Dict[str, Any]]:
        async def _fetch():
            try:
                await self._ensure_client()
                tz_th = timezone(timedelta(hours=7))
                entity = await self.client.get_entity(chat_id)
                msgs = await self.client.get_messages(entity, limit=limit)
                out = []
                for m in msgs:
                    dt_th = m.date.astimezone(tz_th)
                    s = await m.get_sender()
                    sname = getattr(s, "first_name", "") or getattr(s, "title", "")
                    out.append({
                        "id": m.id,
                        "date": dt_th.strftime("%Y-%m-%d %H:%M:%S"),
                        "sender": sname,
                        "text": m.text or m.message or ""
                    })
                return out
            except Exception as e:
                print(f"Error fetching messages from {chat_id}: {e}")
                return []

        future = asyncio.run_coroutine_threadsafe(_fetch(), self.loop)
        return future.result(timeout=25)

    def download_media_msg(self, chat_id: Any, msg_id: int, out_path: str) -> Optional[str]:
        async def _download():
            try:
                await self._ensure_client()
                entity = await self.client.get_entity(chat_id)
                msg = await self.client.get_messages(entity, ids=msg_id)
                if msg and msg.media:
                    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
                    p = await msg.download_media(out_path)
                    return p
                return None
            except Exception as e:
                print(f"Error downloading media {msg_id}: {e}")
                return None
        future = asyncio.run_coroutine_threadsafe(_download(), self.loop)
        return future.result(timeout=30)

    def sync_group_history(self, chat_id: Any, channel: str, since_date: str = "2026-08-01") -> Dict[str, Any]:
        """
        Pull all past chat messages from chat_id since since_date,
        parse every order, and save to SQLite DB.
        """
        async def _sync():
            try:
                await self._ensure_client()
                if not await self.client.is_user_authorized():
                    return {"success": False, "error": "Not authorized"}

                since_dt = datetime.strptime(since_date, "%Y-%m-%d")
                sku_cost_map = get_sku_cost_map()

                scanned_count = 0
                imported_orders = 0
                live_msg_ids = set()
                scan_limit = 400
                reached_since_dt = False
                oldest_scanned_date = None

                async for msg in self.client.iter_messages(chat_id, limit=scan_limit):
                    tz_th = timezone(timedelta(hours=7))
                    dt_th = msg.date.astimezone(tz_th)
                    if dt_th.replace(tzinfo=None) < since_dt:
                        reached_since_dt = True
                        break

                    scanned_count += 1
                    oldest_scanned_date = dt_th.strftime("%Y-%m-%d")
                    text = msg.text or msg.message or ""
                    if not text.strip():
                        continue

                    # Extract sender name and skip bot messages
                    sender_name = ""
                    sender = None
                    try:
                        sender = await msg.get_sender()
                        if sender:
                            sender_name = getattr(sender, "first_name", "") or getattr(sender, "title", "")
                    except Exception:
                        pass
                    if _is_bot_message(sender, msg):
                        continue

                    date_str = dt_th.strftime("%Y-%m-%d")
                    time_str = dt_th.strftime("%Y-%m-%d %H:%M:%S")
                    msg_id = str(msg.id)

                    raw_numbered = re.split(r"(?:^|\n)\s*\d+\.\s*\n", text)
                    blocks = [b.strip() for b in raw_numbered if b.strip()]
                    if len(blocks) > 1 and sum(1 for b in blocks if ("ลูกค้า" in b or "รหัส" in b or "สรุปออเดอร์" in b)) > 1:
                        for b_idx, block_text in enumerate(blocks):
                            sub_msg_id = f"{msg_id}_{b_idx+1}"
                            live_msg_ids.add(sub_msg_id)
                            parsed = parse_order_message(
                                text=block_text,
                                source_channel=channel,
                                sku_cost_map=sku_cost_map,
                                sender_name=sender_name,
                                order_date=date_str,
                                order_time=time_str,
                                message_id=sub_msg_id
                            )
                            if parsed:
                                oid = save_order_to_db(parsed)
                                if oid:
                                    imported_orders += 1
                    else:
                        live_msg_ids.add(msg_id)
                        parsed = parse_order_message(
                            text=text,
                            source_channel=channel,
                            sku_cost_map=sku_cost_map,
                            sender_name=sender_name,
                            order_date=date_str,
                            order_time=time_str,
                            message_id=msg_id
                        )
                        if parsed:
                            oid = save_order_to_db(parsed)
                            if oid:
                                imported_orders += 1

                # Clean up deleted messages ONLY inside the date window we completely scanned
                # (Never delete historical orders older than the scan_limit cutoff!)
                deleted_orders = 0
                if live_msg_ids and (reached_since_dt or scanned_count < scan_limit):
                    conn = get_db_connection()
                    cur = conn.cursor()
                    since_date_str = since_dt.strftime("%Y-%m-%d")
                    cur.execute(
                        "SELECT id, message_id FROM orders WHERE source_channel = ? AND order_date >= ?",
                        (channel, since_date_str)
                    )
                    db_rows = cur.fetchall()
                    for r in db_rows:
                        m_id = str(r["message_id"]) if r["message_id"] else ""
                        if m_id and m_id not in live_msg_ids:
                            cur.execute("DELETE FROM order_items WHERE order_id = ?", (r["id"],))
                            cur.execute("DELETE FROM orders WHERE id = ?", (r["id"],))
                            deleted_orders += 1
                    conn.commit()
                    conn.close()
                elif live_msg_ids and oldest_scanned_date:
                    # Partial scan (hit scan_limit): only clean up orders strictly AFTER oldest_scanned_date
                    conn = get_db_connection()
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT id, message_id FROM orders WHERE source_channel = ? AND order_date > ?",
                        (channel, oldest_scanned_date)
                    )
                    db_rows = cur.fetchall()
                    for r in db_rows:
                        m_id = str(r["message_id"]) if r["message_id"] else ""
                        if m_id and m_id not in live_msg_ids:
                            cur.execute("DELETE FROM order_items WHERE order_id = ?", (r["id"],))
                            cur.execute("DELETE FROM orders WHERE id = ?", (r["id"],))
                            deleted_orders += 1
                    conn.commit()
                    conn.close()

                return {
                    "success": True,
                    "scanned_messages": scanned_count,
                    "imported_orders": imported_orders,
                    "deleted_orders": deleted_orders,
                    "channel": channel
                }

            except Exception as e:
                return {"success": False, "error": str(e)}

        future = asyncio.run_coroutine_threadsafe(_sync(), self.loop)
        return future.result(timeout=600)

    def _register_listener(self):
        """Register live event listener for forward streaming (new, edit, and delete)"""
        if self.client is None:
            return

        @self.client.on(events.NewMessage())
        @self.client.on(events.MessageEdited())
        async def _message_handler(event):
            try:
                chat = await event.get_chat()
                chat_title = getattr(chat, "title", "")
                text = event.message.message or ""
                if not text.strip():
                    return

                # Detect channel
                channel = "online"
                if "อุดร" in chat_title or "udn" in chat_title.lower() or getattr(chat, "id", 0) in (-5325611582, 5325611582):
                    channel = "udn"
                elif "โคราช" in chat_title or "korat" in chat_title.lower() or getattr(chat, "id", 0) in (-5260539289, 5260539289):
                    channel = "korat"
                elif "ขอนแก่น" in chat_title or "kkc" in chat_title.lower() or getattr(chat, "id", 0) in (-5366638194, 5366638194):
                    channel = "kkc"
                elif "ไลฟ" in chat_title or "live" in chat_title.lower() or getattr(chat, "id", 0) in (-4576838432, 4576838432):
                    channel = "live"

                sender = await event.get_sender()
                if _is_bot_message(sender, event.message):
                    return
                sender_name = getattr(sender, "first_name", "") or ""

                tz_th = timezone(timedelta(hours=7))
                dt = event.message.date.astimezone(tz_th)
                sku_cost_map = get_sku_cost_map()

                parsed = parse_order_message(
                    text=text,
                    source_channel=channel,
                    sku_cost_map=sku_cost_map,
                    sender_name=sender_name,
                    order_date=extract_business_date(dt, text),
                    order_time=dt.strftime("%Y-%m-%d %H:%M:%S"),
                    message_id=str(event.message.id)
                )

                if parsed:
                    save_order_to_db(parsed)
            except Exception as ex:
                print("Live message/edit error:", ex)

        @self.client.on(events.MessageDeleted())
        async def _delete_handler(event):
            try:
                del_ids = [str(mid) for mid in event.deleted_ids]
                if del_ids:
                    conn = get_db_connection()
                    cur = conn.cursor()
                    placeholders = ",".join(["?"] * len(del_ids))
                    cur.execute(f"SELECT id FROM orders WHERE message_id IN ({placeholders})", del_ids)
                    to_delete = cur.fetchall()
                    for r in to_delete:
                        cur.execute("DELETE FROM order_items WHERE order_id = ?", (r["id"],))
                        cur.execute("DELETE FROM orders WHERE id = ?", (r["id"],))
                    conn.commit()
                    conn.close()
                    print(f"Live delete: removed {len(to_delete)} orders from DB")
            except Exception as ex:
                print("Live delete error:", ex)

    def start(self):
        """Start Telethon daemon on application boot with live listeners and auto-audit loop"""
        async def _init_and_start():
            try:
                await self._ensure_client()
                if await self.client.is_user_authorized():
                    self.is_connected = True
                    self._register_listener()
                    print("[Telethon] ✅ Live listener registered (NewMessage, Edit, and Delete)", flush=True)
                    # Run immediate initial audit on boot
                    await self._run_daily_audit()
                    # Start continuous 30-second audit loop
                    asyncio.create_task(self._auto_sync_loop())
                else:
                    self.is_connected = False
                    print("[Telethon] ⚠ Client connected but not authorized. Pending login.", flush=True)
            except Exception as e:
                self.is_connected = False
                print(f"[Telethon] ⚠ Error during daemon start: {e}", flush=True)

        asyncio.run_coroutine_threadsafe(_init_and_start(), self.loop)

    async def _run_daily_audit(self):
        """Audit and reconcile today's messages for both Online and KKC"""
        try:
            tz_th = timezone(timedelta(hours=7))
            start_utc = datetime.now(tz_th).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            sku_cost_map = get_sku_cost_map()
            
            for ch_id, ch_name in [(-4242902075, "online"), (-4576838432, "live"), (-5366638194, "kkc"), (-5260539289, "korat"), (-5325611582, "udn")]:
                try:
                    entity = await self.client.get_entity(ch_id)
                    live_msg_ids = set()
                    async for msg in self.client.iter_messages(entity, offset_date=datetime.now(timezone.utc)):
                        if msg.date < start_utc:
                            break
                        sender = None
                        try:
                            sender = await msg.get_sender()
                        except Exception:
                            pass
                        if _is_bot_message(sender, msg):
                            continue
                        if msg.text and any(k in msg.text for k in ["สรุปออเดอร์", "ปลายทาง", "โอน", "รหัสสินค้า", "เงินสด"]):
                            th_dt = msg.date.astimezone(tz_th)
                            d_str = extract_business_date(th_dt, msg.text or "")
                            time_str = th_dt.strftime("%Y-%m-%d %H:%M:%S")
                            sender_name = (getattr(sender, "first_name", "") or getattr(sender, "title", "")) if sender else ""
                            p = parse_order_message(
                                text=msg.text,
                                source_channel=ch_name,
                                sku_cost_map=sku_cost_map,
                                sender_name=sender_name,
                                order_date=d_str,
                                order_time=time_str,
                                message_id=str(msg.id)
                            )
                            if p:
                                p["order_time"] = time_str
                                live_msg_ids.add(str(msg.id))
                                save_order_to_db(p)
                                
                    # Clean up deleted messages for today (and stray Bot API group-local IDs < 50000 for online)
                    if live_msg_ids:
                        conn = get_db_connection()
                        cur = conn.cursor()
                        now_th = datetime.now(tz_th)
                        today_str = now_th.strftime("%Y-%m-%d")
                        yesterday_str = (now_th - timedelta(days=1)).strftime("%Y-%m-%d")
                        cur.execute(
                            "SELECT id, message_id FROM orders WHERE source_channel = ? AND order_date = ?",
                            (ch_name, today_str)
                        )
                        for r in cur.fetchall():
                            m_id = str(r["message_id"]) if r["message_id"] else ""
                            if m_id and m_id not in live_msg_ids:
                                cur.execute("DELETE FROM order_items WHERE order_id = ?", (r["id"],))
                                cur.execute("DELETE FROM orders WHERE id = ?", (r["id"],))
                        if ch_name == "online":
                            cur.execute(
                                "SELECT id, message_id FROM orders WHERE source_channel = 'online' AND order_date IN (?, ?)",
                                (yesterday_str, today_str)
                            )
                            for r in cur.fetchall():
                                m_id = str(r["message_id"]) if r["message_id"] else ""
                                head = m_id.split("_")[0]
                                if head.isdigit() and int(head) < 50000:
                                    cur.execute("DELETE FROM order_items WHERE order_id = ?", (r["id"],))
                                    cur.execute("DELETE FROM orders WHERE id = ?", (r["id"],))
                        conn.commit()
                        conn.close()
                except Exception as ex_ch:
                    pass
        except Exception as ex:
            print(f"[Telethon Audit] Global error: {ex}", flush=True)

    async def _startup_backfill(self, days_back: int = 10):
        """Non-destructive backfill of recent days on startup so container restarts NEVER lose recent orders."""
        try:
            tz_th = timezone(timedelta(hours=7))
            since_dt = (datetime.now(tz_th) - timedelta(days=days_back)).replace(tzinfo=None)
            sku_cost_map = get_sku_cost_map()
            settings = get_settings()
            targets = [
                ("online", int(settings.get("TELEGRAM_ONLINE_CHAT_ID") or -4242902075)),
                ("kkc", int(settings.get("TELEGRAM_KKC_CHAT_ID") or -5366638194)),
                ("udn", int(settings.get("TELEGRAM_UDN_CHAT_ID") or -5325611582)),
                ("korat", int(settings.get("TELEGRAM_KORAT_CHAT_ID") or -5260539289)),
            ]
            # Warm dialog cache
            try:
                async for _ in self.client.iter_dialogs(limit=60):
                    pass
            except Exception:
                pass
            total_imp = 0
            for ch_name, cid in targets:
                try:
                    async for msg in self.client.iter_messages(cid, limit=400):
                        th_dt = msg.date.astimezone(tz_th)
                        if th_dt.replace(tzinfo=None) < since_dt:
                            break
                        text = msg.text or msg.message or ""
                        if not text.strip():
                            continue
                        sender = None
                        try:
                            sender = await msg.get_sender()
                        except Exception:
                            pass
                        if _is_bot_message(sender, msg):
                            continue
                        if any(k in text for k in ["สรุปออเดอร์", "ปลายทาง", "โอน", "รหัสสินค้า", "เงินสด"]):
                            d_str = extract_business_date(th_dt, text)
                            time_str = th_dt.strftime("%Y-%m-%d %H:%M:%S")
                            sender_name = (getattr(sender, "first_name", "") or getattr(sender, "title", "")) if sender else ""
                            p = parse_order_message(
                                text=text,
                                source_channel=ch_name,
                                sku_cost_map=sku_cost_map,
                                sender_name=sender_name,
                                order_date=d_str,
                                order_time=time_str,
                                message_id=str(msg.id),
                            )
                            if p and save_order_to_db(p):
                                total_imp += 1
                except Exception as ex_ch:
                    print(f"[Telethon Backfill] {ch_name} warn: {ex_ch}", flush=True)
            print(f"[Telethon Backfill] ✅ Restored/verified {total_imp} orders across last {days_back} days", flush=True)
        except Exception as ex:
            print(f"[Telethon Backfill] Global error: {ex}", flush=True)

    async def _archive_online_2024_2025_once(self):
        """One-shot safe archive of 2024-10-01..2025-12-31 Telegram Online orders into isolated tg_archive_2024_2025 table (never touches orders table)."""
        try:
            conn = get_db_connection()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tg_archive_2024_2025 (
                    msg_id INTEGER PRIMARY KEY,
                    order_date TEXT,
                    phone TEXT,
                    cname TEXT,
                    pay TEXT,
                    amt INTEGER DEFAULT 0,
                    cod INTEGER DEFAULT 0,
                    trf INTEGER DEFAULT 0,
                    raw TEXT
                )
                """
            )
            existing_cnt = conn.execute("SELECT COUNT(*) FROM tg_archive_2024_2025").fetchone()[0]
            conn.close()
            if existing_cnt >= 100:
                return

            from backend.parser import extract_payment_and_amount
            from backend.telegram_cloud_backup import backup_db_to_telegram

            settings = get_settings()
            chat_id_raw = str(settings.get("TELEGRAM_ONLINE_CHAT_ID") or "-4242902075").strip()
            chat_id = int(chat_id_raw) if chat_id_raw.lstrip("-").isdigit() else -4242902075
            bkk = timezone(timedelta(hours=7))
            cutoff_start = datetime(2024, 10, 1, 0, 0, 0, tzinfo=bkk)
            cutoff_end = datetime(2026, 1, 1, 0, 0, 0, tzinfo=bkk)

            print(f"[TG Archive 2024-2025] Starting one-shot archive for {chat_id} ({cutoff_start.date()}..{cutoff_end.date()})...", flush=True)
            batch = []
            saved = 0
            scanned = 0
            async for msg in self.client.iter_messages(chat_id, offset_date=cutoff_end):
                if not msg.date:
                    continue
                dt_bkk = msg.date.astimezone(bkk)
                if dt_bkk < cutoff_start:
                    break
                scanned += 1
                txt = (msg.text or "").strip()
                if not txt or len(txt) < 15:
                    continue
                if any(sk in txt for sk in ("ยอดรวมทั้งวัน", "สรุปยอดวัน", "รายงานยอด", "สต็อกคงเหลือ")):
                    continue
                phone = ""
                for c in re.findall(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}|0[689]\d{8}", txt):
                    dig = re.sub(r"\D", "", c)
                    if len(dig) == 10:
                        phone = dig
                        break
                if not phone and not re.search(r"(สรุปออเดอร์|ที่อยู่|ผู้รับ|ปลายทาง|โอน\s*[:：]?\s*\d)", txt):
                    continue
                p = extract_payment_and_amount(txt)
                cod = int(round(float(p.get("cod_amount") or 0)))
                trf = int(round(float(p.get("transfer_amount") or 0)))
                tot = int(round(float(p.get("total_sales") or (cod + trf) or 0)))
                if tot <= 0:
                    continue
                pay = "ปลายทาง" if (cod > 0 and trf == 0) else ("โอน" if (trf > 0 and cod == 0) else (p.get("payment_method") or ""))
                m_nm = re.search(r"(?:ชื่อ|ผู้รับ)\s*[:：]?\s*([^\n]+)", txt)
                cname = re.split(r"(?:ที่อยู่|โทร|เบอร์|0[689]\d)", m_nm.group(1).strip())[0].strip()[:60] if m_nm else ""
                batch.append((msg.id, dt_bkk.strftime("%Y-%m-%d"), phone, cname, pay, tot, cod, trf, txt.replace("\n", " ")[:180]))
                if len(batch) >= 500:
                    c2 = get_db_connection()
                    c2.executemany(
                        "INSERT OR IGNORE INTO tg_archive_2024_2025 (msg_id, order_date, phone, cname, pay, amt, cod, trf, raw) VALUES (?,?,?,?,?,?,?,?,?)",
                        batch,
                    )
                    c2.commit()
                    c2.close()
                    saved += len(batch)
                    batch.clear()
                    print(f"[TG Archive 2024-2025] scanned={scanned} saved={saved} at={dt_bkk.date()}", flush=True)
            if batch:
                c2 = get_db_connection()
                c2.executemany(
                    "INSERT OR IGNORE INTO tg_archive_2024_2025 (msg_id, order_date, phone, cname, pay, amt, cod, trf, raw) VALUES (?,?,?,?,?,?,?,?,?)",
                    batch,
                )
                c2.commit()
                c2.close()
                saved += len(batch)
            print(f"[TG Archive 2024-2025] ✅ DONE! scanned={scanned} saved={saved} orders. Uploading DB backup...", flush=True)
            await asyncio.to_thread(backup_db_to_telegram, True)
        except Exception as ex:
            print(f"[TG Archive 2024-2025] Error: {ex}", flush=True)

    async def _auto_sync_loop(self):
        """Periodic auto-audit reconciliation (5m daytime / 15m after 20:00; live orders still arrive in 0.1s via event listener)."""
        print("[Telethon] 🔄 Auto-Audit Heartbeat active (5m peak / 15m quiet)", flush=True)
        did_startup_backfill = False
        while True:
            _bkk_hr = (datetime.utcnow() + timedelta(hours=7)).hour
            _interval = 300 if 7 <= _bkk_hr < 20 else 900
            await asyncio.sleep(15 if not did_startup_backfill else _interval)
            try:
                if self.client and await self.client.is_user_authorized():
                    if not did_startup_backfill:
                        did_startup_backfill = True
                        await self._startup_backfill(days_back=10)
                        await self._archive_online_2024_2025_once()
                    await self._run_daily_audit()
            except Exception as ex:
                pass


telethon_manager = TelethonManager()
