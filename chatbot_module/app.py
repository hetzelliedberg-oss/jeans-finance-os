"""Jeans Around 24/7 Cloud AI Sales Chatbot (3-Enter + Grill Guard + Ad/Chat Learning)."""

import asyncio
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("jeans_chatbot")

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from brain_3enter import _is_bot_style_msg, analyze_customer_image_with_gemini, generate_3enter_reply, pick_image_for_reply, pick_images_for_reply
from db import (
    get_bool_setting,
    get_conn,
    get_conversation,
    get_messages,
    get_settings,
    init_db,
    list_ad_knowledge,
    list_conversations,
    list_customers_crm,
    list_grill_logs,
    list_learned_patterns,
    list_media_assets,
    list_orders,
    list_self_audits,
    log_grill,
    record_self_audit,
    save_message,
    update_setting,
    upsert_conversation,
    utc_now_iso,
)
from ads_monitor import check_and_reset_spend_cap_0800, run_ads_monitor_cycle
from reply_guard import ADMIN_YIELD_SEC, ai_critic_check_and_rewrite, guard_bubbles, seconds_since_human_admin
from grill_engine import ADMIN_BILL_MARKERS, SYSTEM_ORDER_MARKERS, _dominant_ad_branch, detect_branch, grill_conversation, is_auto_ad_greeting_text, parse_iso_dt
from learner import learn_from_page_chats
from meta_client import meta_client
from db import (
    get_latest_order_by_psid,
    get_order_by_id,
    list_order_drafts,
    save_order,
)
from order_closer import (
    approve_order_draft,
    cancel_order_draft,
    close_and_record_order,
    extract_order_from_chat,
    extract_order_from_image_or_text,
    format_customer_chat_summary,
    send_order_draft_to_office,
    send_order_summary_to_customer_chat,
    update_order_and_reconfirm,
)
from telegram_notifier import notify_admins_boss_mode, send_telegram_handoff

_psid_locks: Dict[str, asyncio.Lock] = {}
_AD_POST_CACHE: Dict[str, str] = {}


def _get_followup_delays() -> List[int]:
    raw = get_settings().get("followup_delays_min", "5,10,20,30,60,120,180,240")
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out or [5, 10, 20, 30, 60, 120, 180, 240]


def _compute_next_followup_iso(stage: int) -> Optional[str]:
    delays = _get_followup_delays()
    if stage >= len(delays):
        return None
    mins = delays[stage]
    return (datetime.now(timezone.utc) + timedelta(minutes=mins)).isoformat()


async def _retry_after_yield(psid: str, delay: int) -> None:
    await asyncio.sleep(max(5, delay))
    msgs = get_messages(psid, limit=10)
    if msgs and msgs[-1].get("sender_role") == "customer":
        await process_customer_turn(psid, trigger_type="INSTANT_REPLY")


async def process_customer_turn(psid: str, trigger_type: str = "INSTANT_REPLY") -> Dict[str, Any]:
    """Run Grill Engine + 3-Enter AI Generator + Send (or Dry-Run / Handoff / Block)."""
    lock = _psid_locks.setdefault(psid, asyncio.Lock())
    async with lock:
        conv = get_conversation(psid) or {"psid": psid, "customer_name": "ลูกค้า"}
        messages = get_messages(psid, limit=30)
        last_cust_msg = next(
            (m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"),
            "",
        )
        settings = get_settings()
        max_fup = int(settings.get("max_auto_followups", "8") or "8")
        is_followup = trigger_type == "FOLLOWUP"

        grill = grill_conversation(
            psid=psid,
            customer_name=conv.get("customer_name", "ลูกค้า"),
            messages=messages,
            conv_meta=conv,
            is_followup=is_followup,
            max_followups=max_fup,
            trigger_type=trigger_type,
        )
        decision = grill["decision"]
        branch = grill.get("branch", conv.get("branch", "ONLINE"))
        intent = grill.get("intent", "GREETING_INTEREST")

        if decision == "BLOCK":
            if grill.get("blacklist"):
                upsert_conversation(
                    {
                        "psid": psid,
                        "status": "BLACKLISTED",
                        "blacklist_reason": grill["reason"],
                        "next_followup_at": None,
                    }
                )
            elif grill.get("end_conversation"):
                upsert_conversation(
                    {
                        "psid": psid,
                        "status": "CLOSED_GRACEFULLY",
                        "next_followup_at": None,
                    }
                )
            elif (
                "already from admin" in (grill.get("reason") or "").lower()
                or "already replied" in (grill.get("reason") or "").lower()
                or "no customer messages" in (grill.get("reason") or "").lower()
            ):
                upsert_conversation(
                    {
                        "psid": psid,
                        "status": "CLOSED_GRACEFULLY",
                        "next_followup_at": None,
                    }
                )
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "BLOCK", grill["reason"], [])
            return {"decision": "BLOCK", "reason": grill["reason"]}

        if decision == "HANDOFF_IMAGE":
            last_cust_msg = next(
                (m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"),
                "",
            )
            img_url = last_cust_msg[7:-1] if last_cust_msg.startswith("[IMAGE:") and last_cust_msg.endswith("]") else ""
            vision = await asyncio.to_thread(analyze_customer_image_with_gemini, img_url)
            v_type = (vision or {}).get("type", "OTHER")
            if vision and v_type in ("SLIP", "ADDRESS"):
                extracted = vision.get("extracted_text") or "ส่งสลิป/ที่อยู่ทางรูปภาพ"
                prefix = "โอนแล้ว " if v_type == "SLIP" else ""
                synthetic_msgs = messages + [{"sender_role": "customer", "text": f"{prefix}{extracted}", "created_at": utc_now_iso()}]
                dry_run = get_bool_setting("dry_run_mode", True)
                closed = await asyncio.to_thread(
                    close_and_record_order, psid, conv.get("customer_name", "ลูกค้า"), synthetic_msgs, branch, conv.get("ad_name") or "", dry_run
                )
                order_obj = closed.get("order") or {}
                has_contact = bool(order_obj.get("phone") and order_obj.get("address") and len(str(order_obj.get("address"))) >= 10)
                if v_type == "SLIP":
                    reply_bubs = (
                        ["ได้รับสลิปโอนเงินเรียบร้อยแล้วค่ะพี่ หนูบันทึกยอดและเตรียมแพ็กจัดส่งฟรี EMS รอบวันนี้ให้เลยนะคะ", "รอรับของ 1–2 วันทำการได้เลยค่า ขอบคุณมากๆ ที่อุดหนุนนะคะ 🙏"]
                        if has_contact
                        else ["ได้รับสลิปโอนเงินเรียบร้อยแล้วค่ะพี่ หนูบันทึกยอดไว้ให้แล้วนะคะ", "รบกวนพี่พิมพ์ ชื่อ-ที่อยู่-เบอร์โทร จัดส่งให้หนูหน่อยค่า เดี๋ยวรีบแพ็กส่งฟรี EMS รอบวันนี้ให้เลย"]
                    )
                else:
                    reply_bubs = closed.get("confirm_bubbles") or []
                if reply_bubs:
                    send_res = await meta_client.send_3enter_sequence(psid, reply_bubs, dry_run=dry_run)
                    if not dry_run and send_res.get("ok"):
                        now_v = utc_now_iso()
                        sids = send_res.get("msg_ids") or []
                        for idx, b_text in enumerate(reply_bubs):
                            save_message(sids[idx] if idx < len(sids) else f"bot_vis_{psid}_{now_v}_{idx}", psid, "bot", b_text, now_v)
                upsert_conversation({"psid": psid, "branch": branch, "status": "WON" if has_contact else "WAITING_REPLY", "next_followup_at": None if has_contact else _compute_next_followup_iso(0)})
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "HANDOFF_ORDER", f"Vision Solo ({v_type}): {extracted[:100]}", reply_bubs)
                return {"decision": "HANDOFF_ORDER", "order": order_obj, "bubbles": reply_bubs}

            if vision and v_type == "PRODUCT":
                item_desc = (vision.get("item_desc") or vision.get("extracted_text") or "กางเกงยีนส์ปักฉลุ").strip()
                vis_price = int(vision.get("visible_price") or vision.get("amount") or 0)
                valid_prices = (990, 999, 1090, 1100, 1190, 1290, 1390, 1590, 1950, 1999, 2100, 2200, 2300, 2400)
                # ZERO-HALLUCINATION LOCK: NEVER guess or inject SKU codes from customer photos!
                sku_note = f"{item_desc} (ห้ามเดาหรือเอ่ยรหัส SKU ใดๆ เด็ดขาด ให้เรียกแค่ 'รุ่นนี้' หรือ 'ตัวนี้')"
                price_note = f"ราคาที่เห็นในรูป {vis_price:,} บาท" if vis_price in valid_prices else "ในรูปไม่ได้เขียนราคาไว้ (ห้ามเดาราคาเอง ให้ชมรุ่นที่เห็นและถามเอว/สะโพกเพื่อเช็กไซส์พร้อมส่งทันที)"
                messages = list(messages) + [{
                    "sender_role": "customer",
                    "text": f"ลูกค้าส่งรูปสินค้าเข้ามาดู: {sku_note} | {price_note}",
                    "created_at": utc_now_iso(),
                }]
                intent = "ASK_STOCK_MODEL"
                # Fall through directly to 3-Enter AI Closer below (ZERO silence on product photos!)
            else:
                upsert_conversation({"psid": psid, "branch": branch, "status": "HANDOFF", "next_followup_at": None})
                await asyncio.to_thread(
                    notify_admins_boss_mode,
                    branch,
                    conv.get("customer_name", "ลูกค้า"),
                    psid,
                    "IMAGE_RECEIVED",
                    "[ส่งรูปภาพเข้ามา]",
                    "ลูกค้าส่งรูปภาพเข้ามา",
                    "",
                    conv.get("ad_name") or "",
                    0,
                    img_url,
                )
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "HANDOFF_IMAGE", f"Escalated image to admins: {img_url}", [])
                return {"decision": "HANDOFF_IMAGE", "image_url": img_url}

        if decision == "HANDOFF_ORDER_EDIT":
            dry_run = get_bool_setting("dry_run_mode", True)
            last_cust_msg = next(
                (m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"),
                "",
            )
            edited = await asyncio.to_thread(
                update_order_and_reconfirm,
                psid,
                conv.get("customer_name", "ลูกค้า"),
                last_cust_msg,
                dry_run,
            )
            confirm_bubbles = edited.get("confirm_bubbles") or []
            if confirm_bubbles:
                send_res = await meta_client.send_3enter_sequence(psid, confirm_bubbles, dry_run=dry_run)
                if not dry_run and send_res.get("ok"):
                    now = utc_now_iso()
                    for idx, b_text in enumerate(confirm_bubbles):
                        mid = (send_res.get("msg_ids") or [])[idx] if idx < len(send_res.get("msg_ids") or []) else f"bot_{psid}_{now}_{idx}"
                        save_message(mid, psid, "bot", b_text, now)
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "HANDOFF_ORDER_EDIT", grill["reason"], confirm_bubbles)
            return {"decision": "HANDOFF_ORDER_EDIT", "order": edited.get("order"), "bubbles": confirm_bubbles}

        if decision == "HANDOFF_ORDER":
            dry_run = get_bool_setting("dry_run_mode", True)
            closed = await asyncio.to_thread(
                close_and_record_order,
                psid,
                conv.get("customer_name", "ลูกค้า"),
                messages,
                branch,
                conv.get("ad_name") or "",
                dry_run,
            )
            order_obj = closed.get("order") or {}
            confirm_bubbles = closed.get("confirm_bubbles") or []
            # TRUE AI_SOLO ORDER CLOSER: send verified confirmation card automatically when real phone + address were extracted!
            sent_confirm = False
            has_real_contact = bool(order_obj.get("phone") and order_obj.get("address") and len(str(order_obj.get("address"))) >= 10)
            if confirm_bubbles and has_real_contact:
                send_res = await meta_client.send_3enter_sequence(psid, confirm_bubbles, dry_run=dry_run)
                if not dry_run and send_res.get("ok"):
                    sent_confirm = True
                    now_c = utc_now_iso()
                    sids = send_res.get("msg_ids") or []
                    for idx, b_text in enumerate(confirm_bubbles):
                        save_message(sids[idx] if idx < len(sids) else f"bot_ord_{psid}_{now_c}_{idx}", psid, "bot", b_text, now_c)
            upsert_conversation(
                {
                    "psid": psid,
                    "branch": branch,
                    "status": "WON",
                    "followup_stage": 0,
                    "next_followup_at": None,
                }
            )
            mode_tag = "AI_SOLO_CONFIRMED" if sent_confirm else "Silent handoff to human admin"
            log_grill(
                psid,
                conv.get("customer_name", "ลูกค้า"),
                trigger_type,
                "HANDOFF_ORDER",
                f"{grill['reason']} ({mode_tag}) | Order #{order_obj.get('id')} ({order_obj.get('items')} {order_obj.get('amount')}฿)",
                confirm_bubbles if sent_confirm else [],
            )
            return {"decision": "HANDOFF_ORDER", "order": order_obj, "bubbles": confirm_bubbles if sent_confirm else []}

        if decision == "HANDOFF_ESCALATE":
            last_cust_msg = next(
                (m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"),
                "",
            )
            # Zero-silence Auto-Tracking Assist: if customer asks about parcel/delivery/exchange shipping status,
            # look up REAL tracking in myorder_sync or send warm instant reassurance while alerting staff!
            auto_trk_reply = ""
            if (not is_followup) and re.search(r"(เลขพัสดุ|ส่งหรือยัง|ส่งรึยัง|ส่งยัง|ส่งมาหรือยัง|ส่งคืนมาให้รึยัง|ส่งคืนมาหรือยัง|ตามของ|ถึงไหนแล้ว|เช็กพัสดุ|เช็คพัสดุ)", last_cust_msg or ""):
                try:
                    from myorder_audit import find_latest_parcel_for_customer
                    cust_ph_m = re.search(r"0[689]\d[\s\-]?\d{3}[\s\-]?\d{4}", " ".join(m.get("text", "") for m in messages[-12:]))
                    cust_ph = cust_ph_m.group(0) if cust_ph_m else ""
                    p_hit = find_latest_parcel_for_customer(conv.get("customer_name") or "", cust_ph, days=21)
                    if p_hit and p_hit.get("tracking_no"):
                        st_txt = p_hit.get("parcel_status") or "เตรียมจัดส่ง"
                        auto_trk_reply = f"เช็กให้แล้วค่ะพี่ เลขพัสดุ {p_hit['tracking_no']} (รอบ {p_hit.get('order_date','')}) สถานะล่าสุด: {st_txt} ค่ะ 🙏"
                    else:
                        auto_trk_reply = "ได้รับข้อความแล้วค่ะพี่ เดี๋ยวหนูรีบเช็กรอบจัดส่งกับคลังแล้วแจ้งเลขพัสดุกลับให้นะคะ 🙏"
                    if auto_trk_reply and get_bool_setting("auto_pilot_enabled", True) and not get_bool_setting("dry_run_mode", False):
                        sent_ok = await asyncio.to_thread(meta_client.send_message, psid, auto_trk_reply)
                        if sent_ok:
                            add_message(f"bot_trk_{int(time.time()*1000)}", psid, "bot", auto_trk_reply, "")
                except Exception:
                    auto_trk_reply = ""
            upsert_conversation(
                {
                    "psid": psid,
                    "branch": branch,
                    "status": "HANDOFF",
                    "next_followup_at": None,
                }
            )
            await asyncio.to_thread(
                send_telegram_handoff,
                branch,
                conv.get("customer_name", "ลูกค้า"),
                psid,
                decision,
                last_cust_msg,
                grill["reason"] + (f" | AI ตอบกลับแล้ว: {auto_trk_reply[:60]}" if auto_trk_reply else ""),
            )
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, decision, grill["reason"], [auto_trk_reply] if auto_trk_reply else [])
            return {"decision": decision, "reason": grill["reason"], "auto_trk_reply": auto_trk_reply}

        # Generate 3-Enter bubbles (fetch full Ad post caption/price so reply matches exact post)
        stage = int(conv.get("followup_stage") or 0)
        ad_id_val = conv.get("ad_id") or ""
        if ad_id_val:
            if ad_id_val not in _AD_POST_CACHE:
                _AD_POST_CACHE[ad_id_val] = (await asyncio.to_thread(meta_client.get_ad_post_text, ad_id_val)) or ""
            ad_post_text = _AD_POST_CACHE[ad_id_val]
        else:
            ad_post_text = ""
        # Deep history + CRM/Order lookup so AI ALWAYS remembers VIP returning customers & NEVER re-asks their address!
        brain_messages = list(messages)
        if (
            not is_followup
            and re.search(r"(ที่อยู่เดิม|ส่งที่เดิม|ใช้ที่อยู่เดิม|ตามที่อยู่เดิม|ที่อยู่เก่า|ส่งตามเดิม|ที่อยู่คุณ|ที่อยู่พี่|ที่อยู่แม่|ส่งที่อยู่|เหมือนเดิม)", last_cust_msg or "")
            and conv.get("conv_id")
        ):
            deep_msgs = await asyncio.to_thread(meta_client.fetch_conversation_messages, conv["conv_id"], 80)
            if deep_msgs and len(deep_msgs) > len(messages):
                brain_messages = list(deep_msgs)

        # Check saved order in chatbot.db AND persistent 12,000+ orders in finance_hub.db -> real VIP memory!
        prev_ord = None
        try:
            from db import get_latest_order_by_psid, lookup_vip_customer_in_finance_hub
            prev_ord = get_latest_order_by_psid(psid)
            if not prev_ord or not (prev_ord.get("phone") and prev_ord.get("address")):
                fin_vip = lookup_vip_customer_in_finance_hub(conv.get("customer_name") or "")
                if fin_vip:
                    prev_ord = fin_vip
        except Exception:
            prev_ord = None

        # AI_SOLO VIP ONE-CLICK AUTO-CLOSE: returning VIP confirms "ที่อยู่เดิมเลย" / "ส่งที่เดิม" -> close order SOLO immediately!
        _vip_confirm_re = r"(ที่อยู่เดิม(?:เลย|ค่ะ|คะ|นะ|ครับ)?|ส่งที่เดิม|ใช้ที่อยู่เดิม|ตามที่อยู่เดิม|ส่งตามเดิม|เหมือนเดิม(?:เลย|ค่ะ|คะ)?)"
        if (
            not is_followup
            and prev_ord
            and prev_ord.get("phone")
            and prev_ord.get("address")
            and re.search(_vip_confirm_re, last_cust_msg or "")
            and conv.get("status") != "WON"
        ):
            synthetic_msgs = list(brain_messages) + [
                {
                    "sender_role": "customer",
                    "text": f"ชื่อ {prev_ord.get('recipient_name') or conv.get('customer_name','ลูกค้า')} ที่อยู่ {prev_ord['address']} เบอร์ {prev_ord['phone']}",
                    "created_at": utc_now_iso(),
                }
            ]
            order_obj = extract_order_from_messages(
                psid, conv.get("customer_name", "ลูกค้า"), branch, conv.get("ad_name") or "", synthetic_msgs
            )
            order_obj["recipient_name"] = prev_ord.get("recipient_name") or order_obj.get("recipient_name") or conv.get("customer_name", "ลูกค้า")
            order_obj["phone"] = prev_ord["phone"]
            order_obj["address"] = prev_ord["address"]
            dry_run = get_bool_setting("dry_run_mode", True)
            confirm_bubbles = build_solo_order_confirm_bubbles(order_obj)
            send_res = await meta_client.send_3enter_sequence(psid, confirm_bubbles, dry_run=dry_run)
            sent_confirm = bool(not dry_run and send_res.get("ok"))
            if sent_confirm:
                now = utc_now_iso()
                sent_ids = send_res.get("msg_ids") or []
                for idx, b_text in enumerate(confirm_bubbles):
                    mid = sent_ids[idx] if idx < len(sent_ids) else f"bot_vip_{psid}_{now}_{idx}"
                    save_message(mid, psid, "bot", b_text, now)
            order_id = save_order(order_obj)
            tg_sent = await send_order_alert(order_obj, solo_confirmed=sent_confirm)
            if tg_sent:
                mark_order_telegram_sent(order_id)
            upsert_conversation({"psid": psid, "branch": branch, "status": "WON", "next_followup_at": None})
            log_grill(
                psid,
                conv.get("customer_name", "ลูกค้า"),
                trigger_type,
                "HANDOFF_ORDER",
                f"AI_SOLO_VIP_CONFIRMED #{order_id} (used saved address from VIP DB) | {order_obj.get('payment_method')} {order_obj.get('amount')}฿",
                confirm_bubbles if sent_confirm else [],
            )
            return {"decision": "HANDOFF_ORDER", "order": order_obj, "bubbles": confirm_bubbles if sent_confirm else []}

        has_prev_in_msgs = any(
            any(k in (m.get("text") or "") for k in ("สรุปออเดอร์", "รับออเดอร์ค่ะ", "ที่อยู่ :", "จัดส่งแล้ว", "ชำระเงินแล้ว"))
            for m in brain_messages[:-2]
        )
        if prev_ord or has_prev_in_msgs:
            old_sku_hint = (prev_ord.get("items") if prev_ord else "") or "ไซส์เดิม"
            saved_addr_hint = ""
            if prev_ord and prev_ord.get("phone") and prev_ord.get("address"):
                saved_addr_hint = f" | ชื่อ: {prev_ord.get('recipient_name','')} เบอร์: {prev_ord['phone']} ที่อยู่: {prev_ord['address'][:45]}..."
            vip_note = (
                f"⭐ ลูกค้าเก่า VIP เคยซื้อกับร้านแล้ว (มีที่อยู่เดิมและเบอร์โทรในระบบแล้ว | เดิม: {old_sku_hint}{saved_addr_hint}) — "
                "ห้ามขอชื่อ-ที่อยู่-เบอร์โทรใหม่เด็ดขาด! ให้ถามปิดการขายทันทีว่า 'จัดส่งที่อยู่เดิมเลยไหมคะพี่ รับโอนหรือปลายทางดีคะ' พร้อมอัพเซล 2 ตัว/เซต"
            )
            ad_post_text = f"{vip_note}\n{ad_post_text}".strip()

        if trigger_type == "INSTANT_REPLY":
            # RED FLAG ALERT: Instantly notify Telegram group if a customer with past 'พัสดุตีกลับ' messages the page!
            try:
                _ret_seen = globals().setdefault("_RETURNED_REDFLAG_SEEN", set())
                _ret_key = (psid, datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d"))
                if _ret_key not in _ret_seen:
                    _ph_cand = (prev_ord.get("phone") if prev_ord else "") or ""
                    if not _ph_cand:
                        _m_ph = re.search(r"0[689]\d{8}", " ".join((m.get("text") or "") for m in messages[-8:]))
                        _ph_cand = _m_ph.group(0) if _m_ph else ""
                    from myorder_audit import find_returned_customer_history
                    _ret_hits = await asyncio.to_thread(find_returned_customer_history, conv.get("customer_name") or "", _ph_cand)
                    if _ret_hits:
                        _ret_seen.add(_ret_key)
                        _ret_tot = sum(int(x.get("amount") or 0) for x in _ret_hits)
                        _ret_lines = " | ".join(
                            f"{x.get('order_date','')} ฿{int(x.get('amount') or 0):,} ({x.get('tracking_no') or '-'})"
                            for x in _ret_hits[:10]
                        )
                        _last_txt = next(((m.get("text") or "")[:100] for m in reversed(messages) if m.get("sender_role") == "customer"), "")
                        _ret_reason = (
                            f"🚨 RED FLAG ลูกค้าเคยตีกลับ {len(_ret_hits)} ครั้ง (รวมยอดตีกลับ ฿{_ret_tot:,}) "
                            f"[{_ret_lines}] ทักแชทเข้ามา! (ระวังส่ง COD — แนะนำให้โอนก่อน)"
                        )
                        await asyncio.to_thread(
                            notify_admins_boss_mode,
                            branch,
                            conv.get("customer_name", "ลูกค้า"),
                            psid,
                            "FRAUD_ALERT",
                            _last_txt,
                            _ret_reason,
                        )
                        # Also DM Owner directly so Owner never misses a repeat-returner alert
                        try:
                            from autonomous_cfo_agent import _send_owner_tg
                            await asyncio.to_thread(
                                _send_owner_tg,
                                f"🚨 <b>[RED FLAG ลูกค้าเคยตีกลับทักแชท!]</b>\n"
                                f"👤 <b>{conv.get('customer_name', 'ลูกค้า')}</b>\n"
                                f"↩️ ประวัติตีกลับทั้งหมด (ตั้งแต่เคยสั่ง): <b>{len(_ret_hits)} ครั้ง | รวม ฿{_ret_tot:,}</b>\n"
                                + "\n".join(f"  • {x.get('order_date','')} | {x.get('tracking_no') or '-'} | ฿{int(x.get('amount') or 0):,}" for x in _ret_hits[:10])
                                + f"\n💬 ข้อความล่าสุด: {_last_txt}",
                            )
                        except Exception:
                            pass
            except Exception as _re_err:
                print(f"[ReturnRedFlag] warn: {_re_err}")
            # 1-second instant reply on new chats! 12s dedup prevents 3x-6x spam bursts (Sribuhom / Bom Simaporn fix)
            _lbt = parse_iso_dt(conv.get("last_bot_msg_at"))
            if _lbt and (datetime.now(timezone.utc) - _lbt).total_seconds() < 12:
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "BLOCK", "Bot replied <12s ago (burst anti-spam)", [])
                return {"decision": "BLOCK", "reason": "burst_cooldown_12s"}
            if ADMIN_YIELD_SEC > 0:
                _since = seconds_since_human_admin(messages)
                if _since is not None and _since < ADMIN_YIELD_SEC:
                    log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "YIELD_TO_ADMIN", f"Human admin spoke {int(_since)}s ago -> brief yield", [])
                    return {"decision": "BLOCK", "reason": "yield_to_admin"}

        bubbles = await asyncio.to_thread(
            generate_3enter_reply,
            conv.get("customer_name", "ลูกค้า"),
            branch,
            intent,
            brain_messages,
            grill.get("already_covered", {}),
            conv.get("ad_name") or "",
            conv.get("campaign_name") or "",
            is_followup,
            stage,
            ad_post_text,
        )
        if bubbles:
            _gb, _gr = guard_bubbles(brain_messages or messages, bubbles)
            if _gr:
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "GUARD_FIX", "; ".join(_gr)[:300], _gb)
            bubbles = _gb
            if not bubbles:
                return {"decision": "BLOCK", "reason": "reply_guard_removed_all: " + "; ".join(_gr)[:120]}
            # Stage 2: Token-efficient AI-Checks-AI Critic Loop (verifies prices, context, polite declines, shirts OOS)
            _cb, _cnote = await asyncio.to_thread(
                ai_critic_check_and_rewrite,
                brain_messages or messages,
                bubbles,
                f"{conv.get('ad_name') or ''} {ad_post_text or ''}".strip(),
                is_followup,
            )
            if _cnote:
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "CRITIC_LOOP", _cnote[:300], _cb)
            if not _cb:
                if _cnote.startswith("CRITIC_BLOCK"):
                    upsert_conversation({"psid": psid, "status": "CLOSED_GRACEFULLY", "next_followup_at": None})
                return {"decision": "BLOCK", "reason": _cnote or "critic_blocked"}
            bubbles = _cb
        if not bubbles:
            from brain_3enter import LAST_LLM_STATUS as _llm_st
            llm_failed = not bool(_llm_st.get("ok", True))
            if llm_failed:
                # Temporary API/503 error -> NEVER kill the chat! Retry automatically in 2 minutes!
                retry_iso = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
                upsert_conversation({"psid": psid, "branch": branch, "status": "WAITING_REPLY", "next_followup_at": retry_iso})
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "RETRY_2M", "LLM transient error -> retry in 2m", [])
                return {"decision": "RETRY", "reason": "LLM transient error -> retry in 2m"}
            if not is_followup:
                # NEVER kill an incoming customer chat on INSTANT_REPLY! Retry in 2m so customer is never ignored.
                retry_iso = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
                upsert_conversation({"psid": psid, "branch": branch, "status": "WAITING_REPLY", "next_followup_at": retry_iso})
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "RETRY_2M", "Empty instant reply -> retry in 2m", [])
                return {"decision": "RETRY", "reason": "Empty instant reply -> retry in 2m"}
            if is_followup and stage + 1 < int(get_settings().get("max_auto_followups") or 20):
                # Advance to next follow-up angle instead of permanently killing the chat!
                nxt_iso = _compute_next_followup_iso(stage + 1)
                upsert_conversation({"psid": psid, "branch": branch, "status": "WAITING_REPLY", "followup_stage": stage + 1, "next_followup_at": nxt_iso})
                log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "ADVANCE_STAGE", f"Advance to stage {stage + 2}", [])
                return {"decision": "ADVANCE_STAGE", "reason": "Advance follow-up stage"}
            upsert_conversation({"psid": psid, "branch": branch, "status": "CLOSED_GRACEFULLY", "next_followup_at": None})
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "BLOCK", "All follow-up stages exhausted/closed", [])
            return {"decision": "BLOCK", "reason": "Follow-up exhausted / closed"}

        # ONLY verified Size Chart + Branch Storefront photos (ZERO product SKU photos!)
        image_urls: List[str] = pick_images_for_reply(brain_messages, intent, branch, ad_post_text, is_followup)
        dry_run = get_bool_setting("dry_run_mode", True)
        send_res = await meta_client.send_3enter_sequence(psid, bubbles, dry_run=dry_run, image_urls=image_urls)

        new_stage = (stage + 1) if is_followup else 0
        next_fup = _compute_next_followup_iso(new_stage)

        if not dry_run and send_res.get("ok"):
            now = utc_now_iso()
            sent_ids = send_res.get("msg_ids") or []
            for idx, b_text in enumerate(bubbles):
                mid = sent_ids[idx] if idx < len(sent_ids) else f"bot_{psid}_{now}_{idx}"
                save_message(mid, psid, "bot", b_text, now)
            img_count = int(send_res.get("image_count") or (1 if send_res.get("image_sent") else 0))
            for img_idx in range(img_count):
                msg_pos = len(bubbles) + img_idx
                img_mid = sent_ids[msg_pos] if len(sent_ids) > msg_pos else f"bot_img_{psid}_{now}_{img_idx}"
                save_message(img_mid, psid, "bot", "[BOT_SENT_IMAGE]", now)
            close_gracefully = bool(grill.get("close_after_send"))
            also_escalate = bool(grill.get("also_escalate"))
            if also_escalate:
                new_status = "HANDOFF"
                final_next_fup = None
            elif close_gracefully:
                new_status = "CLOSED_GRACEFULLY"
                final_next_fup = None
            else:
                new_status = "WAITING_REPLY"
                final_next_fup = next_fup
            upsert_conversation(
                {
                    "psid": psid,
                    "branch": branch,
                    "status": new_status,
                    "last_bot_msg_at": now,
                    "followup_stage": 0 if (close_gracefully or also_escalate) else new_stage,
                    "next_followup_at": final_next_fup,
                }
            )
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "SEND", grill["reason"], bubbles)
            last_cust_msg = next((m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"), "")
            if also_escalate:
                await asyncio.to_thread(
                    send_telegram_handoff,
                    branch,
                    conv.get("customer_name", "ลูกค้า"),
                    psid,
                    intent,
                    last_cust_msg,
                    grill["reason"],
                )
            photo_assist_intents = {
                "ASK_STOCK_MODEL",
                "ASK_COLOR_LENGTH",
                "ASK_STYLE_FIT",
                "ASK_PRICE_PROMO",
                "ASK_SIZE_CHART",
                "ASK_COD",
                "GENERAL_INQUIRY",
            }
            if (
                not close_gracefully
                and not is_followup
                and grill.get("intent") in photo_assist_intents
                and last_cust_msg.strip() not in ("", "[STICKER]")
            ):
                await asyncio.to_thread(
                    notify_admins_boss_mode,
                    branch,
                    conv.get("customer_name", "ลูกค้า"),
                    psid,
                    "ADMIN_ASSIST_PHOTO",
                    last_cust_msg,
                    "เข้าส่งรูป+ทวนลูกค้า",
                    "",
                    conv.get("ad_name") or "",
                    0,
                )
            return {"decision": "SEND", "bubbles": bubbles, "send_res": send_res}
        elif dry_run:
            upsert_conversation(
                {
                    "psid": psid,
                    "branch": branch,
                    "status": "WAITING_REPLY",
                    "followup_stage": new_stage,
                    "next_followup_at": next_fup,
                }
            )
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "DRY_RUN", grill["reason"], bubbles)
            return {"decision": "DRY_RUN", "bubbles": bubbles}
        else:
            err_str = str(send_res.get("errors") or "")
            log_grill(psid, conv.get("customer_name", "ลูกค้า"), trigger_type, "ERROR", err_str, bubbles)
            is_unreachable = ("#10" in err_str or "#551" in err_str or trigger_type == "COMMENT_BOT_FOLLOWUP")
            upsert_conversation({
                "psid": psid,
                "branch": branch,
                "status": "HANDOFF_UNREACHABLE" if is_unreachable else "HANDOFF",
                "next_followup_at": None,
            })
            last_cust_msg = next((m.get("text", "") for m in reversed(messages) if m.get("sender_role") == "customer"), "")
            alert_kind = "COMMENT_ALERT" if trigger_type == "COMMENT_BOT_FOLLOWUP" else "BOT_CANNOT_HANDLE"
            if trigger_type == "COMMENT_BOT_FOLLOWUP" or "#10" in err_str:
                reason_txt = "ลูกค้าเม้น/เกิน 24 ชม. ของ Meta (#10)"
            elif "#551" in err_str:
                reason_txt = "Meta ยังไม่เปิดหน้าต่างข้อความ (#551)"
            else:
                reason_txt = "บอทส่งไม่สำเร็จ"
            await asyncio.to_thread(
                notify_admins_boss_mode,
                branch,
                conv.get("customer_name", "ลูกค้า"),
                psid,
                alert_kind,
                last_cust_msg or "ทักเข้ามา",
                reason_txt,
            )
            return {"decision": "ERROR", "errors": send_res.get("errors")}


def _is_closing_or_no_reply_needed(text: str, recent_msgs: Optional[List[Dict[str, Any]]] = None) -> bool:
    """Return True when customer's last message is a sticker, emoji-only, or polite closing ack (no admin reply needed)."""
    t = (text or "").strip()
    if t in ("", "[STICKER]"):
        return True
    if t.startswith("[IMAGE:"):
        return False
    if not re.search(r"[ก-๙a-zA-Z0-9]", t):
        return True

    low = t.lower()
    has_question_or_negotiate = any(q in low for q in ("?", "ไหม", "มั้ย", "รึเปล่า", "หรือเปล่า", "เท่าไหร่", "เท่าไร", "ลดได้", "ลดอีก", "เปลี่ยน", "ผิด", "ตำหนิ"))

    # Early check for rejections, declines, deferrals, "just browsing", or "just letting you know" endings (even if text contains ดู/สั่ง/สี/แวะ/รูป/ส่ง)
    decline_or_busy_phrases = (
        "ยังไม่เอา", "ไม่เอา", "ยังไม่รับ", "ไม่รับ", "ยังก่อน", "ไม่ชอบ", "ไม่ถูกใจ",
        "ยังไม่สั่ง", "ยังไม่ได้สั่ง", "ไม่สั่งแล้ว", "ไม่ได้สั่ง", "ยังไม่ซื้อ",
        "แพงมาก", "แพงไป", "เกินงบ", "งบไม่ถึง", "ถามเฉย", "ดูเฉย", "ดูไว้ก่อน", "ไว้ดู", "ส่องเฉย",
        "ขอดูก่อน", "ขอคิดดูก่อน", "คิดดูก่อน", "ตัดสินใจก่อน", "ผ่านก่อน", "ไว้ก่อน", "งั้นไม่เป็นไร", "ไม่เป็นไร",
        "ไว้โอกาสหน้า", "ไว้แวะ", "เดี๋ยวแวะ", "เด่วแวะ", "เดวแวะ", "แวะมาดู", "แวะไปดู", "มาดูเอง", "ไปดูเอง", "แวะมาลอง", "แวะไปลอง", "เดวแวะมา", "เดวแวะไป", "เดี๋ยวไปดูต่อ", "ไปดูต่อ", "ขอตัดสินใจ", "เอาไว้ก่อน", "เดวค่อย", "เดี๋ยวค่อย", "แค่นี้นะ", "พอแล้ว", "ยังไม่สะดวก", "ไม่สะดวก", "ไม่ว่าง", "ติดธุระ",
        "พบหมอ", "หาหมอ", "ขับรถ", "จะรีบตอบกลับ", "เดี๋ยวตอบกลับ", "เดี๋ยวทัก", "ไว้ทัก",
        "ถ้ามีแบบ", "ส่งรูปมาให้ดู", "ส่งมาให้ดูบ้าง", "เดี๋ยวรอ", "บอกเฉย", "แจ้งไว้", "แค่นี้ก่อน", "มีแบบใหม่",
    )
    if not has_question_or_negotiate and any(p in low for p in decline_or_busy_phrases):
        return True

    # Early check for unambiguous closing acks / thank-you / already-ordered / post-purchase feedback endings before buying-signal match
    if len(low) <= 80 and any(p in low for p in ("รับทราบ", "ได้รับของแล้ว", "ได้รับแล้ว", "ได้ของแล้ว", "ขอบคุณ", "ขอบคุน", "ขอบพระคุณ", "ขอบใจ", "เรียบร้อยแล้ว", "ใส่ได้พอดี", "ใส่สวย", "ผ้าดีมาก", "สวยมาก", "ชอบมาก", "ตรงปก", "สั่งแล้ว", "สั่งแร้ว", "สั่งไปแล้ว", "สั่งเรียบร้อย", "กดสั่งแล้ว", "ซื้อแล้ว")) and not has_question_or_negotiate:
        return True

    # Keep alerting if there is ANY question, buying intent, sizing, payment, address, or after-sales signal
    keep_signals = (
        "?", "ไหม", "มั้ย", "รึเปล่า", "หรือเปล่า", "กี่", "เท่าไหร่", "เท่าไร", "ไหน", "อะไร", "ยังไง", "ตอนไหน", "วันไหน",
        "เอว", "สะโพก", "ไซส์", "ไซด์", "size", "xl", "โอน", "ปลายทาง", "cod", "สั่ง", "รับตัว", "รับไซ", "เอาตัว", "เอาไซ", "ส่ง", "ที่อยู่",
        "โทร", "สลิป", "เลขพัสดุ", "เปลี่ยน", "ตำหนิ", "ผิด", "ราคา", "ลด", "โปร", "สี", "ทรง", "ยาว",
        "กระโปรง", "ขาสั้น", "เสื้อ", "สนใจ", "ดู", "รูป", "ตาราง", "สาขา", "อยู่ตรงไหน",
    )
    if any(k in low for k in keep_signals) or re.search(r"\b0[689]\d", low):
        return False

    # Short polite closing / acknowledgement phrases (admin intentionally doesn't reply further)
    closing_phrases = (
        "ขอบคุณ", "ขอบพระคุณ", "ขอบใจ", "รับทราบ", "โอเค", "ok", "okja", "ok ja", "ok ka", "ok kha", "thank you", "thanks", "เคจ้า", "เคค่ะ", "เคคะ", "เคค่า",
        "ไว้แวะ", "เดี๋ยวแวะ", "เด่วแวะ", "ไว้โอกาสหน้า", "ไว้ก่อน", "ยังไม่สะดวก", "ยังไม่ได้ไป",
        "ไม่เป็นไร", "เรียบร้อย", "ได้รับของแล้ว", "ได้รับแล้ว", "สาธุ", "ยินดี", "เข้าใจแล้ว",
        "สวยมาก", "น่ารักมาก", "ถูกใจมาก", "ใส่พอดี", "ตรงปก",
    )
    if len(low) <= 65 and any(p in low for p in closing_phrases):
        return True

    # Pure short acknowledgement like "ค่ะ", "จ้า", "ได้ค่ะ", "อ่อค่ะ"
    if re.match(r"^(?:ได้|อ่อ|อ๋อ|อืม|จ้า|จร้า|จ้ะ|ค่ะ|คะ|ค่า|นะคะ|นะค่ะ|ครับ|คับ)+[!.\s🙏❤️🥰👍]*$", low):
        return True

    # After order is already closed/billed in recent messages, short trailing message needs no alert
    if recent_msgs and len(low) <= 45:
        recent_page = " ".join(
            (m.get("text") or "") for m in recent_msgs[-5:-1] if m.get("sender_role") != "customer"
        )
        if any(mk in recent_page for mk in ("สรุปออเดอร์การสั่งซื้อ", "รับออเดอร์ค่ะ", "คุณร้องขอไป ฿", "ทำเครื่องหมายคำสั่งซื้อว่า")):
            return True

    return False


_POST_CAPTION_CACHE: Dict[str, str] = {}


_FRAUD_SEEN_KEYS: set = set()


def _check_fraud_and_deletions(psid: str, cust_name: str, branch: str, raw_msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect deleted Meta messages (admin hid/deleted chat msg) & suspicious private bank/Line diversions."""
    findings: List[Dict[str, Any]] = []
    if len(raw_msgs) < 2:
        return findings
    raw_mids = {m.get("id") for m in raw_msgs if m.get("id")}
    oldest_dt = parse_iso_dt(raw_msgs[0].get("created_time"))
    if oldest_dt:
        now_utc_chk = datetime.now(timezone.utc)
        with get_conn() as conn:
            saved = conn.execute(
                "SELECT msg_id, sender_role, text, created_at FROM messages WHERE psid = ? AND sender_role != 'bot' AND msg_id LIKE 'm_%' ORDER BY created_at ASC",
                (psid,),
            ).fetchall()
        for row in saved:
            mid = row["msg_id"]
            s_dt = parse_iso_dt(row["created_at"])
            # Only flag messages strictly newer than oldest_dt AND older than 90s (avoid Meta indexing lag)
            if s_dt and s_dt > (oldest_dt + timedelta(seconds=5)) and (now_utc_chk - s_dt).total_seconds() > 90 and mid not in raw_mids:
                fkey = ("DEL", mid)
                if fkey not in _FRAUD_SEEN_KEYS:
                    _FRAUD_SEEN_KEYS.add(fkey)
                    txt = (row["text"] or "")[:120]
                    reason = f"ข้อความ ({row['sender_role']}) ถูกลบออกจากแชทเพจ!"
                    log_grill(psid, cust_name, "FRAUD_AUDIT", "FRAUD_MSG_DELETED", f"{reason} | {txt}", [])
                    findings.append({"type": "FRAUD_MSG_DELETED", "psid": psid, "customer_name": cust_name, "text": txt})
                    notify_admins_boss_mode(branch, cust_name, psid, "FRAUD_ALERT", txt, reason)
    # Check admin messages for unauthorized personal bank numbers / Line IDs
    official_whitelist = set(
        x.strip() for x in (get_settings().get("OFFICIAL_BANK_WHITELIST", "") or "").split(",") if x.strip()
    )
    for m in raw_msgs[-6:]:
        mid = m.get("id") or ""
        from_id = (m.get("from") or {}).get("id")
        txt = (m.get("message") or "").strip()
        if from_id != meta_client.page_id or not txt or _is_bot_style_msg(txt):
            continue
        if any(mk in txt for mk in SYSTEM_ORDER_MARKERS) or any(mk in txt for mk in ADMIN_BILL_MARKERS):
            continue
        if any(st in txt for st in ("📍", "เซนทรัล", "เซ็นทรัล", "พิกัดหน้าร้าน", "จัดส่งไปที่", "ผู้รับ:", "ที่อยู่:", "ที่อยู่ :", "0932135716", "082-927-1808", "0829271808", "083-078-9329", "0830789329", "098-110-8961", "0981108961")):
            continue
        digits_list = re.findall(r"\b\d[\d\-]{8,14}\d\b", txt)
        clean_nums = [re.sub(r"\D", "", d) for d in digits_list if 10 <= len(re.sub(r"\D", "", d)) <= 13]
        has_bank_ctx = any(k in txt.lower() for k in ("บัญชี", "โอน", "พร้อมเพย์", "กสิกร", "ไทยพาณิชย์", "กรุงไทย", "กรุงเทพ", "ออมสิน", "kbank", "scb", "ktb"))
        suspicious_num = [n for n in clean_nums if not any(w in n for w in official_whitelist)] if (clean_nums and has_bank_ctx) else []
        has_line_divert = bool(re.search(r"(?:แอดไลน์|id\s*line|ไลน์ส่วนตัว|ทักไลน์)\s*[:@]?\s*[a-zA-Z0-9._-]{3,}", txt, re.IGNORECASE))
        if suspicious_num or has_line_divert:
            fkey = ("LEAK", mid)
            if fkey not in _FRAUD_SEEN_KEYS:
                _FRAUD_SEEN_KEYS.add(fkey)
                reason = "แอดมินส่งเลขบัญชี/พร้อมเพย์" if suspicious_num else "แอดมินชวนลูกค้าแอดไลน์ส่วนตัว"
                log_grill(psid, cust_name, "FRAUD_AUDIT", "FRAUD_BANK_OR_LINE_LEAK", f"{reason} | {txt[:120]}", [])
                findings.append({"type": "FRAUD_BANK_OR_LINE_LEAK", "psid": psid, "customer_name": cust_name, "text": txt[:120]})
                notify_admins_boss_mode(branch, cust_name, psid, "FRAUD_ALERT", txt[:120], reason)
    return findings


async def poller_loop() -> None:
    """24/7 Turbo Cloud Poller: 1-second fast poll (top 8 chats) + deep 25-chat sync every 10th cycle so AI beats human admins."""
    await asyncio.sleep(2)
    _poll_cycle = 0
    while True:
        try:
            auto_pilot = get_bool_setting("auto_pilot_enabled", False)
            _poll_cycle += 1
            if _poll_cycle == 1 or (_poll_cycle % 60 == 0):
                convs = await asyncio.to_thread(meta_client.fetch_conversations, 100, 10)
            else:
                convs = await asyncio.to_thread(meta_client.fetch_conversations, 5, 4)
            # Periodically sync Meta Spam/Other folder -> permanently BLACKLIST so bot NEVER digs spam chats back into Inbox!
            if _poll_cycle == 1 or _poll_cycle % 30 == 0:
                try:
                    spam_psids = await asyncio.to_thread(meta_client.fetch_spam_psids, 100)
                    for spid in spam_psids:
                        upsert_conversation({"psid": spid, "status": "BLACKLISTED", "blacklist_reason": "Admin moved to Spam folder", "next_followup_at": None})
                except Exception:
                    pass
            ad_rows = list_ad_knowledge()
            for c in convs:
                participants = (c.get("participants") or {}).get("data", [])
                cust_p = next((p for p in participants if p.get("id") != meta_client.page_id), None)
                if not cust_p:
                    continue
                psid = cust_p.get("id")
                if _psid_locks.get(psid) and _psid_locks[psid].locked():
                    continue
                cust_name = cust_p.get("name", "ลูกค้า")
                raw_msgs = list(reversed((c.get("messages") or {}).get("data", [])))
                if not raw_msgs:
                    continue

                existing = get_conversation(psid)
                latest_raw_mid = raw_msgs[-1].get("id")
                unread_cnt = c.get("unread_count")
                if existing and existing.get("last_msg_id") == latest_raw_mid:
                    # If admin already opened & read a HANDOFF chat in Meta Inbox (unread_count == 0) -> close handoff cleanly (never re-arm into followup_loop!)
                    if unread_cnt == 0 and existing.get("status") in ("HANDOFF", "HANDOFF_ALERTED", "HANDOFF_CRITICAL"):
                        upsert_conversation({"psid": psid, "status": "CLOSED_GRACEFULLY", "next_followup_at": None})
                    ex_st = existing.get("status")
                    ex_now = datetime.now(timezone.utc)
                    ex_cust_dt = parse_iso_dt(existing.get("last_customer_msg_at"))
                    ex_bot_dt = parse_iso_dt(existing.get("last_bot_msg_at"))
                    ex_adm_dt = parse_iso_dt(existing.get("last_admin_msg_at"))
                    # 1) INSTANT REPLY (0s delay — faster than human admin!): whenever customer is the latest speaker, let AI + Self-Gatekeeper reply immediately!
                    if (
                        ex_st not in ("WON", "BLACKLISTED", "CLOSED_GRACEFULLY", "HANDOFF", "HANDOFF_ALERTED", "HANDOFF_CRITICAL")
                        and ex_cust_dt
                        and (not ex_bot_dt or ex_cust_dt > ex_bot_dt)
                        and (not ex_adm_dt or ex_cust_dt > ex_adm_dt)
                        and (ex_now - ex_cust_dt).total_seconds() <= 1800
                    ):
                        pass
                    # 2) If admin was last speaker >= 5m ago and customer is silent inside 23h window -> fire 8-Step Follow-up IMMEDIATELY!
                    elif ex_st == "ADMIN_REPLIED" and ex_adm_dt and ex_cust_dt and (ex_now - ex_adm_dt).total_seconds() >= 300 and (ex_now - ex_cust_dt).total_seconds() <= 82800:
                        upsert_conversation({
                            "psid": psid,
                            "status": "WAITING_REPLY",
                            "next_followup_at": existing.get("next_followup_at") or utc_now_iso(),
                        })
                        continue
                    elif ex_st != "OPEN":
                        continue

                new_customer_msg = False
                new_human_admin_msg = False
                last_bill_at = None
                ad_click_after_bill = False
                new_comment_bot_msg = None
                last_cust_at = None
                last_admin_at = None
                last_human_admin_at = None
                last_real_role = "customer"
                prev_raw_text = ""
                last_ad_click_dt = None
                _db_bot_msgs = [m for m in get_messages(psid, limit=40) if m.get("sender_role") == "bot"]
                bot_mids = {(m.get("msg_id") or m.get("mid")) for m in _db_bot_msgs}
                bot_texts = {(m.get("text") or "").strip() for m in _db_bot_msgs if (m.get("text") or "").strip()}

                for m in raw_msgs:
                    mid = m.get("id")
                    from_id = (m.get("from") or {}).get("id")
                    text = m.get("message") or ""
                    is_sys_order_event = any(mk in text for mk in SYSTEM_ORDER_MARKERS)
                    role = "admin" if (from_id == meta_client.page_id or is_sys_order_event) else "customer"
                    atts = (m.get("attachments") or {}).get("data", [])
                    if not text and atts and role == "customer":
                        first_att = atts[0]
                        img_data = first_att.get("image_data") or {}
                        img_url = img_data.get("url") or ""
                        w = int(img_data.get("width") or 0)
                        h = int(img_data.get("height") or 0)
                        mime = (first_att.get("mime_type") or "").lower()
                        is_small_emoji = (0 < w <= 160 and 0 < h <= 160 and "png" in mime) or any(k in img_url for k in ("t39.1997-6", "851557", "emoji"))
                        is_sticker = is_small_emoji or ("sticker" in mime) or ("webp" in mime and not first_att.get("name"))
                        text = "[STICKER]" if is_sticker else f"[IMAGE:{img_url}]"
                    elif not text and atts and role == "admin":
                        text = "[ADMIN_SENT_IMAGE]"
                    created_at = m.get("created_time") or utc_now_iso()

                    if any(mk in text for mk in ADMIN_BILL_MARKERS):
                        last_bill_at = created_at
                        ad_click_after_bill = False
                    elif "ตอบกลับโฆษณา" in text and last_bill_at is not None:
                        ad_click_after_bill = True

                    inserted = save_message(mid, psid, role, text, created_at)
                    is_auto_comment_msg = (not _is_bot_style_msg(text)) and (
                        "คุณลูกค้าแจ้งรอบเอว" in text
                        or text.strip().startswith(('"', '“'))
                        or "สวัสดีค่า เห็นพี่เม้นมา" in text
                        or "กำลังตอบกลับความคิดเห็น" in text
                    )
                    cur_m_dt = parse_iso_dt(created_at)
                    if "ตอบกลับโฆษณา" in text and cur_m_dt:
                        last_ad_click_dt = cur_m_dt
                    within_ad_burst = bool(role == "admin" and last_ad_click_dt and cur_m_dt and 0 <= (cur_m_dt - last_ad_click_dt).total_seconds() <= 10)
                    is_auto_ad_greeting = within_ad_burst or is_auto_ad_greeting_text(text, prev_raw_text)
                    is_bot_sent = (mid in bot_mids) or (text.strip() in bot_texts) or _is_bot_style_msg(text)
                    if text != "[ADMIN_SENT_IMAGE]":
                        prev_raw_text = text

                    if role == "customer":
                        last_cust_at = created_at
                        last_real_role = "customer"
                    else:
                        last_admin_at = created_at
                        if is_bot_sent:
                            last_real_role = "bot"
                        elif not is_auto_ad_greeting and not is_auto_comment_msg:
                            last_real_role = "admin"

                    if role == "admin" and not is_sys_order_event and not is_auto_ad_greeting and not is_auto_comment_msg and not is_bot_sent:
                        last_human_admin_at = created_at
                    if inserted and role == "customer":
                        new_customer_msg = True
                    elif inserted and role == "admin" and is_auto_comment_msg:
                        if not any(p in text for p in ("1,290", "990", "2,400", "หน้าร้านของเรา", "ขอบพระคุณมากๆ")):
                            new_comment_bot_msg = (mid, text, created_at)
                    elif inserted and role == "admin" and not is_sys_order_event and not is_auto_ad_greeting and not is_bot_sent:
                        new_human_admin_msg = True

                last_role = last_real_role
                matched_ad = None
                recent_texts_newest = [
                    (rm.get("message") or "")
                    for rm in reversed(raw_msgs)
                    if rm.get("message") and not _is_bot_style_msg(rm.get("message") or "")
                ]
                db_msgs_cache: Optional[List[Dict[str, Any]]] = None
                if len(recent_texts_newest) < 20:
                    db_msgs_cache = get_messages(psid, limit=25)
                    extra_db = [
                        (dm.get("text") or "")
                        for dm in reversed(db_msgs_cache)
                        if dm.get("text") and not _is_bot_style_msg(dm.get("text") or "") and (dm.get("text") or "") not in recent_texts_newest
                    ]
                    recent_texts_newest.extend(extra_db)
                # 1. Direct Meta Reel / Post / Photo ID lookup in latest ad/comment messages
                for msg_txt in recent_texts_newest:
                    m_story = re.search(r"(?:reel|posts|videos|fbid=|story_fbid=)[/?=]?(\d{8,})", msg_txt)
                    if not m_story:
                        continue
                    oid = m_story.group(1)
                    for ad_row in ad_rows:
                        if oid in (ad_row.get("creative_summary") or ""):
                            matched_ad = ad_row
                            break
                    if not matched_ad:
                        if oid not in _POST_CAPTION_CACHE:
                            _POST_CAPTION_CACHE[oid] = (await asyncio.to_thread(meta_client.fetch_post_message, oid)) or ""
                        post_cap = _POST_CAPTION_CACHE[oid]
                        if post_cap:
                            p_branch = detect_branch(post_cap)
                            if p_branch != "ONLINE":
                                matched_ad = {
                                    "ad_id": f"post_{oid}",
                                    "ad_name": f"Post/Reel {oid} ({p_branch})",
                                    "campaign_name": f"POST_BRANCH:{p_branch}",
                                    "branch": p_branch,
                                }
                    if matched_ad:
                        break
                # 2. Whitespace-normalized caption snippet lookup across recent messages (scanning 0..24, 24..52, 52..80, 80..108)
                if not matched_ad:
                    thread_blob = " ".join(" ".join(recent_texts_newest).split()).lower()
                    for msg_txt in recent_texts_newest:
                        low_msg = " ".join(msg_txt.split()).lower()
                        for ad_row in ad_rows:
                            csum = " ".join((ad_row.get("creative_summary") or "").split()).lower()
                            body_full = csum.split("—", 1)[-1].strip() if "—" in csum else ""
                            if len(body_full) < 12:
                                continue
                            chunks = [body_full[pos : pos + 24].strip() for pos in (0, 24, 52, 80) if len(body_full[pos:].strip()) >= 14]
                            if any(ch in low_msg or ch in thread_blob for ch in chunks):
                                matched_ad = ad_row
                                break
                        if matched_ad:
                            break

                eff_ad_name = (matched_ad or {}).get("ad_name") or (existing or {}).get("ad_name")
                eff_camp_name = (matched_ad or {}).get("campaign_name") or (existing or {}).get("campaign_name")
                eff_branch = (matched_ad or {}).get("branch") if (matched_ad or {}).get("branch") in ("KKC", "KORAT", "UDN") else None
                if not eff_branch:
                    ad_pin = next((t for t in recent_texts_newest if _dominant_ad_branch(t)), "")
                    cust_recent = " ".join((rm.get("message") or "") for rm in raw_msgs if (rm.get("from") or {}).get("id") != meta_client.page_id)
                    eff_branch = detect_branch(
                        " ".join(recent_texts_newest[:6]),
                        eff_ad_name or "",
                        eff_camp_name or "",
                        cust_text=cust_recent,
                        latest_ad_text=ad_pin,
                    )
                upsert_data: Dict[str, Any] = {
                    "psid": psid,
                    "conv_id": c.get("id"),
                    "customer_name": cust_name,
                    "branch": eff_branch or (existing or {}).get("branch") or "ONLINE",
                    "ad_id": (matched_ad or {}).get("ad_id") or (existing or {}).get("ad_id"),
                    "ad_name": eff_ad_name,
                    "campaign_name": eff_camp_name,
                    "last_customer_msg_at": last_cust_at,
                    "last_admin_msg_at": last_admin_at,
                    "last_msg_id": raw_msgs[-1].get("id"),
                }
                # Mark OPEN for instant reply only for recent messages created after (or within 2m of) bot boot
                now_utc = datetime.now(timezone.utc)
                cust_dt = parse_iso_dt(last_cust_at)
                last_bot_dt = parse_iso_dt((existing or {}).get("last_bot_msg_at"))
                cust_age_sec = (now_utc - cust_dt).total_seconds() if cust_dt else 999999
                is_recent_msg = bool(cust_dt and cust_age_sec <= 14400)
                # Allow answering unanswered messages from up to 4h ago even across Render restarts
                is_after_boot = bool(cust_dt and (cust_dt >= (BOT_STARTED_AT - timedelta(seconds=120)) or cust_age_sec <= 14400))
                admin_dt = parse_iso_dt(last_human_admin_at)
                admin_within_23h = bool(admin_dt and (now_utc - admin_dt).total_seconds() <= 82800)
                admin_active_recent = bool(admin_dt and (now_utc - admin_dt).total_seconds() <= 300)
                # INSTANT REPLY (0s delay — faster than human admin!): answer EVERY new customer message immediately via AI + Self-Gatekeeper!
                bot_needs_reply = bool(
                    last_role == "customer"
                    and cust_dt
                    and (not last_bot_dt or cust_dt > last_bot_dt)
                    and (new_customer_msg or cust_age_sec <= 1800)
                )
                bill_dt = parse_iso_dt(last_bill_at)
                admin_billed_active = bool(bill_dt and (now_utc - bill_dt).total_seconds() <= 82800 and not ad_click_after_bill)
                recover_unanswered = bool(
                    bot_needs_reply
                    and (not existing or existing.get("status") not in ("BLACKLISTED", "CLOSED_GRACEFULLY", "HANDOFF", "HANDOFF_ALERTED", "HANDOFF_CRITICAL"))
                )
                if admin_billed_active and not new_customer_msg:
                    upsert_data["status"] = "WON"
                    upsert_data["next_followup_at"] = None
                elif admin_active_recent and last_role == "admin":
                    if not (existing and existing.get("status") in ("WON", "BLACKLISTED", "CLOSED_GRACEFULLY", "HANDOFF")):
                        upsert_data["status"] = "ADMIN_REPLIED"
                        upsert_data["next_followup_at"] = None
                elif last_role == "customer" and (new_customer_msg or recover_unanswered) and (not existing or existing.get("status") != "BLACKLISTED"):
                    if admin_billed_active:
                        upsert_data["status"] = "WON"
                        upsert_data["next_followup_at"] = None
                    else:
                        upsert_data["status"] = "OPEN" if (is_recent_msg and is_after_boot) else "SYNCED_OLD"
                        upsert_data["followup_stage"] = 0
                        upsert_data["next_followup_at"] = None
                elif last_role == "admin" and (not existing or new_human_admin_msg or existing.get("status") in ("OPEN", "ADMIN_REPLIED", "HANDOFF", "HANDOFF_ALERTED", "HANDOFF_CRITICAL")):
                    if not (existing and existing.get("status") in ("WON", "BLACKLISTED", "CLOSED_GRACEFULLY")):
                        admin_idle_sec = (now_utc - admin_dt).total_seconds() if admin_dt else 999999
                        if (not admin_billed_active) and admin_idle_sec >= 300 and cust_dt and cust_age_sec <= 82800:
                            upsert_data["status"] = "WAITING_REPLY"
                            upsert_data["next_followup_at"] = (existing or {}).get("next_followup_at") or utc_now_iso()
                        else:
                            upsert_data["status"] = "ADMIN_REPLIED"
                            upsert_data["next_followup_at"] = None
                elif last_role == "bot" and (not existing or existing.get("status") == "OPEN" or not (existing.get("next_followup_at"))):
                    # Survive Render ephemeral DB restarts: re-arm 8-Step Follow-up for unclosed bot-replied chats inside 23h window!
                    if (not admin_billed_active) and cust_dt and cust_age_sec <= 82800 and (not existing or existing.get("status") not in ("WON", "BLACKLISTED", "CLOSED_GRACEFULLY", "HANDOFF", "HANDOFF_ALERTED", "HANDOFF_CRITICAL")):
                        upsert_data["status"] = "WAITING_REPLY"
                        upsert_data["next_followup_at"] = _compute_next_followup_iso(int((existing or {}).get("followup_stage") or 0))

                upsert_conversation(upsert_data)
                asyncio.create_task(asyncio.to_thread(_check_fraud_and_deletions, psid, cust_name, upsert_data["branch"], raw_msgs))
                if not admin_billed_active and cust_dt and cust_age_sec <= 43200:
                    asyncio.create_task(
                        asyncio.to_thread(
                            _maybe_auto_draft_order,
                            psid,
                            cust_name,
                            upsert_data["branch"],
                            upsert_data.get("ad_name") or "",
                        )
                    )

                # Fire AI instant reply FIRST (non-blocking) on EVERY customer message — never yields to human admin!
                is_turn_locked = bool(_psid_locks.get(psid) and _psid_locks[psid].locked())
                if auto_pilot and bot_needs_reply and is_recent_msg and is_after_boot and not is_turn_locked:
                    conv_now = get_conversation(psid)
                    if conv_now and (conv_now.get("status") == "OPEN" or (conv_now.get("status") == "WON" and new_customer_msg)):
                        asyncio.create_task(process_customer_turn(psid, trigger_type="INSTANT_REPLY"))
                elif auto_pilot and last_role == "admin" and new_comment_bot_msg and not is_turn_locked:
                    cb_mid, cb_text, cb_at = new_comment_bot_msg
                    cb_dt = parse_iso_dt(cb_at)
                    if cb_dt and (datetime.now(timezone.utc) - cb_dt).total_seconds() <= 900:
                        quoted = cb_text.splitlines()[0].strip(' "“”') or cb_text[:120]
                        cb_quote_at = (cb_dt + timedelta(seconds=1)).isoformat()
                        save_message(f"cb_quote_{cb_mid}", psid, "customer", quoted, cb_quote_at)
                        upsert_conversation({"psid": psid, "status": "OPEN", "followup_stage": 0})
                        asyncio.create_task(process_customer_turn(psid, trigger_type="COMMENT_BOT_FOLLOWUP"))

                if (
                    new_customer_msg
                    and last_role == "customer"
                    and is_recent_msg
                    and is_after_boot
                    and (not existing or existing.get("status") != "BLACKLISTED")
                ):
                    latest_saved = get_messages(psid, limit=5)
                    latest_saved_txt = (latest_saved[-1].get("text") or "").strip() if latest_saved else ""
                    is_urgent_cust = any(k in latest_saved_txt for k in ("ยกเลิก", "เปลี่ยน", "ผิด", "ไม่ครบ", "ตาม", "คืน", "ตำหนิ"))
                    if is_urgent_cust or not _is_closing_or_no_reply_needed(latest_saved_txt, latest_saved):
                        last_c_txt = next(
                            ((rm.get("message") or "").strip() for rm in reversed(raw_msgs) if (rm.get("from") or {}).get("id") != meta_client.page_id and (rm.get("message") or "").strip()),
                            "[ส่งรูปภาพ]",
                        )
                        asyncio.create_task(asyncio.to_thread(
                            notify_admins_boss_mode,
                            upsert_data["branch"],
                            cust_name,
                            psid,
                            "NEW_CUSTOMER_MSG",
                            last_c_txt,
                            "ลูกค้าทักแชทเข้ามา",
                            "NEW_CONV" if not existing else "EXISTING_CONV",
                            eff_ad_name or "",
                            0,
                        ))

            _bkk_hr = datetime.now(BKK_TZ).hour
            if 7 <= _bkk_hr < 20:
                await asyncio.sleep(2.0)
            elif 20 <= _bkk_hr <= 23:
                await asyncio.sleep(8.0)
            else:
                await asyncio.sleep(25.0)
        except Exception as e:
            print(f"[PollerLoop] Error: {e}")
            await asyncio.sleep(30)


BKK_TZ = timezone(timedelta(hours=7))
os.environ.setdefault("TZ", "Asia/Bangkok")
if hasattr(time, "tzset"):
    time.tzset()

def _is_unbilled_sale(psid: str, messages: List[Dict[str, Any]]) -> bool:
    """Detect if a sale happened in chat (slip/phone+address/admin confirmation) without an order recorded yet."""
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM orders WHERE psid = ? LIMIT 1", (psid,)).fetchone():
            return False
    cust_joined = " ".join((m.get("text") or "") for m in messages if m.get("sender_role") == "customer")
    admin_joined = " ".join((m.get("text") or "") for m in messages if m.get("sender_role") in ("admin", "bot"))
    if any(k in admin_joined for k in ("สรุปออเดอร์การสั่งซื้อ", "เปิดบิลแล้ว", "รับยอด", "ทำเครื่องหมายคำสั่งซื้อ")):
        return False
    has_cust_buy = any(k in cust_joined for k in ("โอนแล้ว", "ส่งสลิป"))
    has_phone_addr = bool(re.search(r"0[689]\d[\s\-]?\d{3}[\s\-]?\d{4}", cust_joined)) and any(
        k in cust_joined for k in ("บ้านเลขที่", "ต.", "ตำบล", "อ.", "อำเภอ", "จ.", "จังหวัด", "ซอย", "ถนน")
    )
    has_admin_confirm = any(k in admin_joined for k in ("รับออเดอร์", "จัดส่งให้", "ส่งของให้", "ยอดโอนเรียบร้อย", "ขอบคุณที่อุดหนุน"))
    return has_cust_buy or has_phone_addr or has_admin_confirm


BOT_STARTED_AT = datetime.now(BKK_TZ)


async def followup_loop() -> None:
    """24/7 Slow-Reply Follow-up Daemon: sends 3-Enter follow-up when customer replies slowly."""
    await asyncio.sleep(10)
    while True:
        try:
            if get_bool_setting("auto_pilot_enabled", False):
                now_dt = datetime.now(timezone.utc)
                with get_conn() as conn:
                    rows = conn.execute(
                        "SELECT psid, next_followup_at, last_customer_msg_at FROM conversations WHERE status IN ('WAITING_REPLY') AND next_followup_at IS NOT NULL"
                    ).fetchall()
                    # Also auto-arm 8-step follow-up for ALL unclosed ADMIN_REPLIED / SYNCED_OLD chats idle >=5 min inside 23h window
                    idle_admin_rows = conn.execute(
                        "SELECT psid, last_customer_msg_at, last_admin_msg_at, followup_stage FROM conversations WHERE status IN ('ADMIN_REPLIED', 'SYNCED_OLD') AND last_customer_msg_at IS NOT NULL"
                    ).fetchall()
                    sla_rows = conn.execute(
                        "SELECT psid, customer_name, branch, ad_name, status, last_customer_msg_at FROM conversations WHERE status IN ('HANDOFF', 'HANDOFF_ALERTED', 'OPEN') AND last_customer_msg_at IS NOT NULL"
                    ).fetchall()
                    unbilled_rows = conn.execute(
                        "SELECT psid, customer_name, branch, ad_name, last_customer_msg_at FROM conversations WHERE status IN ('ADMIN_REPLIED', 'WAITING_REPLY', 'HANDOFF', 'HANDOFF_ALERTED', 'HANDOFF_CRITICAL') AND last_customer_msg_at IS NOT NULL"
                    ).fetchall()
                for iar in idle_admin_rows:
                    lc_d = parse_iso_dt(iar["last_customer_msg_at"])
                    la_d = parse_iso_dt(iar["last_admin_msg_at"])
                    if lc_d and (now_dt - lc_d).total_seconds() <= 82800 and (not la_d or (now_dt - la_d).total_seconds() >= 300):
                        upsert_conversation({"psid": iar["psid"], "status": "WAITING_REPLY", "next_followup_at": utc_now_iso()})
                for ur in unbilled_rows:
                    u_dt = parse_iso_dt(ur["last_customer_msg_at"])
                    if not u_dt or u_dt < BOT_STARTED_AT:
                        continue
                    if 180 <= (now_dt - u_dt).total_seconds() <= 86400:
                        u_msgs = get_messages(ur["psid"], limit=10)
                        if _is_unbilled_sale(ur["psid"], u_msgs):
                            last_txt = next((m.get("text", "") for m in reversed(u_msgs) if m.get("sender_role") == "customer"), "")
                            await asyncio.to_thread(
                                notify_admins_boss_mode,
                                ur["branch"] or "ONLINE",
                                ur["customer_name"] or "ลูกค้า",
                                ur["psid"],
                                "UNBILLED_SALE_ALERT",
                                last_txt,
                                "ขายได้แล้วแต่ยังไม่เปิดบิล",
                                "",
                                ur["ad_name"] or "",
                                0,
                            )
                bkk_now = datetime.now(BKK_TZ)
                # Active auto-follow/broadcast window: 06:00–22:00 BKK (after 22:00 only reply/follow if customer is actively chatting <= 30m)
                is_late_night = (bkk_now.hour >= 22) or (bkk_now.hour < 6)
                for r in rows:
                    due_dt = parse_iso_dt(r["next_followup_at"])
                    if due_dt and due_dt <= now_dt:
                        if is_late_night:
                            # Context-aware late-night rule: if customer is actively chatting (<= 30m ago), keep replying;
                            # if customer has been silent > 30m at night, wait until morning so we never wake sleeping customers!
                            lc_dt = parse_iso_dt(r["last_customer_msg_at"])
                            if not lc_dt or (now_dt - lc_dt).total_seconds() > 1800:
                                continue
                        await process_customer_turn(r["psid"], trigger_type="FOLLOWUP")
                        await asyncio.sleep(1.2)
                if get_bool_setting("sla_nag_enabled", True):
                    for sr in sla_rows:
                        cust_dt = parse_iso_dt(sr["last_customer_msg_at"])
                        if not cust_dt or cust_dt < BOT_STARTED_AT:
                            continue
                        wait_sec = (now_dt - cust_dt).total_seconds()
                        min_wait = 180 if sr["status"] in ("OPEN", "ADMIN_REPLIED") else 120
                        if wait_sec > 1800:
                            # Never nag repeatedly beyond 30 minutes for the same message
                            upsert_conversation({"psid": sr["psid"], "status": "ADMIN_REPLIED"})
                            continue
                        if min_wait <= wait_sec <= 1800:
                            msgs = get_messages(sr["psid"], limit=5)
                            if msgs and msgs[-1].get("sender_role") == "customer":
                                last_sla_txt = (msgs[-1].get("text") or "").strip()
                                low_sla = last_sla_txt.lower()
                                has_real_q_or_order = (
                                    any(k in low_sla for k in ("?", "ไหม", "มั้ย", "รึเปล่า", "เท่าไหร่", "เท่าไร", "กี่", "ไหน", "อะไร", "ยังไง", "เปลี่ยน", "ตำหนิ", "ผิด", "โอน", "ปลายทาง", "ที่อยู่", "เลขบัญชี", "สลิป"))
                                    or bool(re.search(r"\b0[689]\d", low_sla))
                                )
                                # Stop SLA alerts if message is a closing/ending phrase OR waited > 5m without an active question/order cue
                                if _is_closing_or_no_reply_needed(last_sla_txt, msgs) or (wait_sec > 300 and not has_real_q_or_order and len(low_sla) <= 80):
                                    upsert_conversation({"psid": sr["psid"], "status": "ADMIN_REPLIED"})
                                    continue
                                if sr["status"] == "HANDOFF_CRITICAL":
                                    continue
                                wait_min = max(2, int(wait_sec // 60))
                                alert_type = "ADMIN_SLOW_SLA_CRITICAL" if wait_min >= 7 else "ADMIN_SLOW_SLA_1M"
                                await asyncio.to_thread(
                                    notify_admins_boss_mode,
                                    sr["branch"] or "ONLINE",
                                    sr["customer_name"] or "ลูกค้า",
                                    sr["psid"],
                                    alert_type,
                                    msgs[-1].get("text", ""),
                                    f"รอ {wait_min} นาที",
                                    "",
                                    sr["ad_name"] or "",
                                    wait_min,
                                )
                                new_st = "HANDOFF_CRITICAL" if wait_min >= 7 else "HANDOFF_ALERTED"
                                if sr["status"] != new_st:
                                    upsert_conversation({"psid": sr["psid"], "status": new_st})
            await asyncio.sleep(20)
        except Exception as e:
            print(f"[FollowupLoop] Error: {e}")
            await asyncio.sleep(20)


async def learner_loop() -> None:
    """Periodic background learner (every 6 hours)."""
    await asyncio.sleep(90)
    while True:
        try:
            await asyncio.to_thread(learn_from_page_chats, 80)
        except Exception as e:
            print(f"[LearnerLoop] Error: {e}")
        await asyncio.sleep(6 * 3600)


async def _run_midnight_self_upgrade() -> Dict[str, Any]:
    """00:00 BKK Autonomous Cloud Self-Postmortem & Self-Upgrade (runs 100% on Render even when Local PC is OFF)."""
    import json as _json
    import requests as _req
    from db import get_messages, upsert_learned_pattern

    convs = list_conversations(limit=120)
    admin_fix_samples, win_samples = [], []
    for c in convs:
        psid = c["psid"]
        msgs = get_messages(psid, limit=18)
        if not msgs:
            continue
        joined = " | ".join(f"{'ลูกค้า' if m.get('sender_role')=='customer' else 'เพจ'}:{(m.get('text') or '')[:100]}" for m in msgs[-10:])
        if any(k in joined for k in ("ขออภัยค่ะ AI", "ขอโทษค่ะ AI", "บอทตอบผิด", "AI ตอบ")):
            if len(admin_fix_samples) < 8:
                admin_fix_samples.append(f"[{c.get('customer_name')}] {joined[:360]}")
        elif c.get("status") == "WON" and any(k in joined for k in ("2 ตัว", "2ตัว", "2,400", "2400", "2,100", "2,200", "2,300")):
            if len(win_samples) < 6:
                win_samples.append(f"[{c.get('customer_name')}] {joined[:360]}")

    keys = [k.strip() for k in (os.getenv("GEMINI_API_KEY", ""), os.getenv("GEMINI_API_KEY_2", ""), os.getenv("GEMINI_API_KEY_3", "")) if k and k.strip()]
    saved_rules: List[str] = []
    if keys and (admin_fix_samples or win_samples):
        prompt = (
            "คุณคือ AI Self-Upgrade Architect ของร้าน Jeans Around วิเคราะห์แชทจริงประจำวันนี้แล้วสรุปกฎปรับปรุงสมอง AI เป็น JSON เท่านั้น:\n"
            '{"rules": [{"pattern_type": "MISTAKE_FIX" หรือ "UPSELL_WIN", "trigger": "บริบทสั้นๆ", "rule_text": "กฎที่ AI ต้องทำตาม (สั้นคม)"}]}\n'
            "กฎเหล็ก Fact Data: ห้ามแต่งรหัส SKU ใหม่ ห้ามแต่งราคา/โปรใหม่ และห้ามแนะนำขายเสื้อ (เสื้อหมดสต็อก) เด็ดขาด! สรุปเฉพาะบทเรียนจริงสูงสุด 3 ข้อ:\n\n"
            f"แชทที่แอดมินต้องเข้าแก้ให้ AI ({len(admin_fix_samples)}):\n" + ("\n".join(admin_fix_samples) or "(ไม่มี)") + "\n\n"
            f"แชทที่ปิดอัพเซล 2 ตัวสำเร็จ ({len(win_samples)}):\n" + ("\n".join(win_samples) or "(ไม่มี)")
        )
        payload = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json", "maxOutputTokens": 450}}
        models_try = [m for m in dict.fromkeys([os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]) if m]
        done_llm = False
        for model in models_try:
            if done_llm:
                break
            for api_key in keys:
                try:
                    r = await asyncio.to_thread(
                        _req.post,
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        params={"key": api_key},
                        json=payload,
                        timeout=15,
                    )
                    if r.status_code != 200:
                        continue
                    raw = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text") or ""
                    parsed = _json.loads(raw)
                    for item in (parsed.get("rules") or [])[:3]:
                        rt = str(item.get("rule_text") or "").strip()
                        trig = str(item.get("trigger") or "auto_midnight").strip()[:60]
                        pt = str(item.get("pattern_type") or "MISTAKE_FIX").strip()[:30]
                        if rt and "เสื้อ" not in rt:
                            upsert_learned_pattern(pt, trig, rt, 1)
                            saved_rules.append(f"[{pt}] {rt[:120]}")
                    done_llm = True
                    break
                except Exception:
                    continue

    # OWNER-ONLY privacy lock: 00:00 AI Self-Upgrade summary goes ONLY to Owner DM (never staff group!)
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    owner_cid = (get_settings().get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()
    if tok and owner_cid:
        summary_txt = (
            f"🧠 <b>[00:00 AI Self-Upgrade Report]</b>\n"
            f"• ตรวจแชทจริง: {len(convs)} แชท | พบแอดมินแก้ AI: {len(admin_fix_samples)} | ปิดคู่ 2 ตัว: {len(win_samples)}\n"
            + ("• <b>อัปเกรดกฎเข้าสมอง AI แล้ว:</b>\n" + "\n".join(f"  - {x}" for x in saved_rules) if saved_rules else "• วันนี้ไม่พบแผลใหม่ที่ต้องเพิ่มกฎ (ระบบปกติ)")
        )
        try:
            await asyncio.to_thread(
                _req.post,
                f"https://api.telegram.org/bot{tok}/sendMessage",
                json={"chat_id": owner_cid, "text": summary_txt, "parse_mode": "HTML"},
                timeout=10,
            )
        except Exception:
            pass
    return {"ok": True, "admin_fixes": len(admin_fix_samples), "upsell_wins": len(win_samples), "saved_rules": saved_rules}


async def self_grill_loop() -> None:
    """Self-audit + 00:00 BKK Midnight Autonomous Self-Upgrade loop (runs 24/7 on Render cloud)."""
    from db import get_messages
    await asyncio.sleep(20)
    while True:
        try:
            now_dt = datetime.now(BKK_TZ)
            # Trigger 00:00 BKK Midnight Self-Postmortem & Self-Upgrade once per day automatically on Render!
            today_key = now_dt.strftime("%Y-%m-%d")
            if now_dt.hour == 0 and get_settings().get("last_midnight_upgrade_date") != today_key:
                update_setting("last_midnight_upgrade_date", today_key)
                await _run_midnight_self_upgrade()

            convs = list_conversations(limit=100)
            for c in convs:
                psid = c["psid"]
                status = c.get("status")
                if status == "WON":
                    record_self_audit(psid, "WIN", f"Closed order for {c.get('customer_name')}")
                    continue
                if status == "BLACKLISTED":
                    record_self_audit(psid, "BLOCKED_SAFE", f"Auto-stopped safely: {c.get('blacklist_reason')}")
                    continue

                msgs = get_messages(psid, limit=30)
                if not msgs:
                    continue
                last_m = msgs[-1]
                if not last_m.get("is_from_page"):
                    last_txt = (last_m.get("text") or "").lower()
                    last_dt = parse_iso_dt(last_m.get("created_at"))
                    if last_dt and (now_dt - last_dt).total_seconds() >= 900:
                        record_self_audit(psid, "RISK_UNANSWERED", f"Waiting >15m: {last_txt[:60]}")
                    if any(k in last_txt for k in ["ตัดปลายขา", "ตัดขา", "ยาวเกิน", "ส่งคืน", "คืนเงิน"]):
                        record_self_audit(psid, "RISK_LOST_SALE", f"Length/return concern: {last_txt[:60]}")

                bot_prefixes = [
                    (m.get("text") or "").strip()[:30]
                    for m in msgs
                    if m.get("is_from_page") and len((m.get("text") or "").strip()) >= 30
                ]
                if len(bot_prefixes) != len(set(bot_prefixes)):
                    record_self_audit(psid, "WARN_REPEAT", f"Duplicate bot prefix detected in {c.get('customer_name')}")
        except Exception as e:
            print(f"[SelfGrillLoop] Error: {e}")
        await asyncio.sleep(1800)


async def keepalive_loop() -> None:
    """Mutual keepalive ping every 8 min to prevent Render Free idle sleep."""
    import requests as _req
    await asyncio.sleep(45)
    self_url = os.getenv("RENDER_EXTERNAL_URL", "https://jeans-around-ai-chatbot.onrender.com")
    while True:
        for url in (f"{self_url}/api/health", "https://jeans-finance-os-gma9.onrender.com/api/health"):
            try:
                await asyncio.to_thread(_req.get, url, timeout=15)
            except Exception:
                pass
        await asyncio.sleep(480)


async def ads_monitor_loop() -> None:
    """24/7 Meta Ads Spend Watchdog + Daily 20:00 BKK Cloud MyOrder Cross-Audit (runs even when local PC is OFF)."""
    await asyncio.sleep(30)
    last_audit_date = ""
    while True:
        try:
            rst = await asyncio.to_thread(check_and_reset_spend_cap_0800)
            if not rst.get("skipped"):
                print(f"[AdsMonitor] 07:00 Spend Cap Reset: {rst}")
            _b = datetime.now(BKK_TZ)
            _st = get_settings()
            _td = _b.strftime("%Y-%m-%d")
            if _b.hour == 9 and _b.minute < 10 and _st.get("watchdog_reset_alert") != _td and not (_st.get("last_spend_cap_money_date") == _td and _st.get("last_campaign_kick_date") == _td):
                update_setting("watchdog_reset_alert", _td)
                from ads_monitor import _notify_ads_paused
                _notify_ads_paused("🚨 <b>[Watchdog 09:00]</b> Auto Reset ลิมิตแอด/รีสตาร์ตแคมเปญ ยังไม่สำเร็จเช้านี้ — ปลดลิมิตด้วยมือใน Ads Manager ด่วน!")
            try:
                from movement_watch import run_movement_watch
                await asyncio.to_thread(run_movement_watch)
                try:
                    from stock_3way_audit import check_stock_3way_realtime
                    await asyncio.to_thread(check_stock_3way_realtime)
                except Exception:
                    pass
            except Exception as _mw:
                print(f"[MovementWatch] {_mw}")
            dry_run = get_bool_setting("dry_run_mode", False) or (not get_bool_setting("ads_auto_cut_enabled", True))
            res = await asyncio.to_thread(run_ads_monitor_cycle, dry_run)
            if res.get("paused_count"):
                print(f"[AdsMonitor] Paused {res['paused_count']} adsets: {[p['adset_id'] for p in res['paused']]}")
            # Autonomous 24/7 CFO & Audit Officer (12:00 / 18:00 / 22:30 TG Brief + 6h Cloud Backup + 2h 3-page MyOrder Sweep)
            try:
                from autonomous_cfo_agent import check_and_run_autonomous_schedules
                cfo_res = await asyncio.to_thread(check_and_run_autonomous_schedules)
                if cfo_res.get("actions"):
                    print(f"[AutonomousCFO] Executed: {cfo_res['actions']}")
            except Exception as _cfo_e:
                print(f"[AutonomousCFO] Error: {_cfo_e}")
        except Exception as e:
            print(f"[AdsMonitor] Error: {e}")
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    meta_client.reload_env()
    t1 = asyncio.create_task(poller_loop())
    t2 = asyncio.create_task(followup_loop())
    t3 = asyncio.create_task(learner_loop())
    t4 = asyncio.create_task(self_grill_loop())
    t5 = asyncio.create_task(keepalive_loop())
    t6 = asyncio.create_task(ads_monitor_loop())
    if os.path.isdir("/opt/render/project/src") and os.getenv("TELEGRAM_BOT_TOKEN"):
        async def _auto_reg_tg_wh():
            try:
                await asyncio.sleep(5)
                await api_register_telegram_webhook()
            except Exception:
                pass
        asyncio.create_task(_auto_reg_tg_wh())
    yield
    t1.cancel()
    t2.cancel()
    t3.cancel()
    t4.cancel()
    t5.cancel()
    t6.cancel()


app = FastAPI(title="Jeans Around 24/7 AI Sales Chatbot", lifespan=lifespan)

static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(static_dir, "index.html"))


@app.get("/api/health")
async def health():
    from brain_3enter import LAST_LLM_STATUS, get_gemini_api_keys
    keys_loaded = get_gemini_api_keys(get_settings())
    return {
        "status": "ok",
        "time": utc_now_iso(),
        "page_id": meta_client.page_id,
        "gemini_key_count": len(keys_loaded),
        "llm_status": LAST_LLM_STATUS,
    }


# ---------------- META MESSENGER WEBHOOK ---------------- #

@app.get("/webhook")
async def verify_webhook(
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
):
    verify_token = os.getenv("FB_VERIFY_TOKEN", "jeans_around_webhook_2026")
    if hub_mode == "subscribe" and hub_verify_token == verify_token:
        return Response(content=hub_challenge or "", media_type="text/plain")
    raise HTTPException(status_code=403, detail="Invalid verify token")


@app.post("/webhook")
async def receive_webhook(request: Request):
    body = await request.json()
    if body.get("object") != "page":
        return {"status": "ignored"}

    for entry in body.get("entry", []):
        for event in entry.get("messaging", []):
            sender_id = (event.get("sender") or {}).get("id")
            if not sender_id or sender_id == meta_client.page_id:
                continue

            msg = event.get("message") or {}
            if msg.get("is_echo"):
                continue

            referral = event.get("referral") or msg.get("referral") or (event.get("postback") or {}).get("referral") or {}
            ads_ctx = referral.get("ads_context_data") or {}
            ad_id = referral.get("ad_id")
            mid = msg.get("mid") or f"wh_{sender_id}_{utc_now_iso()}"
            text = msg.get("text") or ""
            created_at = utc_now_iso()

            if ad_id or ads_ctx:
                ads = list_ad_knowledge()
                matched = next((a for a in ads if a.get("ad_id") == ad_id), None) if ad_id else None
                wh_ad_name = matched.get("ad_name") if matched else ads_ctx.get("ad_title")
                wh_camp = matched.get("campaign_name") if matched else None
                wh_branch = matched.get("branch") if matched else None
                if not matched and ad_id:
                    ad_obj = await asyncio.to_thread(meta_client.fetch_ad_by_id, ad_id)
                    if ad_obj:
                        from grill_engine import detect_branch as _det_wh_branch
                        wh_ad_name = ad_obj.get("name") or wh_ad_name
                        wh_camp = (ad_obj.get("campaign") or {}).get("name")
                        cr = ad_obj.get("creative") or {}
                        wh_branch = _det_wh_branch(cr.get("body") or cr.get("title") or "", wh_ad_name or "", wh_camp or "")
                if (not wh_branch or wh_branch == "ONLINE") and (ads_ctx.get("ad_title") or ads_ctx.get("post_id")):
                    from grill_engine import detect_branch as _det_wh_branch
                    post_cap = await asyncio.to_thread(meta_client.fetch_post_message, ads_ctx.get("post_id") or "")
                    wh_branch = _det_wh_branch(f"{ads_ctx.get('ad_title') or ''} {post_cap}", wh_ad_name or "", wh_camp or "")
                upsert_conversation(
                    {
                        "psid": sender_id,
                        "ad_id": ad_id,
                        "ad_name": wh_ad_name,
                        "campaign_name": wh_camp,
                        "branch": wh_branch,
                    }
                )

            if text:
                if any(mk in text for mk in SYSTEM_ORDER_MARKERS) or any(mk in text for mk in ADMIN_BILL_MARKERS):
                    save_message(mid, sender_id, "admin", text, created_at)
                    upsert_conversation(
                        {
                            "psid": sender_id,
                            "status": "WON",
                            "last_admin_msg_at": created_at,
                            "followup_stage": 0,
                            "next_followup_at": None,
                        }
                    )
                    continue
                save_message(mid, sender_id, "customer", text, created_at)
                existing_wh = get_conversation(sender_id)
                if existing_wh and existing_wh.get("status") == "WON":
                    upsert_conversation({"psid": sender_id, "last_customer_msg_at": created_at})
                    continue
                upsert_conversation(
                    {
                        "psid": sender_id,
                        "status": "OPEN",
                        "last_customer_msg_at": created_at,
                        "followup_stage": 0,
                        "next_followup_at": None,
                    }
                )
                if get_bool_setting("auto_pilot_enabled", False):
                    asyncio.create_task(process_customer_turn(sender_id, trigger_type="INSTANT_REPLY"))

    return {"status": "ok"}


# ---------------- DASHBOARD API ---------------- #

@app.get("/api/status")
async def api_status():
    from brain_3enter import get_gemini_api_keys
    settings = get_settings()
    convs = list_conversations(limit=500)
    ads = list_ad_knowledge()
    patterns = list_learned_patterns()
    return {
        "page_id": meta_client.page_id,
        "ad_account_id": meta_client.ad_account_id,
        "has_fb_token": bool(meta_client.get_page_token()),
        "has_gemini_key": bool(get_gemini_api_keys(settings)),
        "auto_pilot_enabled": get_bool_setting("auto_pilot_enabled", True),
        "dry_run_mode": get_bool_setting("dry_run_mode", False),
        "settings": settings,
        "stats": {
            "total_conversations": len(convs),
            "waiting_reply": sum(1 for c in convs if c.get("status") == "WAITING_REPLY"),
            "blacklisted": sum(1 for c in convs if c.get("status") == "BLACKLISTED"),
            "won_orders": sum(1 for c in convs if c.get("status") == "WON"),
            "ads_learned": len(ads),
            "patterns_learned": len(patterns),
        },
    }


class SettingsUpdate(BaseModel):
    auto_pilot_enabled: Optional[bool] = None
    dry_run_mode: Optional[bool] = None
    poll_interval_sec: Optional[int] = None
    followup_delays_min: Optional[str] = None
    max_auto_followups: Optional[int] = None
    gemini_model: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    TELEGRAM_ADMIN_MEW_ID: Optional[str] = None
    TELEGRAM_ADMIN_AM_ID: Optional[str] = None
    TELEGRAM_ADMIN_GIFT_ID: Optional[str] = None


@app.post("/api/settings")
async def api_update_settings(payload: SettingsUpdate):
    data = payload.model_dump(exclude_none=True)
    for k, v in data.items():
        if isinstance(v, bool):
            update_setting(k, "true" if v else "false")
        else:
            update_setting(k, str(v))
    return {"ok": True, "settings": get_settings()}


@app.get("/api/conversations")
async def api_conversations(limit: int = 80):
    return {"conversations": list_conversations(limit=limit)}


@app.get("/api/conversations/{psid}/messages")
async def api_conversation_messages(psid: str):
    return {"conversation": get_conversation(psid), "messages": get_messages(psid, limit=50)}


@app.post("/api/conversations/{psid}/blacklist")
async def api_toggle_blacklist(psid: str, blacklist: bool = True):
    upsert_conversation(
        {
            "psid": psid,
            "status": "BLACKLISTED" if blacklist else "OPEN",
            "blacklist_reason": "Manual dashboard mute" if blacklist else "",
            "next_followup_at": None,
        }
    )
    return {"ok": True}


@app.get("/api/grill-logs")
async def api_grill_logs(limit: int = 50):
    return {"logs": list_grill_logs(limit=limit)}


@app.get("/api/ad-knowledge")
async def api_ad_knowledge():
    return {"ads": list_ad_knowledge(), "patterns": list_learned_patterns()}


@app.get("/api/orders")
async def api_orders(limit: int = 50):
    return {"orders": list_orders(limit=limit)}


@app.get("/api/crm")
async def api_crm(limit: int = 80):
    return {"customers": list_customers_crm(limit=limit), "media": list_media_assets(limit=30), "audits": list_self_audits(limit=30)}


@app.get("/api/telegram/discover-admins")
async def api_discover_admins():
    import requests as req
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        return {"users": [], "error": "Missing TELEGRAM_BOT_TOKEN"}
    try:
        r = req.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=10).json()
        seen = {}
        for u in r.get("result", []):
            frm = (u.get("message") or {}).get("from") or {}
            uid = frm.get("id")
            if uid and str(uid) not in seen:
                seen[str(uid)] = {
                    "id": str(uid),
                    "name": f"{frm.get('first_name', '')} {frm.get('last_name', '')}".strip(),
                    "username": frm.get("username", ""),
                }
        return {"users": list(seen.values())}
    except Exception as e:
        return {"users": [], "error": str(e)}


@app.post("/api/learn-now")
async def api_learn_now(limit: int = 400, background: bool = True):
    if background:
        asyncio.create_task(asyncio.to_thread(learn_from_page_chats, limit))
        return {"ok": True, "status": "learning_started", "limit": limit}
    res = await asyncio.to_thread(learn_from_page_chats, limit)
    return {"ok": True, "result": res}


class SimulateRequest(BaseModel):
    customer_name: str = "คุณแอน"
    customer_message: str
    ad_name: str = ""
    campaign_name: str = ""
    is_followup: bool = False
    followup_stage: int = 0
    prior_admin_message: str = ""


@app.get("/api/ads-monitor")
async def api_ads_monitor(dry_run: bool = True):
    return await asyncio.to_thread(run_ads_monitor_cycle, dry_run)


@app.post("/api/simulate")
async def api_simulate(req: SimulateRequest):
    now = utc_now_iso()
    sim_msgs = [{"sender_role": "customer", "text": req.customer_message, "created_at": now}]
    if req.prior_admin_message.strip():
        sim_msgs.append({"sender_role": "admin", "text": req.prior_admin_message.strip(), "created_at": now})

    conv_meta = {
        "psid": "SIM_USER",
        "customer_name": req.customer_name,
        "ad_name": req.ad_name,
        "campaign_name": req.campaign_name,
        "status": "OPEN",
        "followup_stage": req.followup_stage,
    }
    grill = grill_conversation(
        psid="SIM_USER",
        customer_name=req.customer_name,
        messages=sim_msgs,
        conv_meta=conv_meta,
        is_followup=req.is_followup,
    )
    if grill["decision"] != "SEND":
        return {"grill": grill, "bubbles": []}

    bubbles = await asyncio.to_thread(
        generate_3enter_reply,
        req.customer_name,
        grill["branch"],
        grill["intent"],
        sim_msgs,
        grill["already_covered"],
        req.ad_name,
        req.campaign_name,
        req.is_followup,
        req.followup_stage,
    )
    return {"grill": grill, "bubbles": bubbles}


# ─── MOBILE EXECUTIVE DASHBOARD + LIVE PRODUCT CATALOG (100% REAL FACT DATA) ───
@app.get("/mobile")
async def mobile_dashboard_page():
    mobile_html = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "mobile.html")
    if os.path.exists(mobile_html):
        return FileResponse(mobile_html)
    raise HTTPException(status_code=404, detail="Mobile Dashboard not found")


# ─── 5-SECOND AI ORDER DRAFT APPROVER + TELEGRAM INLINE-BUTTON WEBHOOK ───
@app.get("/drafts")
@app.get("/draft/{order_id}")
async def order_draft_page(order_id: Optional[int] = None):
    draft_html = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "draft.html")
    if os.path.exists(draft_html):
        return FileResponse(draft_html)
    raise HTTPException(status_code=404, detail="Order Draft page not found")


@app.get("/api/orders/drafts")
async def api_list_order_drafts(limit: int = 40, status: Optional[str] = None):
    return {"drafts": list_order_drafts(limit=limit, status=status)}


@app.get("/api/orders/draft/{order_id}")
async def api_get_order_draft(order_id: int):
    row = get_order_by_id(order_id)
    if not row:
        raise HTTPException(status_code=404, detail="Draft not found")
    return row


@app.post("/api/orders/draft/{order_id}/approve")
async def api_approve_order_draft(order_id: int, request: Request):
    body = await request.json() if (await request.body()) else {}
    admin_name = (body.get("admin_name") or "miw").strip()
    approved_by = (body.get("approved_by") or admin_name or "web-admin").strip()
    also_chat = bool(body.get("also_send_customer_chat", False))
    res = await asyncio.to_thread(approve_order_draft, order_id, admin_name, approved_by, body, also_chat)
    return res


@app.post("/api/orders/draft/{order_id}/send-chat")
async def api_send_draft_to_customer_chat(order_id: int, request: Request):
    body = await request.json() if (await request.body()) else {}
    res = await asyncio.to_thread(send_order_summary_to_customer_chat, order_id, body)
    return res


@app.post("/api/orders/draft-from-upload")
async def api_create_draft_from_upload(request: Request):
    """Extract a complete shop order template from an uploaded/pasted screenshot (IG DM, address photo, transfer slip) or raw text."""
    body = await request.json()
    image_b64 = body.get("image_b64") or ""
    mime_type = body.get("mime_type") or "image/jpeg"
    raw_text = body.get("raw_text") or ""
    channel = (body.get("channel") or "IG").upper()
    if not image_b64 and not raw_text.strip():
        raise HTTPException(status_code=400, detail="กรุณาแนบรูปภาพหรือวางข้อความก่อนครับ")
    order = await asyncio.to_thread(extract_order_from_image_or_text, image_b64, mime_type, raw_text, channel)
    order["draft_status"] = "DRAFT"
    order["telegram_sent"] = False
    oid = save_order(order)
    order["id"] = oid
    if body.get("push_office"):
        await asyncio.to_thread(send_order_draft_to_office, order)
    return {"ok": True, "order_id": oid, "order": order}


@app.post("/api/orders/draft/{order_id}/cancel")
async def api_cancel_order_draft(order_id: int, request: Request):
    body = await request.json() if (await request.body()) else {}
    cancelled_by = (body.get("cancelled_by") or "web-admin").strip()
    res = await asyncio.to_thread(cancel_order_draft, order_id, cancelled_by)
    return res


_AUTO_DRAFT_SEEN: Dict[str, float] = {}
_ADDR_CUE_RE = re.compile(r"(?:บ้านเลขที่|เลขที่|หมู่|ม\.|ต\.|ตำบล|อ\.|อำเภอ|จ\.|จังหวัด|แขวง|เขต|ซอย|ถนน|รหัส|[1-9]\d{4})")
_PHONE_ANY_RE = re.compile(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}")


def _maybe_auto_draft_order(psid: str, customer_name: str, branch: str = "ONLINE", ad_name: str = "") -> Optional[int]:
    """Detect ANY chat (AI or human admin) where customer sent phone+address OR an address/slip photo -> push Draft Card to Office ลพบุรี AND send summary block into customer's FB chat."""
    now_ts = time.time()
    if now_ts - _AUTO_DRAFT_SEEN.get(psid, 0) < 180:
        return None
    _AUTO_DRAFT_SEEN[psid] = now_ts

    msgs = get_messages(psid, limit=30)
    if not msgs:
        return None

    bill_markers = ("สรุปออเดอร์การสั่งซื้อ", "เปิดบิลแล้ว", "ทำเครื่องหมายคำสั่งซื้อว่าจัดส่งแล้ว", "marked the order as dispatched")
    last_bill_idx = -1
    for i, m in enumerate(msgs):
        if any(mk in (m.get("text") or "") for mk in bill_markers):
            last_bill_idx = i
    active = msgs[last_bill_idx + 1 :] if last_bill_idx >= 0 else msgs
    # Only consider customer messages from the last 12 hours (NEVER re-trigger on old addresses/phones from weeks ago!)
    _cutoff_12h = datetime.now(timezone.utc) - timedelta(hours=12)
    cust_texts = [
        (m.get("text") or "").strip()
        for m in active
        if m.get("sender_role") == "customer"
        and (m.get("text") or "").strip()
        and (not parse_iso_dt(m.get("created_at") or "") or parse_iso_dt(m.get("created_at") or "") >= _cutoff_12h)
    ]
    if not cust_texts:
        return None

    joined_cust = "\n".join(cust_texts[-8:])
    has_text_addr = bool(_PHONE_ANY_RE.search(joined_cust) and _ADDR_CUE_RE.search(joined_cust))

    # Also check if customer sent a photo of their address or bank slip!
    has_vision_order_img = False
    if not has_text_addr:
        img_urls = [t[7:-1].strip() for t in cust_texts[-4:] if t.startswith("[IMAGE:http") and t.endswith("]")]
        if img_urls:
            try:
                v = analyze_customer_image_with_gemini(img_urls[-1])
                if v and (v.get("type") in ("ADDRESS", "SLIP")):
                    has_vision_order_img = True
            except Exception:
                pass

    if not (has_text_addr or has_vision_order_img):
        return None

    # Dedupe: skip if we already created an order/draft for this PSID within the last 24 hours (survives restarts!)
    latest_o = get_latest_order_by_psid(psid)
    if latest_o:
        odt = parse_iso_dt(latest_o.get("created_at") or "")
        if odt and (datetime.now(timezone.utc) - odt).total_seconds() < 86400:
            return None

    order = extract_order_from_chat(psid, customer_name or "ลูกค้า", msgs, branch or "ONLINE", ad_name or "")
    # Strict fact check: require at least a phone OR address OR amount > 0 before sending
    if not (order.get("phone") or (order.get("address") and len(order.get("address")) >= 8) or int(order.get("amount") or 0) > 0):
        return None

    order["draft_status"] = "DRAFT"
    order["telegram_sent"] = False
    oid = save_order(order)
    order["id"] = oid
    if not get_bool_setting("dry_run_mode", False):
        # Push internal Draft Card to Office ลพบุรี ONLY — NEVER auto-send สรุปออเดอร์ into customer's FB chat (let admin upsell first & tap Send when ready!)
        send_order_draft_to_office(order)
    return oid


@app.post("/api/orders/push-pending-to-office")
async def api_push_pending_drafts_to_office():
    """Push any DRAFT orders that haven't been sent to Office ลพบุรี yet."""
    rows = list_order_drafts(limit=30, status="DRAFT")
    pushed = []
    for o in rows:
        if not o.get("tg_draft_msg_id"):
            mid = await asyncio.to_thread(send_order_draft_to_office, o)
            if mid:
                pushed.append({"id": o["id"], "name": o.get("recipient_name"), "msg_id": mid})
    return {"ok": True, "pushed_count": len(pushed), "pushed": pushed}


@app.post("/api/orders/scan-ready")
async def api_scan_ready_order_drafts(limit: int = 50, push_office: bool = True, send_chat: bool = False):
    """On-demand scan of latest FB conversations to auto-create drafts (text OR image address/slip) & push to Office ลพบุรี."""
    convs = await asyncio.to_thread(meta_client.fetch_conversations, limit, 15)
    created = []
    for c in convs:
        parts = (c.get("participants") or {}).get("data", [])
        cust_p = next((p for p in parts if p.get("id") != meta_client.page_id), None)
        if not cust_p:
            continue
        psid = cust_p.get("id")
        cname = cust_p.get("name") or "ลูกค้า"
        raw_msgs = list(reversed((c.get("messages") or {}).get("data", [])))
        if not raw_msgs:
            continue
        msgs = []
        for m in raw_msgs:
            fid = (m.get("from") or {}).get("id")
            role = "admin" if fid == meta_client.page_id else "customer"
            txt = (m.get("message") or "").strip()
            atts = (m.get("attachments") or {}).get("data", [])
            if not txt and atts and role == "customer":
                u = ((atts[0].get("image_data") or {}).get("url")) or ""
                if u:
                    txt = f"[IMAGE:{u}]"
            msgs.append({
                "sender_role": role,
                "text": txt,
                "created_at": m.get("created_time") or "",
            })
        bill_markers = ("สรุปออเดอร์การสั่งซื้อ", "เปิดบิลแล้ว", "ทำเครื่องหมายคำสั่งซื้อว่าจัดส่งแล้ว", "marked the order as dispatched")
        last_bill_idx = -1
        for i, m in enumerate(msgs):
            if any(mk in (m.get("text") or "") for mk in bill_markers):
                last_bill_idx = i
        active = msgs[last_bill_idx + 1 :] if last_bill_idx >= 0 else msgs
        cust_texts = [m["text"] for m in active if m["sender_role"] == "customer" and m["text"]]
        joined_cust = "\n".join(cust_texts[-8:])
        has_text_addr = bool(_PHONE_ANY_RE.search(joined_cust) and _ADDR_CUE_RE.search(joined_cust))
        has_img = any(t.startswith("[IMAGE:http") for t in cust_texts[-3:])
        if not (has_text_addr or has_img):
            continue
        if (not has_text_addr) and has_img:
            img_u = [t[7:-1] for t in cust_texts[-3:] if t.startswith("[IMAGE:http") and t.endswith("]")][-1]
            v = await asyncio.to_thread(analyze_customer_image_with_gemini, img_u)
            if not (v and v.get("type") in ("ADDRESS", "SLIP")):
                continue
        latest_o = get_latest_order_by_psid(psid)
        if latest_o:
            odt = parse_iso_dt(latest_o.get("created_at") or "")
            if odt and (datetime.now(timezone.utc) - odt).total_seconds() < 43200:
                continue
        conv_meta = get_conversation(psid) or {}
        order = await asyncio.to_thread(extract_order_from_chat, psid, cname, msgs, conv_meta.get("branch") or "ONLINE", conv_meta.get("ad_name") or "")
        order["draft_status"] = "DRAFT"
        order["telegram_sent"] = False
        oid = save_order(order)
        order["id"] = oid
        if push_office:
            await asyncio.to_thread(send_order_draft_to_office, order)
        if send_chat and str(psid).isdigit():
            cs = format_customer_chat_summary(order)
            await asyncio.to_thread(meta_client.send_messages, str(psid), [cs])
        created.append({"id": oid, "name": order.get("recipient_name"), "items": order.get("items"), "amount": order.get("amount"), "payment_method": order.get("payment_method")})
    return {"ok": True, "scanned": len(convs), "created_count": len(created), "created": created}


@app.post("/api/orders/draft-from-psid/{psid}")
async def api_create_draft_from_psid(psid: str, push_office: bool = True):
    conv = get_conversation(psid) or {"customer_name": "ลูกค้า", "branch": "ONLINE", "ad_name": ""}
    msgs = get_messages(psid, limit=40)
    if not msgs:
        raise HTTPException(status_code=404, detail="No messages found for this PSID")
    order = await asyncio.to_thread(
        extract_order_from_chat,
        psid,
        conv.get("customer_name") or "ลูกค้า",
        msgs,
        conv.get("branch") or "ONLINE",
        conv.get("ad_name") or "",
    )
    order["draft_status"] = "DRAFT"
    order["telegram_sent"] = False
    oid = save_order(order)
    order["id"] = oid
    if push_office:
        await asyncio.to_thread(send_order_draft_to_office, order)
    return {"ok": True, "order_id": oid, "order": order}


@app.post("/tg-webhook")
async def telegram_bot_webhook(request: Request):
    """Handle Telegram Inline Keyboard button taps (1-tap Approve -> jeans around 2 / Cancel)."""
    import requests as _req

    try:
        update = await request.json()
    except Exception:
        return {"ok": True}

    cb = update.get("callback_query")
    if not cb:
        return {"ok": True}

    cb_id = cb.get("id")
    data = (cb.get("data") or "").strip()
    sender = cb.get("from") or {}
    who = sender.get("first_name") or sender.get("username") or "admin"
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")

    toast_text = "ดำเนินการเรียบร้อย"
    if data.startswith("approve_both:") or data.startswith("approve_draft:"):
        also_chat = data.startswith("approve_both:")
        parts = data.split(":")
        oid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        adm = parts[2] if len(parts) > 2 else "miw"
        res = await asyncio.to_thread(approve_order_draft, oid, adm, who, None, also_chat)
        if res.get("ok"):
            chat_tag = " + ยิงแชทลูกค้าแล้ว" if res.get("customer_chat_sent") else ""
            toast_text = f"✅ ส่งเข้า jeans around 2 แล้ว{chat_tag}! (บิล #{res.get('bill_no')})"
        else:
            toast_text = f"⚠️ {res.get('error', 'ไม่สามารถส่งได้')}"
    elif data.startswith("cancel_draft:"):
        parts = data.split(":")
        oid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        res = await asyncio.to_thread(cancel_order_draft, oid, who)
        toast_text = "❌ ยกเลิกบิลร่างแล้ว" if res.get("ok") else f"⚠️ {res.get('error', 'ยกเลิกไม่สำเร็จ')}"

    if bot_token and cb_id:
        try:
            await asyncio.to_thread(
                _req.post,
                f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery",
                json={"callback_query_id": cb_id, "text": toast_text[:190], "show_alert": False},
                timeout=8,
            )
        except Exception:
            pass
    return {"ok": True}


@app.post("/api/telegram/register-webhook")
async def api_register_telegram_webhook():
    import requests as _req

    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not tok:
        return {"ok": False, "error": "Missing TELEGRAM_BOT_TOKEN"}
    base_url = (os.getenv("PUBLIC_BASE_URL", "https://jeans-finance-os-v3.onrender.com") or "https://jeans-finance-os-v3.onrender.com").rstrip("/")
    wh_url = f"{base_url}/chatbot/tg-webhook"
    r = await asyncio.to_thread(
        _req.post,
        f"https://api.telegram.org/bot{tok}/setWebhook",
        json={"url": wh_url, "allowed_updates": ["callback_query", "message"]},
        timeout=10,
    )
    return {"ok": r.status_code == 200, "webhook_url": wh_url, "telegram": r.json() if r.text else {}}


_META_ADS_CACHE: Dict[int, Dict[str, Any]] = {}


def _fetch_real_meta_ads_stats(date_from: str, date_to: str, online_only: bool = True) -> Dict[str, Any]:
    """Fetch 100% real Meta Ads spend, messaging leads, CPR, and campaigns for ANY date range (ONLINE-ONLY ROAS by default, cached 120s)."""
    import time as _t
    import requests as _req

    BRANCH_KW = ("ขอนแก่น", "โคราช", "อุดร", "kkc", "korat", "udn")
    cache_key = f"{date_from}:{date_to}:{online_only}"
    now_ts = _t.time()
    cached = _META_ADS_CACHE.get(cache_key)
    if cached and (now_ts - cached.get("_ts", 0)) < 120:
        return cached

    tok = meta_client.get_user_token()
    ad_acct = meta_client.ad_account_id or "act_703804833399837"
    out: Dict[str, Any] = {"_ts": now_ts, "ad_spend": 0.0, "branch_ad_spend": 0.0, "meta_leads": 0, "cpr": 0.0, "campaigns": []}
    if not tok:
        return out
    try:
        rc = _req.get(
            f"https://graph.facebook.com/v21.0/{ad_acct}/insights",
            params={
                "time_range": json.dumps({"since": date_from, "until": date_to}),
                "level": "campaign",
                "fields": "campaign_id,campaign_name,spend,actions,action_values,purchase_roas",
                "limit": 100,
                "access_token": tok,
            },
            timeout=15,
        )
        # Fetch 4-day daily history to detect consecutive red-flag bleed streaks (1d / 2d / 3d / 4d)
        streak_map: Dict[str, int] = {}
        try:
            end_d = datetime.strptime(date_to[:10], "%Y-%m-%d")
            st_4d = (end_d - timedelta(days=3)).strftime("%Y-%m-%d")
            rd = _req.get(
                f"https://graph.facebook.com/v21.0/{ad_acct}/insights",
                params={
                    "time_range": json.dumps({"since": st_4d, "until": date_to[:10]}),
                    "level": "campaign",
                    "time_increment": 1,
                    "fields": "campaign_id,date_start,spend,actions,purchase_roas",
                    "limit": 300,
                    "access_token": tok,
                },
                timeout=15,
            )
            if rd.ok:
                by_cid: Dict[str, List[Dict[str, Any]]] = {}
                for dr in (rd.json().get("data") or []):
                    by_cid.setdefault(dr.get("campaign_id") or "", []).append(dr)
                for cid, drows in by_cid.items():
                    drows.sort(key=lambda x: x.get("date_start") or "", reverse=True)
                    stk = 0
                    for dr in drows:
                        dsp = float(dr.get("spend") or 0)
                        if dsp < 200:
                            continue
                        dl = 0
                        for a in (dr.get("actions") or []):
                            if a.get("action_type") == "onsite_conversion.messaging_conversation_started_7d":
                                dl = int(float(a.get("value") or 0))
                        droas = 0.0
                        for pr in (dr.get("purchase_roas") or []):
                            droas = max(droas, float(pr.get("value") or 0))
                        dcpr = (dsp / dl) if dl > 0 else dsp
                        if (dl == 0 or dcpr >= 120) and droas < 2.5:
                            stk += 1
                        else:
                            break
                    streak_map[cid] = stk
        except Exception:
            pass

        if rc.ok:
            camps = []
            online_spend = 0.0
            branch_spend = 0.0
            online_leads = 0
            for crow in (rc.json().get("data") or []):
                csp = float(crow.get("spend") or 0)
                if csp <= 0:
                    continue
                cname = str(crow.get("campaign_name") or "-")
                cid = crow.get("campaign_id") or ""
                is_branch = any(k in cname.lower() for k in BRANCH_KW)
                cl, cm, purch, purch_val = 0, 0, 0, 0.0
                for a in (crow.get("actions") or []):
                    at = a.get("action_type")
                    if at == "onsite_conversion.messaging_conversation_started_7d":
                        cl = int(float(a.get("value") or 0))
                    elif at == "comment":
                        cm = int(float(a.get("value") or 0))
                    elif at in ("omni_purchase", "purchase", "onsite_conversion.purchase"):
                        purch = max(purch, int(float(a.get("value") or 0)))
                for av in (crow.get("action_values") or []):
                    if av.get("action_type") in ("omni_purchase", "purchase", "onsite_conversion.purchase"):
                        purch_val = max(purch_val, float(av.get("value") or 0))
                croas = 0.0
                for pr in (crow.get("purchase_roas") or []):
                    croas = max(croas, float(pr.get("value") or 0))
                if croas == 0.0 and purch_val > 0 and csp > 0:
                    croas = round(purch_val / csp, 2)
                else:
                    croas = round(croas, 2)
                cpp = round(csp / purch, 0) if purch > 0 else 0
                if is_branch:
                    branch_spend += csp
                    if online_only:
                        continue
                online_spend += csp
                online_leads += cl
                if csp < 50:
                    continue
                ccpr = round(csp / cl, 1) if cl > 0 else round(csp, 1)
                red_days = streak_map.get(cid, 0)
                # Anti-Illusion Verdict: expensive CPR but HIGH ROAS (>=2.5x) -> DO NOT PAUSE!
                if ccpr >= 120 and croas >= 2.5:
                    flag = "HIGH_ROAS_KEEP"
                elif csp >= 350 and (cl == 0 or ccpr >= 120) and croas < 2.5:
                    flag = "BLEEDER"
                elif (cl >= 3 and ccpr <= 80) or croas >= 3.5:
                    flag = "WINNER"
                else:
                    flag = "OK"
                camps.append({
                    "id": cid,
                    "name": cname,
                    "spend": round(csp, 0),
                    "leads": cl,
                    "comments": cm,
                    "cpr": ccpr,
                    "purchases": purch,
                    "cpp": cpp,
                    "roas": croas,
                    "red_days": red_days,
                    "flag": flag,
                })
            camps.sort(key=lambda x: x["spend"], reverse=True)
            out["ad_spend"] = round(online_spend, 2)
            out["branch_ad_spend"] = round(branch_spend, 2)
            out["meta_leads"] = online_leads
            out["cpr"] = round(online_spend / online_leads, 1) if online_leads > 0 else 0.0
            out["campaigns"] = camps[:20]
    except Exception as e:
        logger.warning("Meta ads stats fetch error: %s", e)

    _META_ADS_CACHE[cache_key] = out
    return out


@app.get("/api/mobile-summary")
async def api_mobile_summary(days: int = 1, date_from: Optional[str] = None, date_to: Optional[str] = None):
    """100% real fact Owner Command Center: ONLINE-ONLY Meta Ads spend/leads/ROAS + flexible date range + finance_hub.db orders."""
    import sqlite3
    from db import get_conn, list_learned_patterns
    bkk_now = datetime.now(BKK_TZ)
    today_str = bkk_now.strftime("%Y-%m-%d")
    if date_from and date_to:
        since_bkk_date = date_from[:10]
        until_bkk_date = date_to[:10]
        d1 = datetime.strptime(since_bkk_date, "%Y-%m-%d").replace(tzinfo=BKK_TZ)
        d2 = datetime.strptime(until_bkk_date, "%Y-%m-%d").replace(tzinfo=BKK_TZ)
        span_days = max(1, (d2 - d1).days + 1)
        since_dt = d1
        prev_since_dt = d1 - timedelta(days=span_days)
    elif int(days) == 0:
        yday = (bkk_now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        since_dt = yday
        since_bkk_date = yday.strftime("%Y-%m-%d")
        until_bkk_date = since_bkk_date
        prev_since_dt = yday - timedelta(days=1)
    else:
        days = max(1, min(int(days or 1), 90))
        since_dt = (bkk_now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        since_bkk_date = since_dt.strftime("%Y-%m-%d")
        until_bkk_date = today_str
        prev_since_dt = since_dt - timedelta(days=days)
    since_bkk_iso = since_dt.isoformat()
    prev_bkk_date = prev_since_dt.strftime("%Y-%m-%d")

    meta_stats = await asyncio.to_thread(_fetch_real_meta_ads_stats, since_bkk_date, until_bkk_date, True)

    with get_conn() as conn:
        db_leads = conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE last_customer_msg_at >= ?",
            (since_bkk_iso,),
        ).fetchone()[0]
        won_convs = conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE status = 'WON' AND updated_at >= ?",
            (since_bkk_iso,),
        ).fetchone()[0]
        ord_row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM orders WHERE created_at >= ? OR created_at >= ?",
            (since_bkk_iso, since_bkk_date),
        ).fetchone()
        cb_orders_cnt = int(ord_row[0] or 0)
        cb_orders_sales = int(ord_row[1] or 0)
        cb_transfer = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE payment_method = 'โอน' AND (created_at >= ? OR created_at >= ?)",
            (since_bkk_iso, since_bkk_date),
        ).fetchone()[0]
        ai_msgs = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE sender_role = 'bot' AND created_at >= ?",
            (since_bkk_iso,),
        ).fetchone()[0]
        handoffs = conn.execute(
            "SELECT COUNT(*) FROM grill_logs WHERE decision IN ('HANDOFF_ESCALATE', 'HANDOFF_IMAGE') AND created_at >= ?",
            (since_bkk_iso,),
        ).fetchone()[0]
        cb_recent_orders = [
            dict(r)
            for r in conn.execute(
                "SELECT id, COALESCE(NULLIF(recipient_name,''), fb_name, '-') AS customer_name, items, amount, payment_method, phone, created_at FROM orders ORDER BY id DESC LIMIT 20"
            ).fetchall()
        ]
        recent_msgs = [
            dict(r)
            for r in conn.execute(
                "SELECT psid, customer_name, branch, status, last_customer_msg_at, last_bot_msg_at FROM conversations ORDER BY updated_at DESC LIMIT 25"
            ).fetchall()
        ]
        # Hot/warm unclosed leads with their actual last customer message (for 1-Click Follow-Up)
        hot_rows = conn.execute(
            """
            SELECT c.psid, c.customer_name, c.branch, c.status, c.last_customer_msg_at,
                   (SELECT m.text FROM messages m WHERE m.psid = c.psid AND m.sender_role = 'customer' ORDER BY m.created_at DESC LIMIT 1) AS last_cust_text,
                   (SELECT m.text FROM messages m WHERE m.psid = c.psid AND m.sender_role = 'bot' ORDER BY m.created_at DESC LIMIT 1) AS last_bot_text
            FROM conversations c
            WHERE c.status NOT IN ('WON', 'BLACKLISTED', 'CLOSED_GRACEFULLY')
              AND c.last_customer_msg_at IS NOT NULL
            ORDER BY c.last_customer_msg_at DESC
            LIMIT 15
            """
        ).fetchall()
        hot_leads = [dict(r) for r in hot_rows]

    # Merge persistent real online orders from finance_hub.db (survives Render restarts)
    fin_orders_cnt = 0
    fin_orders_sales = 0
    fin_prev_sales = 0
    fin_transfer = 0
    fin_multi_cnt = 0
    fin_recent_orders = []
    for fin_path in (
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "finance_hub.db"),
        "/opt/render/project/src/data/finance_hub.db",
    ):
        if os.path.exists(fin_path):
            try:
                fconn = sqlite3.connect(fin_path, timeout=5.0)
                fconn.row_factory = sqlite3.Row
                frow = fconn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(total_sales), 0), SUM(CASE WHEN total_pieces >= 2 OR total_sales >= 1500 THEN 1 ELSE 0 END) FROM orders WHERE source_channel = 'online' AND order_date >= ? AND order_date <= ?",
                    (since_bkk_date, until_bkk_date),
                ).fetchone()
                fin_orders_cnt = int(frow[0] or 0)
                fin_orders_sales = int(round(float(frow[1] or 0)))
                fin_multi_cnt = int(frow[2] or 0)
                fprev = fconn.execute(
                    "SELECT COALESCE(SUM(total_sales), 0) FROM orders WHERE source_channel = 'online' AND order_date >= ? AND order_date < ?",
                    (prev_bkk_date, since_bkk_date),
                ).fetchone()
                fin_prev_sales = int(round(float(fprev[0] or 0)))
                fin_transfer = int(
                    fconn.execute(
                        "SELECT COUNT(*) FROM orders WHERE source_channel = 'online' AND payment_method = 'โอน' AND order_date >= ? AND order_date <= ?",
                        (since_bkk_date, until_bkk_date),
                    ).fetchone()[0]
                    or 0
                )
                for r in fconn.execute(
                    "SELECT id, sender_name, total_sales AS amount, payment_method, order_time AS created_at, raw_text FROM orders WHERE source_channel = 'online' AND order_date >= ? AND order_date <= ? ORDER BY order_date DESC, id DESC LIMIT 20",
                    (since_bkk_date, until_bkk_date),
                ).fetchall():
                    raw_t = r["raw_text"] or ""
                    item_line = ""
                    for ln in raw_t.splitlines():
                        if "จำนวน" in ln or "รหัส" in ln or "AR" in ln or "XRP" in ln or "XP" in ln:
                            item_line = ln.strip()[:80]
                            break
                    nm_m = re.search(r"ชื่อ\s*:?\s*([^\n]+)", raw_t)
                    ph_m = re.search(r"0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}", raw_t)
                    fin_recent_orders.append(
                        {
                            "id": r["id"],
                            "customer_name": (nm_m.group(1).strip() if nm_m else (r["sender_name"] or "-")),
                            "items": item_line or f"ออเดอร์ออนไลน์ ({r['payment_method'] or '-'})",
                            "amount": int(round(float(r["amount"] or 0))),
                            "payment_method": r["payment_method"] or "-",
                            "phone": (ph_m.group(0) if ph_m else "-"),
                            "created_at": r["created_at"] or "",
                        }
                    )
                fconn.close()
                break
            except Exception as e:
                logger.warning("finance_hub.db mobile-summary read error: %s", e)

    eff_orders = max(fin_orders_cnt, cb_orders_cnt, won_convs)
    eff_sales = max(fin_orders_sales, cb_orders_sales)
    eff_transfer = max(fin_transfer, cb_transfer)
    real_leads = int(meta_stats.get("meta_leads") or 0) or int(db_leads or 0)
    ad_spend = float(meta_stats.get("ad_spend") or 0)
    roas = round(eff_sales / ad_spend, 2) if ad_spend > 0 else 0.0
    aov = int(round(eff_sales / eff_orders)) if eff_orders > 0 else 0
    win_rate = round(min(100.0, (eff_orders / real_leads * 100.0)), 1) if real_leads > 0 else 0.0
    growth_pct = round(((eff_sales - fin_prev_sales) / fin_prev_sales * 100.0), 1) if fin_prev_sales > 0 else None
    recent_orders = cb_recent_orders if cb_recent_orders else fin_recent_orders
    rules = list_learned_patterns()[:12]
    multi_item_pct = round((fin_multi_cnt / eff_orders * 100.0), 1) if eff_orders > 0 else 0.0
    audits = list_self_audits(limit=10)

    return {
        "ok": True,
        "days": days,
        "ai_active": get_bool_setting("auto_pilot_enabled", False) and not get_bool_setting("dry_run_mode", True),
        "leads_count": real_leads,
        "ad_spend": int(round(ad_spend)),
        "cpr": meta_stats.get("cpr", 0.0),
        "roas": roas,
        "aov": aov,
        "multi_item_pct": multi_item_pct,
        "orders_count": eff_orders,
        "orders_sales": eff_sales,
        "growth_pct": growth_pct,
        "win_rate_pct": win_rate,
        "ai_messages_count": ai_msgs,
        "handoff_count": handoffs,
        "pending_transfer_count": eff_transfer,
        "campaigns": meta_stats.get("campaigns", []),
        "hot_leads": hot_leads,
        "learned_rules": rules,
        "audit_logs": audits,
        "recent_orders": recent_orders,
        "recent_conversations": recent_msgs,
    }


@app.post("/api/mobile-pause-campaign/{campaign_id}")
async def api_mobile_pause_campaign(campaign_id: str):
    """Owner 1-Click Stop Bleeding: pauses a Meta campaign directly from Command Center."""
    import requests as _req
    tok = meta_client.get_user_token()
    if not tok or not campaign_id:
        raise HTTPException(status_code=400, detail="Missing token or campaign_id")
    r = await asyncio.to_thread(
        _req.post,
        f"https://graph.facebook.com/v21.0/{campaign_id}",
        data={"status": "PAUSED", "access_token": tok},
        timeout=15,
    )
    if not r.ok:
        raise HTTPException(status_code=400, detail=r.text[:200])
    _META_ADS_CACHE.clear()
    return {"ok": True, "campaign_id": campaign_id, "status": "PAUSED"}


@app.post("/api/mobile-self-heal")
async def api_mobile_self_heal():
    """Self-Healing AI Auto-Trainer: scans recent Meta Inbox chats for real admin apologies/corrections,
    extracts root-cause rules, saves into learned_patterns (priority 80), and logs to self_audit_logs."""
    import requests as _req
    from db import upsert_learned_pattern, log_self_audit
    tok = meta_client.get_page_token()
    page_id = meta_client.page_id or "359833590537243"
    if not tok:
        raise HTTPException(status_code=400, detail="Missing page token")

    apology_cues = ("ขออภัย", "ขอโทษ", "ข้อความอัตโนมัติ", "ระบบอัตโนมัติ", "ระบบตอบ", "ตอบผิด", "แจ้งผิด", "ส่งผิด", "ไม่ใช่ค่ะ")
    r = await asyncio.to_thread(
        _req.get,
        f"https://graph.facebook.com/v21.0/{page_id}/conversations",
        params={"fields": "id,participants,messages.limit(15){message,from,created_time}", "limit": 40, "access_token": tok},
        timeout=25,
    )
    if not r.ok:
        raise HTTPException(status_code=500, detail="Meta fetch failed")

    convs = r.json().get("data") or []
    healed = []
    for c in convs:
        parts = (c.get("participants") or {}).get("data") or []
        cust = next((p for p in parts if str(p.get("id")) != page_id), None)
        psid = str(cust["id"]) if cust else "unknown"
        cname = cust.get("name") if cust else "ลูกค้า"
        msgs = list(reversed((c.get("messages") or {}).get("data") or []))
        for idx, m in enumerate(msgs):
            fid = str((m.get("from") or {}).get("id") or "")
            txt = (m.get("message") or "").strip()
            if fid == page_id and any(k in txt for k in apology_cues):
                cust_q = ""
                for j in range(idx - 1, -1, -1):
                    if str((msgs[j].get("from") or {}).get("id") or "") != page_id:
                        cust_q = (msgs[j].get("message") or "").strip()[:120]
                        break
                if not cust_q:
                    continue
                topic = f"SELF_HEAL_{cname[:18]}"
                upsert_learned_pattern(
                    topic=topic,
                    branch="ONLINE",
                    customer_intent="AUTO_SELF_HEAL",
                    customer_example=cust_q,
                    admin_reply_example=txt[:180],
                    enter1=txt[:120],
                    win_count=80,
                )
                note = f"จับเคสแอดมินแก้คำตอบ ({cname}): ลูกค้าถาม '{cust_q[:45]}' -> แอดมินแก้ '{txt[:55]}'"
                log_self_audit(psid, "SELF_HEALED", note)
                healed.append({"customer": cname, "question": cust_q, "correction": txt[:120]})
                break

    return {"ok": True, "scanned_convs": len(convs), "healed_count": len(healed), "healed": healed[:10]}


class TrainRulePayload(BaseModel):
    topic: str
    customer_example: str
    enter1: str
    enter2: str = ""
    enter3: str = ""
    branch: str = "ONLINE"


@app.post("/api/mobile-train-rule")
async def api_mobile_train_rule(req: TrainRulePayload):
    """Owner 1-Click AI Brain Trainer: saves high-priority rule into learned_patterns used on EVERY reply."""
    from db import upsert_learned_pattern
    topic = req.topic.strip() or "OWNER_RULE"
    upsert_learned_pattern(
        topic=topic,
        branch=(req.branch or "ONLINE").strip().upper(),
        customer_intent="OWNER_TRAINED",
        customer_example=req.customer_example.strip(),
        admin_reply_example=" | ".join(x for x in (req.enter1.strip(), req.enter2.strip(), req.enter3.strip()) if x),
        enter1=req.enter1.strip(),
        enter2=req.enter2.strip(),
        enter3=req.enter3.strip(),
        win_count=50,
    )
    return {"ok": True, "topic": topic}


@app.post("/api/mobile-followup/{psid}")
async def api_mobile_followup(psid: str):
    """Owner 1-Click Follow-Up trigger for a specific unclosed lead."""
    res = await process_customer_turn(psid, trigger_type="FOLLOWUP")
    return {"ok": True, "result": res}


class ProductCatalogPayload(BaseModel):
    sku: str
    name: str
    price: int = 1290
    promo_text: str = ""
    sizes: str = "M,L,XL,2XL,3XL,4XL"
    colors: str = ""
    visual_desc: str = ""
    attachment_id: str = ""
    active: bool = True


@app.get("/api/products")
async def api_list_products():
    from db import list_product_catalog
    return {"ok": True, "products": list_product_catalog()}


@app.post("/api/products")
async def api_upsert_product(req: ProductCatalogPayload):
    from db import upsert_product_catalog
    saved = upsert_product_catalog(req.model_dump())
    return {"ok": True, "product": saved}


@app.delete("/api/products/{sku}")
async def api_delete_product(sku: str):
    from db import delete_product_catalog
    return {"ok": delete_product_catalog(sku)}


class SmartBroadcastDraftPayload(BaseModel):
    customer_name: str = ""
    recent_messages: List[str] = []
    mode: str = "followup"  # "followup" | "promo"
    promo_text: str = ""


@app.post("/api/smart-broadcast-draft")
async def api_smart_broadcast_draft(req: SmartBroadcastDraftPayload):
    """Lightweight context-aware 3-Enter AI drafter for Jeans Smart Broadcast >24h Chrome Extension."""
    cname = (req.customer_name or "").strip()
    msgs = [str(m or "").strip() for m in (req.recent_messages or []) if str(m or "").strip()][-10:]
    joined = "\n".join(msgs)

    # 1. Hard safety skips: explicit rejection or serial returner (>=2 returns in myorder_sync)
    if re.search(r"(ไม่เอา|ไม่รับ|ยังไม่เอา|รำคาญ|อย่าทัก|ไม่ต้องทัก|เลิกส่ง|บล็อก|สแปม|ซื้อแล้ว|ได้ของแล้ว)", joined, re.I):
        return {"action": "SKIP", "reason": "ลูกค้าปฏิเสธ/ซื้อแล้ว", "bubbles": []}
    try:
        from myorder_audit import find_return_history_for_customer
        ret_hist = await asyncio.to_thread(find_return_history_for_customer, "", cname)
        if len(ret_hist or []) >= 2:
            return {"action": "SKIP", "reason": f"เคยตีกลับ {len(ret_hist)} ครั้ง", "bubbles": []}
    except Exception:
        pass

    # 2. Generate unique, warm, context-aware 3-Enter bubbles using gemini-2.5-flash
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    promo = (req.promo_text or "").strip()
    if api_key:
        prompt = (
            "คุณคือแอดมินร้านยีนส์ Jeans Around พูดจาอ้อนๆ เป็นกันเอง สั้น กระชับ (ภาษาไทย)\n"
            f"ชื่อลูกค้า: {cname}\n"
            f"โหมด: {'ตามปิดการขายจากบริบทแชทเดิม' if req.mode == 'followup' else 'ชวนดูไลฟ์/แจ้งโปรโมชั่น'}\n"
            f"ข้อความโปร/ลิงก์ (ถ้ามี): {promo or '-'}\n"
            f"ประวัติแชทล่าสุด:\n{joined[:1200]}\n\n"
            "กฎเหล็ก:\n"
            "1) ห้ามแต่งรหัสสินค้า/ราคา/สต็อกขึ้นมาเองถ้าไม่มีในประวัติแชท\n"
            "2) ถ้าลูกค้าบอกไม่เอา/ไม่สะดวก/เพิ่งโอนสั่งเสร็จแล้ว ให้ตอบ JSON {\"action\":\"SKIP\",\"reason\":\"...\",\"bubbles\":[]}\n"
            "3) ถ้าลูกค้าเคยได้เลขบัญชีโอนแล้ว ห้ามชวนเปลี่ยนเป็นเก็บปลายทาง (ให้ตามแบบโอนอย่างสุภาพ)\n"
            "4) แต่งคำใหม่ไม่ซ้ำเดิม 2-3 บรรทัดสั้นๆ (3-Enter) ถามนำให้ลูกค้าตอบง่าย เช่น ขอเอว/รุ่นที่ชอบ\n"
            "ตอบเป็น JSON เท่านั้น: {\"action\":\"SEND\",\"reason\":\"ok\",\"bubbles\":[\"ประโยค1\",\"ประโยค2\",\"ประโยค3\"]}"
        )
        try:
            def _call_gem():
                r = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                    headers={"x-goog-api-key": api_key},
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.8, "maxOutputTokens": 260}},
                    timeout=15,
                )
                if r.status_code != 200:
                    return None
                txt = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                m = re.search(r"\{.*\}", txt, re.S)
                return json.loads(m.group(0)) if m else None

            res = await asyncio.to_thread(_call_gem)
            if isinstance(res, dict) and res.get("action") in ("SEND", "SKIP"):
                b = [str(x).strip() for x in (res.get("bubbles") or []) if str(x).strip()][:3]
                if req.mode == "promo" and promo and res["action"] == "SEND" and not any(promo in x for x in b):
                    b = (b[:2] + [promo])[:3]
                return {"action": res["action"], "reason": res.get("reason", "ok"), "bubbles": b}
        except Exception:
            pass

    # Fallback warm non-identical draft if Gemini unavailable
    hi = f"สวัสดีค่ะคุณ{cname[:18]} " if cname and len(cname) <= 24 else "สวัสดีค่ะแม่ "
    if req.mode == "promo" and promo:
        return {"action": "SEND", "reason": "fallback_promo", "bubbles": [f"{hi}แวะเอาโปรพิเศษมาฝากค่า 💕", "สนใจตัวไหนแคปทักหรือแจ้งเอวได้เลยนะคะ 🥰", promo]}
    return {"action": "SEND", "reason": "fallback_followup", "bubbles": [f"{hi}รุ่นที่ดูไว้ยังชอบอยู่ไหมคะ 💕", "แจ้งเอว/สะโพกให้หนูช่วยเช็กไซส์สวยๆ ให้ได้เลยน้า 🥰"]}


# ─── MYORDER FULL-LOOP CROSS-AUDIT (PAGE/TELEGRAM <-> MYORDER.AI) ───
class MyOrderAuditPayload(BaseModel):
    orders: List[Dict[str, Any]] = []
    days_back: int = 3
    send_telegram: bool = False


async def _send_myorder_audit_telegram(report: Dict[str, Any]) -> bool:
    c = report.get("counts") or {}
    total_alerts = (
        int(c.get("missing_in_myorder", 0))
        + int(c.get("not_shipped", 0))
        + int(c.get("mismatches", 0))
        + int(c.get("returned", 0))
    )
    if total_alerts == 0:
        return False
    lines = [
        f"🔍 <b>MyOrder Auto-Audit ({report.get('date_from')} ถึง {report.get('date_to')})</b>",
        f"• เพจ/TG: {report.get('total_page_orders',0)} บิล | MyOrder: {report.get('total_myorder_orders',0)} บิล | ตรงกัน: {report.get('matched_count',0)}",
        f"🚨 ขายแล้วลืมเปิดบิล MyOrder: <b>{c.get('missing_in_myorder',0)}</b>",
        f"🚨 เปิดบิลแล้วค้างส่ง/ไร้เลขพัสดุ: <b>{c.get('not_shipped',0)}</b>",
        f"🚨 ยอดเงิน/โอน-COD ไม่ตรง: <b>{c.get('mismatches',0)}</b>",
        f"🚨 พัสดุตีกลับ (เช็กของเข้าสต็อก): <b>{c.get('returned',0)}</b>",
        f"⚠️ รอชำระเงินค้าง >2 วัน: <b>{c.get('unpaid',0)}</b>",
    ]
    for m in (report.get("missing_in_myorder") or [])[:5]:
        lines.append(f"  ❌ ตกหล่น: {m.get('customer_name')} ({m.get('phone')}) ฿{m.get('amount')} [{m.get('order_date')}]")
    for mm in (report.get("mismatches") or [])[:5]:
        lines.append(f"  ⚠️ ยอดเพี้ยน: {mm.get('customer_name')} เพจ ฿{mm.get('page_amount')} vs MyOrder ฿{mm.get('myorder_amount')}")
    for rt in (report.get("returned") or [])[:5]:
        lines.append(f"  📦 ตีกลับ: {rt.get('customer_name')} ({rt.get('tracking_no')}) {rt.get('parcel_status')}")
    try:
        from autonomous_cfo_agent import _send_owner_tg
        return await asyncio.to_thread(_send_owner_tg, "\n".join(lines))
    except Exception as e:
        logger.warning("MyOrder audit Telegram alert error: %s", e)
        return False


@app.post("/api/myorder-audit")
async def api_myorder_audit(req: MyOrderAuditPayload):
    from myorder_audit import run_myorder_cross_audit
    report = await asyncio.to_thread(run_myorder_cross_audit, req.orders, req.days_back)
    if req.send_telegram:
        await _send_myorder_audit_telegram(report)
    if req.orders:
        async def _instant_watch():
            try:
                from movement_watch import run_movement_watch
                await asyncio.to_thread(run_movement_watch)
            except Exception:
                pass
            # Persist freshly synced MyOrder rows to Telegram Cloud DB Backup (throttled 15m) so Render restarts NEVER wipe synced MyOrder rows!
            try:
                _now_t = time.time()
                if _now_t - float(globals().get("_LAST_MO_CLOUD_BKP_TS", 0.0)) >= 10800:
                    globals()["_LAST_MO_CLOUD_BKP_TS"] = _now_t
                    import sys as _sys
                    _be = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend")
                    if _be not in _sys.path:
                        _sys.path.insert(0, _be)
                    from telegram_cloud_backup import backup_db_to_telegram
                    await asyncio.to_thread(backup_db_to_telegram, False)
            except Exception:
                pass
        asyncio.create_task(_instant_watch())
    return report


@app.post("/api/myorder-audit-upload")
async def api_myorder_audit_upload(file: UploadFile = File(...), days_back: int = 7):
    from myorder_audit import parse_myorder_excel_bytes, run_myorder_cross_audit
    raw = await file.read()
    orders = await asyncio.to_thread(parse_myorder_excel_bytes, raw, file.filename or "")
    report = await asyncio.to_thread(run_myorder_cross_audit, orders, days_back)
    await _send_myorder_audit_telegram(report)
    return report


@app.get("/api/myorder-audit/latest")
async def api_myorder_audit_latest():
    from myorder_audit import get_latest_myorder_audit
    rep = get_latest_myorder_audit()
    return rep or {"ok": True, "empty": True, "counts": {}}


@app.get("/api/myorder-audit/range")
async def api_myorder_audit_range(date_from: str = "2026-11-01", date_to: str = "2026-12-10"):
    from myorder_audit import run_myorder_range_audit
    return await asyncio.to_thread(run_myorder_range_audit, date_from, date_to)


class MyOrderWalletPayload(BaseModel):
    rows: List[Dict[str, Any]] = []
    page_type: str = "wallet"


@app.post("/api/myorder-wallet-audit")
async def api_myorder_wallet_audit_post(payload: MyOrderWalletPayload):
    from myorder_audit import upsert_wallet_rows, build_wallet_audit_report
    saved = await asyncio.to_thread(upsert_wallet_rows, payload.rows, payload.page_type)
    rep = await asyncio.to_thread(build_wallet_audit_report, 30)
    rep["saved_rows"] = saved
    return rep


@app.get("/api/myorder-wallet-audit")
async def api_myorder_wallet_audit_get(days: int = 30):
    from myorder_audit import build_wallet_audit_report
    return await asyncio.to_thread(build_wallet_audit_report, days)


@app.get("/api/myorder-vip-retention")
async def api_myorder_vip_retention():
    def _calc():
        from myorder_audit import _load_myorder_rows
        rows, _ = _load_myorder_rows("2025-01-01", "2026-12-31")
        c25, c26 = {}, {}
        for r in rows:
            ph = str(r.get("phone") or "").strip()
            amt = int(r.get("amount") or 0)
            ps = str(r.get("parcel_status") or "")
            if not ph or amt < 100 or "ตีกลับ" in ps or "ยกเลิก" in ps:
                continue
            dt = str(r.get("order_date") or "")
            yr = dt[:4]
            target = c25 if yr == "2025" else (c26 if yr == "2026" else None)
            if target is None:
                continue
            rec = target.setdefault(ph, {"phone": ph, "name": "", "orders": 0, "sales": 0, "last_date": ""})
            nm = (r.get("customer_name") or "").strip()
            if nm and nm != "-" and len(nm) > len(rec["name"]):
                rec["name"] = nm
            rec["orders"] += 1
            rec["sales"] += amt
            if dt > rec["last_date"]:
                rec["last_date"] = dt

        def _seg(min_o, max_o=9999):
            group = [v for v in c25.values() if min_o <= v["orders"] <= max_o]
            ret = [v for v in group if v["phone"] in c26]
            return {
                "customers_2025": len(group),
                "returned_2026": len(ret),
                "retention_pct": round(len(ret) / len(group) * 100, 1) if group else 0.0,
                "sales_2025": sum(v["sales"] for v in group),
                "sales_2026_from_returned": sum(c26[v["phone"]]["sales"] for v in ret),
                "orders_2026_from_returned": sum(c26[v["phone"]]["orders"] for v in ret),
            }

        churned_vips = sorted(
            [v for v in c25.values() if (v["orders"] >= 2 or v["sales"] >= 3000) and v["phone"] not in c26],
            key=lambda x: (x["sales"], x["orders"]),
            reverse=True,
        )[:80]
        loyal_vips = sorted(
            [
                {
                    "phone": v["phone"],
                    "name": v["name"] or c26[v["phone"]]["name"],
                    "orders_2025": v["orders"],
                    "sales_2025": v["sales"],
                    "orders_2026": c26[v["phone"]]["orders"],
                    "sales_2026": c26[v["phone"]]["sales"],
                    "total_sales": v["sales"] + c26[v["phone"]]["sales"],
                    "last_2026": c26[v["phone"]]["last_date"],
                }
                for v in c25.values()
                if v["phone"] in c26
            ],
            key=lambda x: x["total_sales"],
            reverse=True,
        )[:50]
        return {
            "ok": True,
            "total_unique_2025": len(c25),
            "total_unique_2026": len(c26),
            "all_2025": _seg(1),
            "once_2025": _seg(1, 1),
            "repeat_2plus_2025": _seg(2),
            "vip_3plus_2025": _seg(3),
            "super_vip_5plus_2025": _seg(5),
            "churned_vips_top80": churned_vips,
            "loyal_vips_top50": loyal_vips,
        }
    return await asyncio.to_thread(_calc)


_MYORDER_PENDING_CMD: Dict[str, Any] = {}


class MyOrderCommandPayload(BaseModel):
    cmd: str = "FULL_SWEEP"
    max_pages: int = 12
    send_telegram: bool = True


@app.post("/api/myorder-command")
async def api_myorder_set_command(req: MyOrderCommandPayload):
    global _MYORDER_PENDING_CMD
    _MYORDER_PENDING_CMD = {
        "id": str(int(time.time() * 1000)),
        "cmd": req.cmd,
        "max_pages": max(1, min(int(req.max_pages or 12), 50)),
        "send_telegram": bool(req.send_telegram),
    }
    return {"ok": True, "queued": _MYORDER_PENDING_CMD}


@app.get("/api/myorder-command")
async def api_myorder_poll_command():
    global _MYORDER_PENDING_CMD
    cmd = _MYORDER_PENDING_CMD
    _MYORDER_PENDING_CMD = {}
    if not cmd:
        raw_db_cmd = (get_settings().get("myorder_pending_command") or "").strip()
        if raw_db_cmd:
            update_setting("myorder_pending_command", "")
            try:
                cmd = json.loads(raw_db_cmd)
            except Exception:
                cmd = {}
    return {"ok": True, "command": cmd or None}


@app.get("/api/autonomous-status")
async def api_autonomous_status():
    from autonomous_cfo_agent import get_autonomous_status
    return await asyncio.to_thread(get_autonomous_status)


@app.post("/api/autonomous-audit/run-now")
async def api_autonomous_audit_run_now(send_telegram: bool = True):
    from autonomous_cfo_agent import run_full_autonomous_cycle_now
    return await asyncio.to_thread(run_full_autonomous_cycle_now, send_telegram, "⚡ Manual Run")


@app.get("/audit-factory")
async def audit_factory_page():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "audit_factory.html")
    if os.path.exists(html_path):
        return FileResponse(html_path)
    raise HTTPException(status_code=404, detail="Audit Factory UI not found")


@app.get("/api/audit-factory")
async def api_audit_factory(days: int = 7, date_from: Optional[str] = None, date_to: Optional[str] = None):
    from myorder_audit import run_audit_factory
    bkk_now = datetime.now(BKK_TZ)
    d_to = date_to or bkk_now.strftime("%Y-%m-%d")
    if date_from:
        d_from = date_from
    elif days >= 300:
        d_from = f"{bkk_now.year}-01-01"
    else:
        d_from = (bkk_now - timedelta(days=max(1, int(days)) - 1)).strftime("%Y-%m-%d")
    return await asyncio.to_thread(run_audit_factory, d_from, d_to)


@app.post("/api/audit-factory/telegram")
async def api_audit_factory_telegram(days: int = 7):
    from myorder_audit import run_audit_factory
    from autonomous_cfo_agent import _send_owner_tg
    bkk_now = datetime.now(BKK_TZ)
    d_to = bkk_now.strftime("%Y-%m-%d")
    d_from = f"{bkk_now.year}-01-01" if days >= 300 else (bkk_now - timedelta(days=max(1, int(days)) - 1)).strftime("%Y-%m-%d")
    fac = await asyncio.to_thread(run_audit_factory, d_from, d_to)
    s = fac["summary"]
    c = fac["counts"]
    lines = [
        f"🏭 <b>AUDIT FACTORY REPORT ({d_from} ถึง {d_to})</b>",
        f"✅ ส่งตรงกันจริง: <b>{s['matched_count']:,}/{s['tg_orders']:,} ({s['fulfillment_pct']}%)</b> | ยอด TG: ฿{s['tg_sales']:,}",
        f"🔥 เงินเสี่ยงรั่วด่วน: <b>฿{s['urgent_leak_baht']:,}</b>",
        f"🚨 โอนแล้วไม่เจอบิล MyOrder: <b>{c['paid_not_shipped']}</b>",
        f"🚨 พิมพ์ใบแล้วค้างไม่ส่ง >24ชม.: <b>{c['stuck_printed']}</b> | ไร้เลขพัสดุ: <b>{c['no_tracking_ghost']}</b>",
        f"🚨 ยอด MyOrder ขาดจริง: <b>{c['real_underpaid']}</b>",
        f"🚨 COD ค้างจ่าย >4วัน: <b>{c['cod_unpaid_overdue']}</b> | ตีกลับ: <b>{c['returned_or_cancelled']}</b>",
        f"📦 แยกส่ง 2 กล่อง: <b>{c['split_shipments']}</b> | ซ้ำเป๊ะ SKU: <b>{c['exact_dups_tg']}</b>",
    ]
    for x in (fac["buckets"]["paid_not_shipped"] or [])[:5]:
        lines.append(f"  💰 โอนตกหล่น: {x['order_date']} {x['customer_name']} ({x['phone']}) ฿{x['amount']:,}")
    for x in (fac["buckets"]["stuck_printed"] or [])[:5]:
        lines.append(f"  📦 ค้างส่ง: {x['order_date']} {x['customer_name']} ({x['tracking_no']}) ฿{x['amount']:,}")
    ok = await asyncio.to_thread(_send_owner_tg, "\n".join(lines))
    return {"ok": ok, "summary": s, "counts": c}


@app.post("/api/thaipost-cloud-sync")
async def api_thaipost_cloud_sync(force: bool = True):
    from thaipost_cloud_tracker import sync_active_parcels_from_thaipost
    return await asyncio.to_thread(sync_active_parcels_from_thaipost, force)


@app.post("/api/thaipost-token")
async def api_set_thaipost_token(payload: Dict[str, Any]):
    tok = str(payload.get("token") or "").strip()
    update_setting("THAIPOST_API_TOKEN", tok)
    return {"ok": True, "configured": bool(tok)}


@app.get("/api/stock-3way-audit")
async def api_stock_3way_audit(refresh: bool = False):
    from stock_3way_audit import run_stock_3way_audit
    return await asyncio.to_thread(run_stock_3way_audit, refresh)


@app.post("/api/stock-3way-audit/telegram")
async def api_stock_3way_audit_telegram(chat_id: Optional[str] = None):
    from stock_3way_audit import run_stock_3way_audit, format_stock_3way_telegram
    from telegram_notifier import _send_tg
    rep = await asyncio.to_thread(run_stock_3way_audit, True)
    msg = format_stock_3way_telegram(rep)
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    target = (chat_id or get_settings().get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "2146749969")).strip()
    ok = bool(tok and _send_tg(tok, target, msg))
    return {"ok": ok, "sent_to": target, "summary": rep.get("summary"), "red_flags": rep.get("red_flags")}


@app.get("/api/audit-factory/export-claim.xlsx")
async def api_export_myorder_claim_xlsx(year: int = 2026):
    """On-demand zero-disk 3-sheet Excel export: Returned COD 2.14% Claim + Urgent Delivery Issues + Staff Errors."""
    import io, sqlite3, openpyxl
    from fastapi.responses import StreamingResponse
    from myorder_audit import _get_fin_hub_path, run_audit_factory

    def _build_xlsx() -> bytes:
        d_from, d_to = f"{year}-01-01", f"{year}-12-31"
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        # Sheet 1: ALL Returned COD Parcels (2.14% Claim from MyOrder) — direct from SQLite (NO 60-item cap!)
        ws1 = wb.create_sheet("1_Claim_COD_2.14_Returns")
        ws1.append(["OrderDate", "TrackingNo", "Customer", "Phone", "COD_Amount", "COD_Fee_2.14_Claim", "Status"])
        con = sqlite3.connect(_get_fin_hub_path())
        con.row_factory = sqlite3.Row
        ret_rows = con.execute(
            "SELECT order_date, tracking_no, customer_name, phone, amount, parcel_status "
            "FROM myorder_sync WHERE order_date >= ? AND order_date <= ? AND parcel_status LIKE '%ตีกลับ%' "
            "ORDER BY order_date DESC",
            (d_from, d_to),
        ).fetchall()
        tot_cod, tot_fee = 0.0, 0.0
        for r in ret_rows:
            trk = str(r["tracking_no"] or "").upper()
            amt = float(r["amount"] or 0)
            fee = round(amt * 0.0214, 2) if trk.startswith("WA") and amt > 10 else 0.0
            tot_cod += amt if fee > 0 else 0.0
            tot_fee += fee
            ws1.append([r["order_date"], trk, r["customer_name"], r["phone"], amt, fee, r["parcel_status"]])
        ws1.append(["TOTAL COD CLAIM", "", f"{len(ret_rows)} rows", "", round(tot_cod, 2), round(tot_fee, 2), ""])

        # Sheet 2: Live At-Risk / Delivery Fail / At-Branch / Signed COD Unpaid (last 30d)
        ws2 = wb.create_sheet("2_Urgent_Followup_Gift")
        ws2.append(["OrderDate", "TrackingNo", "Customer", "Phone", "Amount", "Status", "PaymentStatus"])
        urg_rows = con.execute(
            "SELECT order_date, tracking_no, customer_name, phone, amount, parcel_status, payment_status "
            "FROM myorder_sync WHERE order_date >= date('now', '-30 day') AND ("
            "parcel_status LIKE '%ไม่สำเร็จ%' OR parcel_status LIKE '%ปัญหา%' OR parcel_status LIKE '%ถึงสาขาปลายทาง%' "
            "OR (parcel_status LIKE '%รับพัสดุ%' AND tracking_no LIKE 'WA%' AND payment_status NOT LIKE '%ชำระเงินแล้ว%')"
            ") ORDER BY order_date ASC"
        ).fetchall()
        for r in urg_rows:
            ws2.append([r["order_date"], r["tracking_no"], r["customer_name"], r["phone"], r["amount"], r["parcel_status"], r["payment_status"]])
        con.close()

        # Sheet 3: Staff Swaps + Underpaid + Stuck Printed (Full Year)
        fac = run_audit_factory(d_from, d_to)
        b = fac.get("buckets") or {}
        ws3 = wb.create_sheet("3_Staff_RedFlags")
        ws3.append(["Category", "OrderDate", "Customer", "Phone", "Amount", "TrackingNo", "Detail"])
        for cat, key in [("SWAP_COD_TRF", "payment_swaps"), ("UNDERPAID", "real_underpaid"), ("STUCK_48H", "stuck_printed"), ("GHOST_NO_TRK", "no_tracking_ghost"), ("TG_DUP", "exact_dups_tg")]:
            for x in (b.get(key) or []):
                ws3.append([cat, x.get("order_date") or x.get("date") or "", x.get("customer_name") or "", x.get("phone") or "", x.get("amount") or x.get("tg_amount") or 0, x.get("tracking_no") or "", x.get("parcel_status") or x.get("swap_type") or ""])

        # Sheet 4: Omni-Red-Flag Brain (Weird 1-5฿ COD/WB + Double Ship + Bad Phone + Off-Book MO)
        from omni_red_flag_brain import scan_omni_red_flags
        omni = scan_omni_red_flags(_get_fin_hub_path(), d_from, d_to)
        ob = omni.get("buckets") or {}
        ws4 = wb.create_sheet("4_Omni_WeirdAmt_Dup_BadPh")
        ws4.append(["Category", "OrderDate", "Customer", "Phone", "Amount_or_Sum", "TrackingNo", "Reason"])
        for cat, key in [
            ("WEIRD_COD_1_499B", "weird_cod_low"),
            ("DOUBLE_SHIP_SAME_DAY", "double_ship_same_day"),
            ("WEIRD_WB_0_50B_NONBRANCH", "weird_wb_suspicious"),
            ("BAD_PHONE_OR_BLANK", "bad_phone_or_blank"),
            ("OFFBOOK_MO_NO_TG_RECENT", "offbook_myorder_no_tg"),
        ]:
            rows_cat = ob.get(key) or []
            if key == "offbook_myorder_no_tg":
                rows_cat = [r for r in rows_cat if str(r.get("order_date") or "") >= f"{year}-11-01"]
            for x in rows_cat:
                trk = x.get("tracking_no") or ", ".join(x.get("trackings") or [])
                amt_v = x.get("amount") if x.get("amount") is not None else (x.get("mo_sum") or 0)
                ws4.append([cat, x.get("order_date") or "", x.get("customer_name") or "-", x.get("phone") or "", amt_v, trk, x.get("reason") or ""])

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    data = await asyncio.to_thread(_build_xlsx)
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="MYORDER_AUDIT_CLAIM_{year}.xlsx"'},
    )


