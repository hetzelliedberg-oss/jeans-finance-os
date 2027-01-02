"""Deterministic guards (no LLM): kill wrong mixed-basket prices, phantom prices, AI disclosure, repeats; yield to human admin."""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

ADMIN_YIELD_SEC = 90  # Brief 90s yield when human admin/girlfriend is actively typing mid-chat (prevents collision like Anong/Ro Han/Nicky while still instant on new chats)
MULTI_COLOR_RE = re.compile(r"XRP70|สี่ส่วน|สีฟ้า.*สีดำ|สีดำ.*สีฟ้า|2\s*สี|สองสี", re.I)
ANOTHER_COLOR_RE = re.compile(r"(รับเพิ่ม|เอาเพิ่ม|จัดเพิ่ม)?อีกสี")
FAKE_PHOTO_PROMISE_RE = re.compile(r"(ส่งรูป|ส่งแบบ|ส่งภาพ).{0,20}(ให้ชม|ให้ดู|ในแชท|ให้ใหม่)")
FAKE_OOS_RE = re.compile(r"(ของหมดเกลี้ยง|หมดเกลี้ยง|หมดสต็อก)")
FAKE_SKIRT_LEN_RE = re.compile(r"(ความยาว|ยาว).{0,15}(1[6-9]|2[0-4])\s*(ถึง|-|–)?\s*(2[0-5])?\s*นิ้ว")
FAKE_LIVE_RE = re.compile(r"โปรไลฟ์สด")
FAKE_HEM_FEE_RE = re.compile(r"(ค่าช่างตัดขา|ค่าตัดขา|ตัดขา.{0,12}\d+\s*บาท)")
FAKE_BACK_LACE_RE = re.compile(r"(ทั้งด้านหน้า.{0,10}ด้านหลัง|ด้านหลัง.{0,10}(ฉลุ|ปัก)|ฉลุรอบตัว|ปักรอบตัว)")
STD_PRICES = {990, 999, 1090, 1100, 1190, 1290, 1390, 1590, 1999, 2100, 2200, 2300, 2380, 2400}
_SYS_ADMIN = re.compile(
    r"ทำเครื่องหมายคำสั่งซื้อ|คุณร้องขอไป|You marked the order|marked the order|"
    r"Clearance\s*SALE|ลดพิเศษ\s*\d+|สั่งซื้อเพียง\s*1[\-\–]2\s*วัน|เอวเท่าไรคะพี่|เอวเท่าไหร่คะพี่|"
    r"ตอบกลับโฆษณา|สวัสดีค่า\s*เห็นพี่เม้นมา|กำลังตอบกลับความคิดเห็น|ความยาว\s*\d+\s*นิ้ว",
    re.I,
)
_DISCLOSE = re.compile(r"ขออภัย.{0,20}(AI|ai|อัตโนมัติ)|ข้อความอัตโนมัติ|AI ช่วยตอบ|ai ตอบ|ตอบโดย\s*AI", re.I)
_PAIR = re.compile(r"2,?100|2,?400|2,?380|1,?999|1\s*แถม\s*1")
_LONG = re.compile(r"ขา\s*ยาว|ยาวหนึ่ง|ยาว\s*1\b")
_SHORT = re.compile(r"ขา\s*สั้น|สั้นหนึ่ง|สี่ส่วน|สั้น\s*1\b")
_PRICE = re.compile(r"(?<![\d/:.])(\d{1,2},\d{3}|\d{3,4})\s*(?:฿|บาท|บ\b)")
_THAI_BAD_PRICE = re.compile(r"(?:เก้าสิบเก้า|ห้าสิบ|ร้อย|สองร้อย|สามร้อย|สี่ร้อย|ห้าร้อย|หกร้อย|เจ็ดร้อย|แปดร้อย)\s*บาท")
_HYPE_WORDS = re.compile(r"ลดกระหน่ำ|เซลล์กระหน่ำ|ลดจุกๆ|ลดราคาถล่มทลาย")
_SHIRT_OOS_UPSELL = re.compile(r"(?:รับ|เพิ่ม|จับ|คู่|เซ็ต|เซต|แถม|พ่วง).{0,14}เสื้อ|เสื้อ(?:เข้าเซ็ต|เข้าเซต|เข้าชุด|ใส่คู่|ยืด)|เพิ่มแค่\s*300")
_FAKE_PHOTO = re.compile(r"ส่งรูป(?:งานจริง|สินค้า|เพิ่มเติม|ให้ดู|ทรง|สี).{0,20}(?:ให้ดู|เลย|นะคะ|ค่ะ)|สนใจดูรูป.{0,20}เพิ่มเติม")
_UNAUTH_DISCOUNT = re.compile(r"จัดราคาพิเศษ|ให้ราคาพิเศษ|ลดพิเศษให้|ลดให้เลย|ราคาพิเศษ.{0,12}ให้เลย|1,?998", re.I)
_SKU_CODE_RE = re.compile(r"\b(?:XRP|AR|JA|XP)\s*\d{1,3}[A-Z]?\b", re.I)
_SKU_PREFIX_RE = re.compile(r"(?:รหัส|รุ่น|ตัว)?\s*\b(?:XRP|AR|JA|XP)\s*\d{1,3}[A-Z]?\b", re.I)
_ADMIN_OOS_RE = re.compile(r"หมดค่ะ|หมดคะ|หมดค่า|หมดแล้ว|หมดสต็อก|หมดสต็อค|ไม่มีไซส์|ไม่มีของ|ขายหมด|ของหมด|ไซส์.{0,12}หมด|สี.{0,12}หมด", re.I)
_CLAIM_INSTOCK_HOLD_RE = re.compile(r"พร้อมส่ง|มีของ|มีครบ|ล็อก(?:ไซส์|ตัว|ไว้|ให้)|กั๊ก(?:ไว้|ให้)?|เก็บ(?:ไซส์|ตัว|ไว้)ให้|จัดไซส์", re.I)


def _dt(s: Any) -> Optional[datetime]:
    try:
        t = str(s).replace("Z", "+00:00").replace("+0000", "+00:00")
        d = datetime.fromisoformat(t)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def seconds_since_human_admin(messages: List[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[float]:
    now = now or datetime.now(timezone.utc)
    for m in reversed(messages or []):
        if m.get("sender_role") == "admin" and not _SYS_ADMIN.search(m.get("text") or ""):
            d = _dt(m.get("created_at"))
            return (now - d).total_seconds() if d else None
    return None


def guard_bubbles(messages: List[Dict[str, Any]], bubbles: List[str]) -> Tuple[List[str], List[str]]:
    reasons: List[str] = []
    recent = " ".join((m.get("text") or "") for m in (messages or [])[-12:])
    _dts = [_dt(m.get("created_at")) for m in (messages or []) if _dt(m.get("created_at"))]
    _latest_dt = max(_dts) if _dts else None
    if _latest_dt:
        _cur_msgs = [m for m in (messages or []) if not _dt(m.get("created_at")) or (_latest_dt - _dt(m.get("created_at"))).total_seconds() <= 12 * 3600]
    else:
        _cur_msgs = (messages or [])[-12:]
    chat_cur = " ".join((m.get("text") or "") for m in _cur_msgs)
    chat_all = chat_cur
    seen = {int(n.replace(",", "")) for n in _PRICE.findall(chat_cur)}
    prev_bot = {re.sub(r"\s+", "", m.get("text") or "") for m in (messages or [])[-14:] if m.get("sender_role") == "bot"}
    mixed = bool(_LONG.search(recent) and _SHORT.search(recent))
    has_multi_color = bool(MULTI_COLOR_RE.search(chat_cur))
    human_cur = " ".join((m.get("text") or "") for m in _cur_msgs if m.get("sender_role") in ("customer", "admin"))
    seen_skus = {re.sub(r"\s+", "", s).upper() for s in _SKU_CODE_RE.findall(human_cur)}
    admin_said_oos = any(
        m.get("sender_role") == "admin"
        and not _SYS_ADMIN.search(m.get("text") or "")
        and _ADMIN_OOS_RE.search(m.get("text") or "")
        for m in _cur_msgs
    )
    # CIRCUIT BREAKER #1: POST-SALE CLOSED LOCK (24h)
    # If an order was ALREADY closed in the last 24h (even via Meta's "ทำเครื่องหมายคำสั่งซื้อว่าชำระเงินแล้ว/จัดส่งแล้ว"
    # or admin "สรุปออเดอร์การสั่งซื้อ" / "รับยอด"), BLOCK ALL sales pitches unless customer explicitly asks to buy MORE!
    _CLOSED_ORDER_RE = re.compile(
        r"(สรุปออเดอร์การสั่งซื้อ|สรุปรายการสั่งซื้อ|รับยอดโอน|รับยอดค่ะ|รับยอดคะ|"
        r"ทำเครื่องหมายคำสั่งซื้อว่าชำระเงินแล้ว|ทำเครื่องหมายคำสั่งซื้อว่าจัดส่งแล้ว|"
        r"marked the order as paid|marked the order as dispatched|marked the order as shipped|"
        r"ส่งการชำระเงินจำนวน|แจ้งเลขพัสดุ)",
        re.I,
    )
    _NEW_ADDON_BUY_RE = re.compile(r"(สั่งเพิ่ม|ซื้อเพิ่ม|เอาเพิ่ม|รับเพิ่ม|เอาอีกตัว|รับอีกตัว|สั่งอีกตัว|สั่งใหม่)", re.I)
    _last_closed_idx = -1
    for _idx, _m in enumerate(messages or []):
        _mt = _m.get("text") or ""
        if _CLOSED_ORDER_RE.search(_mt):
            _mdt = _dt(_m.get("created_at"))
            if (not _latest_dt) or (not _mdt) or (_latest_dt - _mdt).total_seconds() <= 24 * 3600:
                _last_closed_idx = _idx
    if _last_closed_idx >= 0:
        _after_close_cust = " ".join(
            (m.get("text") or "")
            for m in (messages or [])[_last_closed_idx + 1 :]
            if m.get("sender_role") == "customer"
        )
        if not _NEW_ADDON_BUY_RE.search(_after_close_cust):
            _SALES_PITCH_AFTER_CLOSE_RE = re.compile(
                r"(โอนหรือปลายทาง|ปลายทางหรือโอน|รับเป็นโอน|รับไซส์|รับกี่ตัว|รับ\s*1\s*ตัว|จัดคู่\s*2|"
                r"รับเพิ่มอีก|สลับใส่|พิมพ์ชื่อ|แจ้งชื่อ|แจ้งเอว|ที่อยู่เดิม|เก็บปลายทางเหมือนเดิม|ล็อกไซส์|ส่งฟรี\s*EMS)",
                re.I,
            )
            if any(_SALES_PITCH_AFTER_CLOSE_RE.search(b or "") for b in (bubbles or [])):
                return [], ["drop:post_sale_already_closed_24h"]

    # CIRCUIT BREAKER #2: ANTI-SPAM CONSECUTIVE BOT CAP (max 3 consecutive bot bubbles within 30 min without customer reply)
    _consec_bot_30m = 0
    for _m in reversed(messages or []):
        if _m.get("sender_role") == "customer":
            break
        if _m.get("sender_role") == "bot":
            _mdt = _dt(_m.get("created_at"))
            if (not _latest_dt) or (not _mdt) or (_latest_dt - _mdt).total_seconds() <= 30 * 60:
                _consec_bot_30m += 1
    if _consec_bot_30m >= 3:
        return [], ["drop:bot_spam_burst_cap_30m"]

    # Yield 100% if human admin recently intervened with an explicit pause/takeover phrase in the last 6 messages
    _recent_admin_txt = " ".join(
        (m.get("text") or "")
        for m in (messages or [])[-6:]
        if m.get("sender_role") == "admin" and not _SYS_ADMIN.search(m.get("text") or "")
    )
    if re.search(r"(เดี๋ยวรอก่อน|รอแปบ|รอแป๊บ|เอไอตอบ|AI\s*ตอบ)", _recent_admin_txt, re.I):
        return [], ["drop:human_admin_takeover_or_closed"]

    # Check if customer explicitly declined upsell ("ตัวเดียวค่ะ / ยังไม่มีตัวไหนถูกใจ") in last 4 customer messages
    _recent_cust_txt = " ".join(
        (m.get("text") or "")
        for m in (messages or [])[-6:]
        if m.get("sender_role") == "customer"
    )
    _cust_wants_single_only = bool(re.search(r"(ตัวเดียว|เอา\s*1\s*ตัว|รับ\s*1\s*ตัว|ยังไม่.*ถูกใจ|ยังไม่มีตัวไหนถูกใจ|ขอตัวเดียว|ลองตัวเดียว)", _recent_cust_txt))
    _recent_page_8 = " ".join((m.get("text") or "") for m in (messages or [])[-8:] if m.get("sender_role") in ("bot", "admin"))
    _already_asked_pay = bool(re.search(r"(โอนหรือปลายทาง|ปลายทางหรือโอน|โอนหรือเก็บปลายทาง)", _recent_page_8))
    _already_said_old_addr = bool(re.search(r"(ที่อยู่เดิม|ส่งที่เดิม)", _recent_page_8))
    _already_upsold = bool(re.search(r"(รับเพิ่มอีก|จัดคู่\s*2\s*ตัว|คู่\s*2\s*ตัว|สลับใส่|อีก\s*3\s*ตัว)", _recent_page_8))
    _already_apologized_oos = bool(re.search(r"(ไม่มีไซส์รองรับ|ขออภัย.*ไม่มีไซส์|ใหญ่สุด.*4XL)", _recent_page_8))

    out: List[str] = []
    for b in bubbles or []:
        if _UNAUTH_DISCOUNT.search(b):
            reasons.append("drop:unauthorized_discount")
            continue
        if admin_said_oos and _CLAIM_INSTOCK_HOLD_RE.search(b):
            reasons.append("drop:admin_already_said_oos")
            continue
        b_skus = {re.sub(r"\s+", "", s).upper() for s in _SKU_CODE_RE.findall(b)}
        if b_skus and not b_skus.issubset(seen_skus):
            if seen_skus:
                reasons.append("drop:unseen_sku_hallucination")
                continue
            b = _SKU_PREFIX_RE.sub("รุ่นนี้", b)
            b = re.sub(r"(รุ่นนี้\s*){2,}", "รุ่นนี้ ", b)
            b = re.sub(r"\s{2,}", " ", b).strip()
            reasons.append("fix:strip_hallucinated_sku")
        if _DISCLOSE.search(b):
            reasons.append("drop:ai_disclosure")
            continue
        if FAKE_PHOTO_PROMISE_RE.search(b):
            reasons.append("drop:fake_photo_promise")
            continue
        if FAKE_SKIRT_LEN_RE.search(b) and ("กระโปรง" in chat_all or "กระโปรง" in b):
            reasons.append("drop:fake_short_skirt_length")
            continue
        if FAKE_LIVE_RE.search(b) and "ไลฟ์" not in chat_all:
            reasons.append("drop:fake_live_promo")
            continue
        if FAKE_HEM_FEE_RE.search(b):
            reasons.append("drop:fake_hem_fee")
            continue
        if FAKE_BACK_LACE_RE.search(b):
            reasons.append("drop:fake_back_lace")
            continue
        if "บรรทัดทอง" in b and "บรรทัดทอง" not in chat_all:
            reasons.append("drop:unasked_banthatthong")
            continue
        # Deterministic Cross-Price Lock: NEVER quote 1090/1390/2100 on a 1290-only thread (Supharak/Berry PM fix), or 1290/1590/2400 on a 1090-only thread!
        recent_p = {int(n.replace(",", "")) for n in _PRICE.findall(recent)}
        has_1290_only = (1290 in recent_p) and (1090 not in recent_p) and not bool(MULTI_COLOR_RE.search(recent))
        has_1090_only = (1090 in recent_p) and (1290 not in recent_p)
        if has_1290_only and re.search(r"1,?090|1,?390|2,?100", b):
            reasons.append("drop:wrong_1090_promo_on_1290_post")
            continue
        if has_1090_only and re.search(r"1,?290|1,?590|2,?400", b):
            reasons.append("drop:wrong_1290_promo_on_1090_post")
            continue
        if (999 in recent_p) and (990 not in recent_p) and re.search(r"(?<!\d)990(?!\d)", b):
            b = re.sub(r"(?<!\d)990(?!\d)", "999", b)
            reasons.append("fix:990_to_999")
        if FAKE_OOS_RE.search(b) and "เสื้อ" not in b and "หมด" not in chat_all and "เหลือเพียง" not in chat_all:
            reasons.append("drop:fake_out_of_stock")
            continue
        if not has_multi_color and ANOTHER_COLOR_RE.search(b):
            b = ANOTHER_COLOR_RE.sub(lambda m: (m.group(1) or "") + "อีกรุ่น", b)
            reasons.append("fix:single_color_to_model")
        if mixed and _PAIR.search(b):
            reasons.append("drop:mixed_basket_pair_price")
            continue
        bad = [p for p in (int(n.replace(",", "")) for n in _PRICE.findall(b)) if 500 <= p <= 6000 and p not in STD_PRICES and p not in seen]
        if bad:
            reasons.append(f"drop:phantom_price_{bad[0]}")
            continue
        if _THAI_BAD_PRICE.search(b):
            reasons.append("drop:thai_word_bad_price")
            continue
        if _HYPE_WORDS.search(b):
            b = _HYPE_WORDS.sub("ราคาพิเศษ", b)
            reasons.append("fix:strip_hype_words")
        if _SHIRT_OOS_UPSELL.search(b) and "หมด" not in b:
            b = "รับเพิ่มอีกรุ่นไว้สลับใส่รอบเดียวกันไหมคะ ส่งฟรีพร้อมกันคุ้มกว่าเยอะเลยค่ะ"
            reasons.append("fix:block_shirt_oos_upsell")
        if _FAKE_PHOTO.search(b):
            reasons.append("drop:fake_photo_promise")
            continue
        # Clean accidental duplicated Thai words ("สวยเนี๊ยบสวยเนี๊ยบ")
        b = re.sub(r"([\u0E00-\u0E7F]{3,12})\1", r"\1", b).replace("ประณีนิดนึง", "ประมาณกี่นิ้ว")
        if re.sub(r"\s+", "", b) in prev_bot:
            reasons.append("drop:repeat")
            continue
        # Anti-robotic semantic loop guard: NEVER repeat already-sent closing/upsell/old-address/OOS tropes!
        if _already_apologized_oos and re.search(r"(ไม่มีไซส์รองรับ|ขออภัย.*ไม่มีไซส์|ใหญ่สุด.*4XL)", b):
            reasons.append("drop:repeat_oos_apology")
            continue
        if _cust_wants_single_only and re.search(r"(รับเพิ่มอีก|จัดคู่\s*2|คู่\s*2\s*ตัว|สลับใส่|เอาตัวไหนเพิ่ม|ซักอีก\s*\d\s*ตัว|ตัวเดียวเองหรอ)", b):
            reasons.append("drop:pushy_upsell_after_single_choice")
            continue
        if _already_upsold and re.search(r"(รับเพิ่มอีก|จัดคู่\s*2|คู่\s*2\s*ตัว|สลับใส่|ตัวเดียวเองหรอ)", b):
            reasons.append("drop:repeat_upsell")
            continue
        if _already_asked_pay and not re.search(r"(โอน|ปลายทาง|cod)", _recent_cust_txt, re.I) and re.search(r"(โอนหรือปลายทาง|ปลายทางหรือโอน|โอนหรือเก็บปลายทาง)", b):
            reasons.append("drop:repeat_pay_question")
            continue
        if _already_said_old_addr and not re.search(r"(ที่อยู่|ส่งที่)", _recent_cust_txt) and re.search(r"(ที่อยู่เดิม|ส่งที่เดิม)", b):
            reasons.append("drop:repeat_old_address")
            continue
        # Semantic anti-repeat: if bot/admin ALREADY stated the exact length ("39 นิ้ว" / "40 นิ้ว") or "ทรงกระบอกกลาง" in the last 6 messages and customer didn't ask again, drop!
        _last_role = (messages or [{}])[-1].get("sender_role") if messages else ""
        if _last_role in ("bot", "admin"):
            _recent_page_txt = " ".join((m.get("text") or "") for m in (messages or [])[-6:] if m.get("sender_role") in ("bot", "admin"))
            _dup_fact = False
            for _fact_re in (r"(?:ยาว|ความยาว).{0,10}(39|40|34|35)\s*นิ้ว", r"ทรงกระบอกกลาง", r"หน้าร้านที่เซ็นทรัลโคราชมีรุ่น"):
                if re.search(_fact_re, b) and re.search(_fact_re, _recent_page_txt):
                    _dup_fact = True
                    break
            if _dup_fact:
                reasons.append("drop:semantic_repeat_followup")
                continue
        out.append(b)
    if mixed and "drop:mixed_basket_pair_price" in reasons and not out:
        out = ["ขายาวหนึ่งตัวกับขาสั้นหนึ่งตัว ราคารวมตามราคาแต่ละรุ่นเลยนะคะพี่", "เดี๋ยวแอดมินสรุปยอดรวมและโปรพิเศษให้อีกทีค่ะ ส่งฟรี EMS รอบพรุ่งนี้เลย"]
    return out, reasons


_HIGH_STAKES_RE = re.compile(
    r"(?:\d{3,4}|บาท|โปร|ลด|ไซส์|ไซด์|เอว|สะโพก|เสื้อ|เซต|โอน|ปลายทาง|ที่อยู่|[2-6]?\s*XL)",
    re.IGNORECASE,
)


def ai_critic_check_and_rewrite(
    messages: List[Dict[str, Any]],
    proposed_bubbles: List[str],
    ad_context: str = "",
    is_followup: bool = False,
) -> Tuple[List[str], str]:
    """Token-efficient AI-Checks-AI Critic Loop:
    Runs ONLY on high-stakes replies (prices, sizes, promos, closing, or follow-ups).
    Verifies context accuracy, blocks polite-decline/claim chats, and rewrites mistakes before sending.
    """
    import json
    import os
    import requests

    if not proposed_bubbles or os.getenv("DISABLE_AI_CRITIC", "false").lower() == "true":
        return proposed_bubbles, ""

    joined_prop = " ".join(proposed_bubbles)
    if (not is_followup) and (not _HIGH_STAKES_RE.search(joined_prop)):
        return proposed_bubbles, ""

    keys = [
        k.strip()
        for k in (
            os.getenv("GEMINI_API_KEY", ""),
            os.getenv("GEMINI_API_KEY_2", ""),
            os.getenv("GEMINI_API_KEY_3", ""),
        )
        if k and k.strip()
    ]
    if not keys:
        return proposed_bubbles, ""

    convo = []
    for m in (messages or [])[-8:]:
        role = "ลูกค้า" if m.get("sender_role") == "customer" else "เพจ"
        t = (m.get("text") or "").strip()
        if t:
            convo.append(f"{role}: {t[:220]}")
    if not convo:
        return proposed_bubbles, ""

    prompt = (
        "คุณคือ AI Critic ตรวจคำตอบของ Sales AI ร้าน Jeans Around ก่อนส่งให้ลูกค้า ตอบเป็น JSON เท่านั้น:\n"
        '{"pass": true/false, "block": true/false, "issue": "เหตุผลสั้นๆ", "fixed_bubbles": ["ประโยคที่แก้แล้ว"]}\n'
        "เช็ก 5 กฎเหล็ก:\n"
        "1. ถ้าลูกค้าปฏิเสธแล้ว (เช่น ยังไม่สั่ง, ไม่ค่ะ, งบไม่พอ, ยาวไปไม่เอา, รำคาญ) หรือแจ้งส่งของผิด/เคลม → pass=false, block=true ทันที!\n"
        "2. ห้ามมั่วราคา/โปรไม่ตรงกับแอดหรือที่เพจเคยบอกด้านบน (ถ้าไม่มั่นใจราคาให้เลี่ยงระบุตัวเลข)\n"
        "3. ห้ามเสนอขาย 'เสื้อ' หรือ 'เซตเสื้อ+กางเกง' เด็ดขาด (เสื้อหมดสต็อก! อัพเซลได้เฉพาะกางเกง 2 ตัว)\n"
        "4. อ่านบริบทไซส์/เอว/สะโพกให้ถูก (เช่น '3 XL' = 3XL) และห้ามถามซ้ำสิ่งที่ลูกค้าเพิ่งบอกไปแล้ว\n"
        "5. ถ้าคำตอบดีและปลอดภัยอยู่แล้ว → pass=true, block=false, fixed_bubbles=[]\n\n"
        f"บริบทแอด: {(ad_context or '')[:220]}\n"
        f"แชทล่าสุด:\n" + "\n".join(convo) + "\n\n"
        f"คำตอบที่ Sales AI กำลังจะส่ง ({'FOLLOWUP' if is_followup else 'REPLY'}):\n"
        + json.dumps(proposed_bubbles, ensure_ascii=False)
    )
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json", "maxOutputTokens": 280},
    }
    for api_key in keys:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": str(api_key).strip()},
                json=payload,
                timeout=6,
            )
            if r.status_code != 200:
                continue
            raw = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text") or ""
            verdict = json.loads(raw)
            if not isinstance(verdict, dict):
                return proposed_bubbles, ""
            if verdict.get("block") is True:
                return [], f"CRITIC_BLOCK: {verdict.get('issue') or 'blocked'}"
            if verdict.get("pass") is False:
                fixed = [str(x).strip() for x in (verdict.get("fixed_bubbles") or []) if str(x).strip()]
                if fixed:
                    return fixed[:3], f"CRITIC_FIXED: {verdict.get('issue') or 'rewritten'}"
            return proposed_bubbles, ""
        except Exception:
            continue
    return proposed_bubbles, ""
