"""Order Extractor, AI Draft Approver, Telegram Billing Formatter & 3-Enter Confirmation."""

import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
import requests
from typing import Any, Dict, List, Optional, Tuple

from db import (
    check_is_returning_customer,
    get_latest_order_by_psid,
    get_next_daily_bill_no,
    get_order_by_id,
    save_order,
    update_order_by_id,
    upsert_customer_crm,
)
from grill_engine import PHONE_RE
from meta_client import meta_client

SKU_RE = re.compile(r"\b(XRP\s*\d+|AR\s*\d+|JA\s*\d+)\b", re.IGNORECASE)
SIZE_RE = re.compile(r"\b([2-6]\s*XL|XL|L|M)\b", re.IGNORECASE)
ZIPCODE_RE = re.compile(r"(?<!\d)([1-9]\d{4})(?!\d)")
BKK_TZ = timezone(timedelta(hours=7))


def format_phone_thai(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10 and digits.startswith("0"):
        return f"{digits[:3]}-{digits[3:]}"
    return (phone or "").strip()


def extract_zipcode_and_clean_address(address: str) -> Tuple[str, str]:
    raw = (address or "").strip()
    if not raw:
        return "", ""
    matches = ZIPCODE_RE.findall(raw)
    zipcode = matches[-1] if matches else ""
    cleaned = raw
    if zipcode:
        cleaned = re.sub(rf"(?:รหัสไปรษณีย์|รหัส\s*[:：]?|ปณ\.?)\s*{zipcode}\b", "", cleaned)
        cleaned = re.sub(rf"\b{zipcode}\b", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,-\n\t")
    return zipcode, cleaned


def format_shop_order_block(
    order: Dict[str, Any],
    bill_no: Optional[int] = None,
    admin_name: Optional[str] = None,
) -> str:
    amt = int(order.get("amount") or 0)
    pm = (order.get("payment_method") or "ปลายทาง").strip()
    is_transfer = pm == "โอน"
    transfer_line = f"โอน : {amt}" if is_transfer and amt > 0 else "โอน :"
    cod_line = f"ปลายทาง : {amt}" if (not is_transfer) and amt > 0 else "ปลายทาง :"

    zipcode = (order.get("zipcode") or "").strip()
    address = (order.get("address") or "").strip()
    if not zipcode and address:
        zipcode, address = extract_zipcode_and_clean_address(address)

    phone_fmt = format_phone_thai(order.get("phone") or "")
    fb_name = (order.get("fb_name") or "").strip()
    recipient_name = (order.get("recipient_name") or "").strip()
    items = (order.get("items") or "").strip()
    if items in ("ยีนส์ปักฉลุ/รอระบุไซส์", "รอระบุรุ่น/ไซส์", "รอระบุไซส์"):
        items = ""
    adm = (admin_name or order.get("admin_name") or "").strip()
    is_ret = bool(order.get("is_returning"))

    header_parts = []
    if bill_no and int(bill_no) > 0:
        header_parts.append(f"{int(bill_no)}.")
    if is_ret:
        header_parts.append("ลูกค้าเก่า**")
    header_line = (" ".join(header_parts) + "\n\n") if header_parts else ""

    is_ig = str(order.get("branch") or "").upper() == "IG"
    social_line = f"IG : {fb_name}" if is_ig else f"facebook : {fb_name}"
    page_line = "เพจ : IG jeans_aroundflower" if is_ig else "เพจ : Jeans around ยีนส์แฟชั่นพร้อมส่ง"

    return (
        f"{header_line}"
        f"สรุปออเดอร์การสั่งซื้อ\n"
        f"จำนวน : {items}\n"
        f"{transfer_line}\n"
        f"{cod_line}\n"
        f"ชื่อ : {recipient_name}\n"
        f"ที่อยู่ : {address}\n"
        f"รหัส : {zipcode}\n"
        f"เบอร์ : {phone_fmt}\n"
        f"{social_line}\n"
        f"admin : {adm}\n"
        f"{page_line}"
    )


def format_customer_chat_summary(order: Dict[str, Any]) -> str:
    """Strict fact-data order summary block sent directly into the customer's FB chat (blank if missing, zero guessing)."""
    amt = int(order.get("amount") or 0)
    pm = (order.get("payment_method") or "").strip()
    transfer_line = f"โอน : {amt}" if pm == "โอน" and amt > 0 else "โอน :"
    cod_line = f"ปลายทาง : {amt}" if pm == "ปลายทาง" and amt > 0 else "ปลายทาง :"
    zipcode = (order.get("zipcode") or "").strip()
    address = (order.get("address") or "").strip()
    if not zipcode and address:
        zipcode, address = extract_zipcode_and_clean_address(address)
    phone_fmt = format_phone_thai(order.get("phone") or "")
    recipient_name = (order.get("recipient_name") or "").strip()
    items = (order.get("items") or "").strip()
    if items in ("ยีนส์ปักฉลุ/รอระบุไซส์", "รอระบุรุ่น/ไซส์", "รอระบุไซส์"):
        items = ""
    return (
        f"สรุปออเดอร์การสั่งซื้อ\n"
        f"จำนวน : {items}\n"
        f"{transfer_line}\n"
        f"{cod_line}\n"
        f"ชื่อ : {recipient_name}\n"
        f"ที่อยู่ : {address}\n"
        f"รหัส : {zipcode}\n"
        f"เบอร์ : {phone_fmt}\n\n"
        f"รบกวนพี่ตรวจสอบรายละเอียดให้หนูอีกทีนะคะ ถ้าถูกต้องครบถ้วนเตรียมแพ็กจัดส่งฟรี EMS ให้เลยค่า 🙏"
    )


def extract_order_from_image_or_text(
    image_b64: Optional[str] = None,
    mime_type: str = "image/jpeg",
    raw_text: str = "",
    channel: str = "IG",
) -> Dict[str, Any]:
    """Use Gemini 2.5 Flash Vision to extract a complete shop order block from ANY screenshot/photo (IG DM, slip, address) or pasted text."""
    keys = [
        k.strip()
        for k in (
            os.getenv("GEMINI_API_KEY", ""),
            os.getenv("GEMINI_API_KEY_2", ""),
            os.getenv("GEMINI_API_KEY_3", ""),
        )
        if k and k.strip()
    ]
    ch = (channel or "IG").upper()
    base_order: Dict[str, Any] = {
        "psid": f"{ch}_MANUAL_{int(time.time())}",
        "fb_name": "",
        "recipient_name": "",
        "phone": "",
        "address": (raw_text or "").strip(),
        "zipcode": "",
        "items": "",
        "payment_method": "โอน" if "โอน" in (raw_text or "") else ("ปลายทาง" if "ปลายทาง" in (raw_text or "") else ""),
        "amount": 0,
        "branch": ch,
        "ad_name": f"{ch}_UPLOAD",
        "is_returning": False,
        "admin_name": "miw",
    }
    if raw_text:
        m_ph = PHONE_RE.search(raw_text)
        if m_ph:
            base_order["phone"] = format_phone_thai(m_ph.group(0))
        zc, clean_a = extract_zipcode_and_clean_address(raw_text)
        base_order["zipcode"] = zc
        base_order["address"] = clean_a

    if keys and (image_b64 or (raw_text and raw_text.strip())):
        prompt = (
            "คุณคือระบบแกะออเดอร์ร้าน Jeans Around จากรูปภาพ (แคปแชท IG / รูปที่อยู่ / สลิปโอนเงิน) และ/หรือข้อความ\n"
            "กฎเหล็ก Fact Data: ห้ามเดา ห้ามแต่งข้อมูลเองเด็ดขาด! ถ้าช่องไหนไม่ปรากฏในรูปหรือข้อความ ให้ส่งค่าว่าง \"\" (หรือ 0 สำหรับ amount) เท่านั้น\n"
            "จงสกัดข้อมูลเป็น JSON:\n"
            "- items: รหัสสินค้าและไซส์ที่เห็นจริง เช่น XRP66/4XL หรือ XRP70ฟ้า/XL (ถ้าไม่มีให้ส่ง \"\")\n"
            "- payment_method: 'โอน' (ถ้าเห็นสลิปโอนเงิน/คำว่าโอน) หรือ 'ปลายทาง' (ถ้าเห็นคำว่าปลายทาง/COD) ถ้าไม่ระบุให้ส่ง \"\"\n"
            "- amount: ยอดเงินตัวเลขจำนวนเต็ม (บาท) ที่เห็นจริงจากสลิปหรือแชท (ถ้าไม่ระบุให้ส่ง 0 ห้ามเดา)\n"
            "- recipient_name: ชื่อ-นามสกุลผู้รับ (แยกจากที่อยู่ให้สะอาด ถ้าไม่มีส่ง \"\")\n"
            "- address: ที่อยู่จัดส่งเต็มๆ ตัดชื่อผู้รับ เบอร์โทร และรหัสไปรษณีย์ 5 หลักออก (ถ้าไม่มีส่ง \"\")\n"
            "- zipcode: รหัสไปรษณีย์ 5 หลัก (ถ้าไม่มีส่ง \"\")\n"
            "- phone: เบอร์โทร 10 หลัก รูปแบบ 0XX-XXXXXXX (ถ้าไม่มีส่ง \"\")\n"
            "- fb_name: ชื่อแอคเคานต์ IG หรือชื่อ Facebook ของลูกค้าที่เห็นด้านบนแชท (ถ้าไม่มีส่ง \"\")\n"
        )
        parts: List[Dict[str, Any]] = [{"text": prompt}]
        if raw_text and raw_text.strip():
            parts.append({"text": f"ข้อความที่แนบมา:\n{raw_text.strip()[:2500]}"})
        if image_b64:
            clean_b64 = image_b64.split(",", 1)[-1].strip()
            parts.append({"inline_data": {"mime_type": mime_type or "image/jpeg", "data": clean_b64}})

        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json", "maxOutputTokens": 500},
        }
        for api_key in keys:
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    params={"key": api_key},
                    json=payload,
                    timeout=18,
                )
                if r.status_code != 200:
                    continue
                cand = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text") or ""
                parsed = json.loads(cand)
                if not isinstance(parsed, dict):
                    continue
                for fld in ("items", "recipient_name", "address", "zipcode", "phone", "fb_name"):
                    val = str(parsed.get(fld) or "").strip()
                    if val and val.lower() not in ("null", "none", "n/a", "-"):
                        base_order[fld] = val
                if parsed.get("payment_method") in ("โอน", "ปลายทาง"):
                    base_order["payment_method"] = parsed["payment_method"]
                try:
                    ai_amt = int(float(str(parsed.get("amount") or "0").replace(",", "").strip()))
                    if 100 <= ai_amt <= 50000:
                        base_order["amount"] = ai_amt
                except Exception:
                    pass
                break
            except Exception:
                continue

    if base_order.get("phone"):
        base_order["phone"] = format_phone_thai(base_order["phone"])
    if not base_order.get("zipcode") and base_order.get("address"):
        zc, clean_a = extract_zipcode_and_clean_address(base_order["address"])
        base_order["zipcode"] = zc
        base_order["address"] = clean_a
    if not base_order.get("fb_name"):
        base_order["fb_name"] = ""
    base_order["is_returning"] = check_is_returning_customer(
        psid="", phone=base_order.get("phone", ""), fb_name=base_order.get("fb_name", "")
    )
    base_order["raw_summary"] = format_shop_order_block(base_order, bill_no=None, admin_name="miw")
    return base_order


def _ai_refine_order_extraction(messages: List[Dict[str, Any]], regex_order: Dict[str, Any]) -> Dict[str, Any]:
    """Use Gemini 2.5 Flash (Vision + Text JSON mode) to cleanly parse messy Thai address/name/SKU/price & customer photos (strict fact data, blank if missing)."""
    import base64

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
        return regex_order

    convo_lines = []
    img_urls: List[str] = []
    for m in (messages or [])[-16:]:
        role = "ลูกค้า" if m.get("sender_role") == "customer" else "เพจ"
        txt = (m.get("text") or "").strip()
        if not txt:
            continue
        if role == "ลูกค้า" and txt.startswith("[IMAGE:") and txt.endswith("]"):
            u = txt[7:-1].strip()
            if u.startswith("http"):
                img_urls.append(u)
            convo_lines.append("ลูกค้า: [ส่งรูปภาพแนบมา]")
        else:
            convo_lines.append(f"{role}: {txt[:300]}")
    if not convo_lines:
        return regex_order

    prompt = (
        "สกัดข้อมูลสรุปออเดอร์จากบทสนทนาและรูปภาพแนบ (ถ้ามี เช่น รูปที่อยู่/สลิปโอนเงิน) เป็น JSON เท่านั้น\n"
        "กฎเหล็ก Fact Data: ห้ามเดา ห้ามแต่งข้อมูลเองเด็ดขาด! ถ้าไม่มีข้อมูลในแชทหรือรูป ให้ส่งค่าว่าง \"\" หรือ 0 เท่านั้น\n"
        "Fields:\n"
        "- items: รหัสสินค้าและไซส์ที่ปรากฏจริง เช่น XRP66/4XL หรือ XRP70ฟ้า/XL (ถ้าไม่มีรหัสให้ใส่แค่ไซส์เช่น XL หรือถ้าไม่มีเลยให้ส่ง \"\")\n"
        "- payment_method: 'โอน' หรือ 'ปลายทาง' (ถ้าไม่ชัดให้ส่ง \"\")\n"
        "- amount: ตัวเลขจำนวนเต็ม (บาท) ที่ตกลงกันจริงในแชทหรือยอดจริงจากสลิป (ถ้าไม่ได้ตกลงราคาให้ส่ง 0 ห้ามเดา)\n"
        "- recipient_name: ชื่อ-นามสกุลผู้รับ (แยกออกจากที่อยู่ให้สะอาด ถ้าไม่มีส่ง \"\")\n"
        "- address: ที่อยู่จัดส่งเต็มๆ โดยตัดชื่อผู้รับ เบอร์โทร และรหัสไปรษณีย์ 5 หลักออก (ถ้าไม่มีส่ง \"\")\n"
        "- zipcode: รหัสไปรษณีย์ 5 หลัก (ถ้าไม่มีส่ง \"\")\n"
        "- phone: เบอร์โทร 10 หลัก เช่น 094-7727924 (ถ้าไม่มีส่ง \"\")\n\n"
        f"ค่าเบื้องต้นจาก Regex: {json.dumps({k: regex_order.get(k) for k in ('items', 'payment_method', 'amount', 'recipient_name', 'address', 'zipcode', 'phone')}, ensure_ascii=False)}\n\n"
        "บทสนทนา:\n" + "\n".join(convo_lines)
    )
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for u in img_urls[-2:]:
        try:
            ir = requests.get(u, timeout=6)
            if ir.status_code == 200 and ir.content and len(ir.content) <= 4_500_000:
                mt = (ir.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
                if not mt.startswith("image/"):
                    mt = "image/jpeg"
                parts.append({"inline_data": {"mime_type": mt, "data": base64.b64encode(ir.content).decode()}})
        except Exception:
            pass

    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json", "maxOutputTokens": 450},
    }
    for api_key in keys:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": api_key},
                json=payload,
                timeout=12 if len(parts) > 1 else 7,
            )
            if r.status_code != 200:
                continue
            cand = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text") or ""
            parsed = json.loads(cand)
            if not isinstance(parsed, dict):
                continue
            merged = dict(regex_order)
            for fld in ("items", "recipient_name", "address", "zipcode", "phone"):
                val = str(parsed.get(fld) or "").strip()
                if val and val.lower() not in ("null", "none", "n/a", "-"):
                    merged[fld] = val
            if parsed.get("payment_method") in ("โอน", "ปลายทาง"):
                merged["payment_method"] = parsed["payment_method"]
            try:
                ai_amt = int(str(parsed.get("amount") or "0").replace(",", "").strip())
                if 300 <= ai_amt <= 20000:
                    merged["amount"] = ai_amt
            except Exception:
                pass
            if merged.get("phone"):
                merged["phone"] = format_phone_thai(merged["phone"])
            if not merged.get("zipcode") and merged.get("address"):
                zc, clean_addr = extract_zipcode_and_clean_address(merged["address"])
                if zc:
                    merged["zipcode"] = zc
                    merged["address"] = clean_addr
            return merged
        except Exception:
            continue
    return regex_order


def extract_order_from_chat(
    psid: str,
    customer_name: str,
    messages: List[Dict[str, Any]],
    branch: str = "ONLINE",
    ad_name: str = "",
) -> Dict[str, Any]:
    # Isolate the active order session AFTER the latest truly completed/dispatched bill so historical orders never bleed in
    # (keep "คุณร้องขอไป" / payment requests excluded here since Meta triggers them mid-checkout BEFORE billing finishes!)
    bill_markers = (
        "สรุปออเดอร์การสั่งซื้อ",
        "เปิดบิลแล้ว",
        "marked the order as dispatched",
        "ทำเครื่องหมายคำสั่งซื้อว่าจัดส่งแล้ว",
    )
    active_msgs = list(messages or [])
    last_bill_idx = -1
    for i, m in enumerate(active_msgs):
        if any(mk in (m.get("text") or "") for mk in bill_markers):
            last_bill_idx = i
    if last_bill_idx >= 0 and any(m.get("sender_role") == "customer" for m in active_msgs[last_bill_idx + 1 :]):
        active_msgs = active_msgs[last_bill_idx + 1 :]

    cust_msgs = [m for m in active_msgs if m.get("sender_role") == "customer"]
    cust_texts = [m.get("text", "") for m in cust_msgs if m.get("text")]
    all_texts = [m.get("text", "") for m in active_msgs if m.get("text")]
    last_cust = cust_texts[-1] if cust_texts else ""
    recent_cust_block = "\n".join(cust_texts[-5:])
    joined_all = "\n".join(all_texts)

    # Phone
    phone_match = PHONE_RE.search(recent_cust_block) or PHONE_RE.search("\n".join(cust_texts))
    phone = phone_match.group(0).replace(" ", "").replace("-", "") if phone_match else ""

    # Recipient name
    recipient_name = customer_name
    m_name = re.search(
        r"(?:ชื่อ|ผู้รับ)\s*[:：]?\s*([^\n0-9]{2,40}?)(?=\s*(?:โรงเรียน|บ้านเลขที่|เลขที่|หมู่|ม\.|ซอย|ถนน|ต\.|ตำบล|อ\.|อำเภอ|จ\.|จังหวัด|แขวง|เขต|โทร|เบอร์|$|\n))",
        recent_cust_block,
    )
    if m_name and m_name.group(1).strip():
        recipient_name = m_name.group(1).strip()

    # Address
    addr_lines = [t for t in cust_texts[-4:] if any(h in t for h in ["บ้านเลขที่", "หมู่", "ต.", "ตำบล", "อ.", "อำเภอ", "จ.", "จังหวัด", "แขวง", "เขต", "ซอย", "ถนน", "รหัสไปรษณีย์"])]
    address = " ".join(addr_lines).strip() if addr_lines else last_cust.strip()
    if phone_match:
        address = address.replace(phone_match.group(0), "").strip(" ,-\n")

    # Filter out bot/upsell/Meta-payment-request template noise so false amounts never overwrite real quotes
    non_template_msgs = [
        m.get("text", "") for m in active_msgs
        if m.get("text") and m.get("sender_role") != "bot"
        and not any(
            noise in (m.get("text") or "")
            for noise in (
                "โปรจับคู่", "โปรคู่ 2 ตัว", "หนูขออนุญาตส่งข้อมูลเพิ่มเติม",
                "ได้รับข้อมูลครบถ้วนแล้วนะคะพี่", "จากคลิป/แอดที่พี่ทักเข้ามา",
                "คุณร้องขอไป", "เก็บข้อมูลไว้ค่อยตัดสินใจ",
                "ขอบพระคุณ", "ได้รับชื่อ-ที่อยู่",
            )
        )
    ]
    cust_joined = "\n".join(cust_texts)
    non_template_joined = "\n".join(non_template_msgs)
    ad_intro = "\n".join(non_template_msgs[:3])

    # SKUs & Size (STRICT FACT DATA: leave blank if not explicitly mentioned — NEVER guess!)
    skus = [re.sub(r"\s+", "", s).upper() for s in SKU_RE.findall(f"{cust_joined}\n{ad_intro}\n{ad_name}")]
    sizes = [re.sub(r"\s+", "", s).upper() for s in SIZE_RE.findall(cust_joined)]
    sku_part = "/".join(dict.fromkeys(skus)) if skus else ""
    size_part = sizes[-1] if sizes else ""
    items = f"{sku_part}/{size_part}".strip("/")

    # Payment method & amount (grounded ONLY in active-session customer text & non-template admin/ad quotes)
    cleaned_cust_ctx = re.sub(r"ไม่สะดวกโอน|ไม่โอน|โอนหรือปลายทาง", "", "\n".join(cust_texts))
    has_cust_img = any(t.startswith("[IMAGE:") for t in cust_texts[-5:]) or "[IMG" in "\n".join(cust_texts[-5:])
    admin_transfer_cue = any(k in non_template_joined for k in ["ยอดโอน", "ขอสลิป", "ขอสลีป", "โอนแล้วแจ้งสลิป", "ช่องทางการโอน"])
    is_transfer = any(
        k in cleaned_cust_ctx
        for k in [
            "โอนแล้ว", "ส่งสลิป", "โอนเรียบร้อย", "ขอเลขบัญชี", "โอนค่ะ", "โอนครับ",
            "เปนโอน", "เป็นโอน", "โอนเลย", "จ่ายเงินเลย", "รับโอน",
            "ส่งการชำระเงิน", "โอนชำระ", "แนบสลิป", "ชำระเงินจำนวน", "สลิป",
        ]
    ) or (admin_transfer_cue and has_cust_img and "ปลายทาง" not in cleaned_cust_ctx[-80:])
    is_cod = any(k in cleaned_cust_ctx for k in ["ปลายทาง", "เก็บเงินปลายทาง", "cod", "COD", "จ่ายหน้าบ้าน"])
    payment_method = "โอน" if is_transfer else ("ปลายทาง" if is_cod else "")

    explicit_amount = False
    amount = 0
    recent_cust_order = "\n".join(cust_texts[-2:])
    cust_explicit_single = bool(re.search(r"(?:1\s*ตัว|ตัวเดียว|รับตัวนี้|เอาตัวนี้|รุ่นนี้|1,290|1290|1,190|1190|1,090|1090|990)", recent_cust_order))
    cust_wants_multi = (not cust_explicit_single) and any(
        k in recent_cust_order for k in ["2 ตัว", "2ตัว", "สองตัว", "2ชุด", "2 ชุด", "เอาทั้ง 2", "เอา2ตัว", "2400", "2,400"]
    )
    recent_non_template = "\n".join(non_template_msgs[-8:])
    recent_quote_ctx = re.sub(
        r"[^\n]{0,40}(?:โปรคู่|จับคู่|ซื้อคู่|2\s*ตัว|คู่ละ)[^\n]{0,40}2[,]?[234]00",
        "",
        recent_non_template,
    )
    m_fb_pay = re.search(r"ส่งการชำระเงินจำนวน\s*[฿]?\s*([\d,]+)", recent_cust_block)
    m_admin_quote = re.search(
        r"(?:โอน|ลด|ยอด|ราคา|เหลือ|ตัวละ|หลุดมา|เสื้อ\+กางเกง|เซต|ทั้งชุด|1\s*แถม\s*1|รวม)\D{0,15}(2[,]?400|2[,]?300|2[,]?200|2[,]?100|1[,]?999|1[,]?950|1[,]?590|1[,]?390|1[,]?290|1[,]?250|1[,]?200|1[,]?190|1[,]?150|1[,]?100|1[,]?090|1[,]?050|999|990|950)",
        recent_quote_ctx,
    )
    if m_admin_quote and (not cust_wants_multi) and int(m_admin_quote.group(1).replace(",", "")) >= 2000:
        # Never let a 2-pair promo quote (2,400) override a single-item order
        m_admin_quote = re.search(
            r"(?:โอน|ลด|ยอด|ราคา|เหลือ|ตัวละ|หลุดมา|เสื้อ\+กางเกง|เซต|ทั้งชุด|1\s*แถม\s*1|รวม)\D{0,15}(1[,]?999|1[,]?950|1[,]?590|1[,]?390|1[,]?290|1[,]?250|1[,]?200|1[,]?190|1[,]?150|1[,]?100|1[,]?090|1[,]?050|999|990|950)",
            recent_quote_ctx,
        )
    m_sched = re.search(r"(?:ส่ง(?:วันที่)?|สะดวกรับวันที่|นัดรับ(?:วันที่)?)\s*[,]?\s*(\d{1,2}(?:\s*(?:พ\.?ย\.?|ธ\.?ค\.?|ม\.?ค\.?|พฤศจิกา(?:ยน)?|ธันวา|มกรา))?)", cust_joined)
    scheduled_date = m_sched.group(1).strip() if m_sched else ""
    if m_fb_pay:
        amount = int(m_fb_pay.group(1).replace(",", ""))
        explicit_amount = True
    elif m_admin_quote:
        amount = int(m_admin_quote.group(1).replace(",", ""))
        explicit_amount = True
    elif re.search(r"(?:1,?999|โปรเซนทรัล\s*1\s*แถม\s*1|1\s*แถม\s*1)", non_template_joined):
        amount = 1999
        explicit_amount = True
    elif "1390" in non_template_joined or "1,390" in non_template_joined:
        amount = 1390
        explicit_amount = True
    elif "1590" in non_template_joined or "1,590" in non_template_joined:
        amount = 1590
        explicit_amount = True
    elif "1190" in non_template_joined or "1,190" in non_template_joined:
        amount = 1190
        explicit_amount = True
    elif "1090" in non_template_joined or "1,090" in non_template_joined:
        amount = 2100 if cust_wants_multi else 1090
        explicit_amount = True
    elif cust_wants_multi:
        amount = 2400
        explicit_amount = True
    elif "1100" in f"{cust_joined}\n{ad_intro}" or "1,100" in f"{cust_joined}\n{ad_intro}":
        amount = 1100
        explicit_amount = True
    elif "999" in f"{cust_joined}\n{ad_intro}\n{non_template_joined}":
        amount = 999
        explicit_amount = True
    elif "990" in f"{cust_joined}\n{ad_intro}" or "ขาสั้น" in f"{cust_joined}\n{ad_intro}":
        amount = 990
        explicit_amount = True
    elif "1290" in f"{cust_joined}\n{ad_intro}" or "1,290" in f"{cust_joined}\n{ad_intro}":
        amount = 1290
        explicit_amount = True

    zipcode, clean_address = extract_zipcode_and_clean_address(address)
    phone_fmt = format_phone_thai(phone)
    is_returning = (last_bill_idx >= 0) or check_is_returning_customer(psid=psid, phone=phone, fb_name=customer_name)

    draft_order = {
        "psid": psid,
        "fb_name": customer_name,
        "recipient_name": recipient_name,
        "phone": phone_fmt,
        "address": clean_address,
        "zipcode": zipcode,
        "items": items,
        "payment_method": payment_method,
        "amount": amount,
        "explicit_details": bool(skus and sizes and explicit_amount),
        "branch": branch,
        "ad_name": ad_name,
        "scheduled_date": scheduled_date,
        "is_returning": is_returning,
        "admin_name": "miw",
    }
    # AI precision pass to cleanly separate recipient name, address, zipcode, SKU/color/size & agreed price
    if os.getenv("DISABLE_AI_ORDER_REFINE", "false").lower() != "true":
        draft_order = _ai_refine_order_extraction(active_msgs, draft_order)

    draft_order["raw_summary"] = format_shop_order_block(draft_order, bill_no=None, admin_name=draft_order.get("admin_name", "miw"))
    return draft_order


def _edit_office_draft_card(chat_id: str, msg_id: str, new_text: str) -> None:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not bot_token or not chat_id or not msg_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/editMessageText",
            json={
                "chat_id": chat_id,
                "message_id": int(msg_id),
                "text": new_text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
    except Exception as e:
        print(f"[OrderCloser] Edit office draft card error: {e}")


_DRAFT_NOTI_SENT: Dict[str, float] = {}


def send_order_draft_to_office(order: Dict[str, Any]) -> Optional[str]:
    """Push a ready-to-approve Order Draft card to Office ลพบุรี (-5519732256) ONCE per customer/day (ZERO duplicates!)."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    office_chat_id = (os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256") or "-5519732256").strip()
    if not bot_token or not office_chat_id:
        return None

    oid = order.get("id")
    # Quality gate: NEVER spam empty/garbage draft cards (e.g. customer just asked "รุ่นนี้ผ้ายืดไหมคะ" with 0฿ & no zipcode!)
    _amt = float(order.get("amount") or 0)
    _zip = str(order.get("zipcode") or "").strip()
    _addr = str(order.get("address") or "").strip()
    if _amt <= 0 and not _zip and len(_addr) < 25:
        return None
    # Strict 1-noti lock: if this order already sent a draft card OR same customer/phone already got a draft card today -> skip!
    if order.get("tg_draft_msg_id"):
        return str(order.get("tg_draft_msg_id"))
    _dk = str(order.get("psid") or order.get("phone") or oid or "").strip()
    _now_ts = time.time()
    if _dk and (_now_ts - _DRAFT_NOTI_SENT.get(_dk, 0.0)) < 86400:
        return None
    if _dk:
        _DRAFT_NOTI_SENT[_dk] = _now_ts
    base_url = (os.getenv("PUBLIC_BASE_URL", "https://jeans-finance-os-v3.onrender.com") or "https://jeans-finance-os-v3.onrender.com").rstrip("/")
    edit_url = f"{base_url}/chatbot/draft/{oid}"
    block_text = format_shop_order_block(order, bill_no=None, admin_name=order.get("admin_name") or "miw")

    flags = []
    if not order.get("zipcode"):
        flags.append("⚠️ ยังไม่พบรหัสไปรษณีย์")
    if "รอระบุ" in (order.get("items") or ""):
        flags.append("⚠️ เช็กรุ่น/ไซส์ก่อนส่ง")
    if not order.get("phone"):
        flags.append("⚠️ ยังไม่พบเบอร์โทร")
    warn_line = ("\n" + " | ".join(flags) + "\n") if flags else "\n"

    card_text = (
        f"🧾 <b>[ร่างออเดอร์ #{oid} — รอตรวจ 5 วิ]</b>"
        f"{' 🌟 <b>ลูกค้าเก่า**</b>' if order.get('is_returning') else ''}"
        f"{warn_line}\n"
        f"<pre>{html.escape(block_text)}</pre>\n"
        f"👇 <i>ตรวจถูกแล้วจิ้มส่งเข้าห้อง jeans around 2 ได้เลย (ไม่ต้องก๊อปวาง!)</i>"
    )
    reply_markup = {
        "inline_keyboard": [
            [
                {"text": "✅ ส่ง TG+แชท (miw)", "callback_data": f"approve_both:{oid}:miw"},
                {"text": "✅ ส่ง TG+แชท (som)", "callback_data": f"approve_both:{oid}:som"},
            ],
            [
                {"text": "📨 ส่งแค่ TG (miw)", "callback_data": f"approve_draft:{oid}:miw"},
                {"text": "✏️ แก้ไข / Copy", "url": edit_url},
                {"text": "❌ ยกเลิก", "callback_data": f"cancel_draft:{oid}"},
            ],
        ]
    }
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={
                "chat_id": office_chat_id,
                "text": card_text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": reply_markup,
            },
            timeout=10,
        )
        if r.status_code == 200:
            msg_id = str(((r.json().get("result") or {}).get("message_id")) or "")
            if oid and msg_id:
                update_order_by_id(int(oid), {"tg_draft_msg_id": msg_id})
            return msg_id
        print(f"[OrderCloser] Draft card HTTP {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"[OrderCloser] Draft card error: {e}")
    return None


def send_order_summary_to_customer_chat(
    order_id: int,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Send the clean customer-facing order confirmation block directly into that customer's FB Messenger chat."""
    existing = get_order_by_id(int(order_id))
    if not existing:
        return {"ok": False, "error": "ไม่พบบิลร่างนี้"}
    psid = str(existing.get("psid") or "").strip()
    if not psid or not psid.isdigit():
        return {"ok": False, "error": "บิลนี้มาจาก IG/อัปโหลดรูป (ยังไม่มี PSID แชท FB) — กดปุ่ม Copy ไปวางตอบใน IG ได้เลยครับ"}

    merged = dict(existing)
    if overrides:
        for k in ("items", "payment_method", "recipient_name", "address", "zipcode", "phone", "fb_name", "admin_name", "branch"):
            if k in overrides and overrides[k] is not None:
                merged[k] = str(overrides[k]).strip()
        if "amount" in overrides and overrides["amount"] not in (None, ""):
            merged["amount"] = int(str(overrides["amount"]).replace(",", "").strip())

    cust_msg = format_customer_chat_summary(merged)
    res = meta_client.send_messages(psid, [cust_msg])
    if res.get("ok"):
        return {"ok": True, "psid": psid, "sent_text": cust_msg}
    return {"ok": False, "error": res.get("error") or "ส่งเข้าแชทลูกค้าไม่สำเร็จ (อาจเกิน 24 ชม. หรือติดสิทธิ์ Meta)"}


def approve_order_draft(
    order_id: int,
    admin_name: str = "miw",
    approved_by: str = "admin",
    overrides: Optional[Dict[str, Any]] = None,
    also_send_customer_chat: bool = False,
) -> Dict[str, Any]:
    """Approve a draft order, post the exact formatted block directly to jeans around 2 (-4242902075), and optionally fire confirmation into the customer's FB chat."""
    existing = get_order_by_id(int(order_id))
    if not existing:
        return {"ok": False, "error": "ไม่พบบิลร่างนี้"}
    if existing.get("draft_status") == "APPROVED":
        return {"ok": False, "already_approved": True, "error": f"บิลร่าง #{order_id} ถูกอนุมัติส่งไปแล้ว (บิล #{existing.get('bill_no')})"}

    merged = dict(existing)
    if overrides:
        for k in ("items", "payment_method", "recipient_name", "address", "zipcode", "phone", "fb_name", "admin_name", "branch"):
            if k in overrides and overrides[k] is not None:
                merged[k] = str(overrides[k]).strip()
        if "amount" in overrides and overrides["amount"] not in (None, ""):
            merged["amount"] = int(str(overrides["amount"]).replace(",", "").strip())
        if "is_returning" in overrides and overrides["is_returning"] is not None:
            merged["is_returning"] = 1 if overrides["is_returning"] else 0

    adm = (merged.get("admin_name") or admin_name or "miw").strip()
    merged["admin_name"] = adm
    merged["phone"] = format_phone_thai(merged.get("phone") or "")
    if not merged.get("zipcode") and merged.get("address"):
        zc, clean_addr = extract_zipcode_and_clean_address(merged["address"])
        merged["zipcode"] = zc
        merged["address"] = clean_addr

    bill_no = int(overrides.get("bill_no") or 0) if (overrides and overrides.get("bill_no")) else get_next_daily_bill_no()
    final_block = format_shop_order_block(merged, bill_no=bill_no, admin_name=adm)

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    online_chat_id = (os.getenv("TELEGRAM_ONLINE_CHAT_ID", "-4242902075") or "-4242902075").strip()
    if not bot_token or not online_chat_id:
        return {"ok": False, "error": "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_ONLINE_CHAT_ID"}

    try:
        r = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": online_chat_id, "text": final_block},
            timeout=10,
        )
        if r.status_code != 200:
            return {"ok": False, "error": f"Telegram HTTP {r.status_code}: {r.text[:160]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

    chat_sent = False
    chat_err = ""
    if also_send_customer_chat:
        psid = str(merged.get("psid") or "").strip()
        if psid.isdigit():
            c_res = meta_client.send_messages(psid, [format_customer_chat_summary(merged)])
            chat_sent = bool(c_res.get("ok"))
            if not chat_sent:
                chat_err = str(c_res.get("error") or "")

    approved_at_bkk = datetime.now(BKK_TZ).strftime("%Y-%m-%d %H:%M:%S")
    update_order_by_id(
        int(order_id),
        {
            "items": merged.get("items", ""),
            "payment_method": merged.get("payment_method", "ปลายทาง"),
            "amount": int(merged.get("amount") or 0),
            "recipient_name": merged.get("recipient_name", ""),
            "address": merged.get("address", ""),
            "zipcode": merged.get("zipcode", ""),
            "phone": merged.get("phone", ""),
            "fb_name": merged.get("fb_name", ""),
            "branch": merged.get("branch", "ONLINE"),
            "is_returning": 1 if merged.get("is_returning") else 0,
            "admin_name": adm,
            "bill_no": bill_no,
            "raw_summary": final_block,
            "telegram_sent": 1,
            "draft_status": "APPROVED",
            "approved_by": approved_by,
            "approved_at": approved_at_bkk,
        },
    )

    office_chat_id = (os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256") or "-5519732256").strip()
    if existing.get("tg_draft_msg_id"):
        chat_note = " + 💬 ยิงเข้าแชทลูกค้าแล้ว" if chat_sent else ""
        _edit_office_draft_card(
            office_chat_id,
            existing["tg_draft_msg_id"],
            f"✅ <b>อนุมัติส่งเข้า jeans around 2 เรียบร้อย!{chat_note}</b> (บิล #{bill_no} | admin: <code>{html.escape(adm)}</code> | โดย {html.escape(approved_by)})\n\n"
            f"<pre>{html.escape(final_block)}</pre>",
        )

    return {
        "ok": True,
        "order_id": int(order_id),
        "bill_no": bill_no,
        "raw_summary": final_block,
        "customer_chat_sent": chat_sent,
        "customer_chat_error": chat_err,
    }


def cancel_order_draft(order_id: int, cancelled_by: str = "admin") -> Dict[str, Any]:
    existing = get_order_by_id(int(order_id))
    if not existing:
        return {"ok": False, "error": "ไม่พบบิลร่างนี้"}
    if existing.get("draft_status") == "APPROVED":
        return {"ok": False, "error": "บิลนี้ถูกส่งเข้าห้องหลักไปแล้ว ไม่สามารถยกเลิกบิลร่างได้"}
    update_order_by_id(int(order_id), {"draft_status": "CANCELLED", "approved_by": cancelled_by})
    office_chat_id = (os.getenv("TELEGRAM_OFFICE_LOPBURI_CHAT_ID", "-5519732256") or "-5519732256").strip()
    if existing.get("tg_draft_msg_id"):
        _edit_office_draft_card(
            office_chat_id,
            existing["tg_draft_msg_id"],
            f"❌ <b>ยกเลิกบิลร่าง #{order_id}</b> (ลูกค้า: {html.escape(existing.get('fb_name') or 'ลูกค้า')} | โดย {html.escape(cancelled_by)})",
        )
    return {"ok": True, "order_id": int(order_id)}


def send_order_to_telegram(order: Dict[str, Any]) -> bool:
    # Disabled by default: human admins approve drafts into "jeans around 2" via 1-tap button
    if os.getenv("TELEGRAM_SEND_ORDER_SUMMARY", "false").lower() != "true":
        return False

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        return False

    # Always post closed orders ONLY to "jeans around 2" (TELEGRAM_ONLINE_CHAT_ID = -4242902075); never post order messages anywhere else
    chat_id = (os.getenv("TELEGRAM_ONLINE_CHAT_ID", "-4242902075") or "-4242902075").strip()
    if not chat_id:
        return False

    try:
        r = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": order["raw_summary"]},
            timeout=10,
        )
        return r.status_code == 200
    except Exception as e:
        print(f"[OrderCloser] Telegram send error: {e}")
        return False


def fire_meta_capi_purchase(order: Dict[str, Any], psid: str) -> bool:
    pixel_id = os.getenv("PIXEL_ID", "1026583581319095")
    token = meta_client.get_user_token()
    if not pixel_id or not token:
        return False
    try:
        payload = {
            "data": [
                {
                    "event_name": "Purchase",
                    "event_time": int(time.time()),
                    "action_source": "business_messaging",
                    "messaging_channel": "messenger",
                    "user_data": {"page_id": meta_client.page_id, "page_scoped_user_id": psid},
                    "custom_data": {
                        "currency": "THB",
                        "value": float(order.get("amount", 1290)),
                        "content_name": order.get("items", "XRP53"),
                    },
                }
            ]
        }
        r = requests.post(
            f"https://graph.facebook.com/v21.0/{pixel_id}/events",
            params={"access_token": token},
            json=payload,
            timeout=10,
        )
        return r.status_code == 200
    except Exception as e:
        print(f"[OrderCloser] Meta CAPI Purchase error: {e}")
        return False


def close_and_record_order(
    psid: str,
    customer_name: str,
    messages: List[Dict[str, Any]],
    branch: str = "ONLINE",
    ad_name: str = "",
    dry_run: bool = True,
) -> Dict[str, Any]:
    order = extract_order_from_chat(psid, customer_name, messages, branch, ad_name)
    tg_ok = False if dry_run else send_order_to_telegram(order)
    capi_ok = False if dry_run else fire_meta_capi_purchase(order, psid)
    order["telegram_sent"] = tg_ok
    order["capi_sent"] = capi_ok
    order["draft_status"] = "APPROVED" if tg_ok else "DRAFT"
    order_id = save_order(order)
    order["id"] = order_id

    # Always push a 1-tap Approval Draft Card to Office ลพบุรี (-5519732256) so admin can approve in 5s!
    if (not dry_run) and (not tg_ok):
        draft_mid = send_order_draft_to_office(order)
        order["tg_draft_msg_id"] = draft_mid or ""

    upsert_customer_crm(
        fb_name=customer_name,
        recipient_name=order["recipient_name"],
        phone=order["phone"],
        address=order["address"],
        last_sku=order["items"],
    )

    # Clean Thai-only first name (never attach English names like พี่Supaporn!)
    raw_first = (customer_name or "").split()[0].strip() if customer_name else ""
    is_clean_thai = bool(raw_first) and not re.search(r"[A-Za-z0-9]", raw_first) and len(raw_first) <= 12 and raw_first not in ("พี่", "คุณ", "แม่", "เจ้", "เจ๊", "ป้า", "ลูกค้า")
    call_name = f"พี่{raw_first}" if is_clean_thai else "พี่"
    sched = order.get("scheduled_date")
    # NEVER auto-fire สรุปออเดอร์ into customer chat prematurely — acknowledge address & upsell 2nd pair first!
    # Admin sends the official summary block via 1-tap button only when customer is done adding items.
    confirm_bubbles = [
        f"รับทราบชื่อ-ที่อยู่เรียบร้อยเลยค่ะ{call_name} เดี๋ยวแอดมินดูแลสรุปยอดให้นะคะ ❤️",
        "ก่อนสรุปบิลรอบนี้ รับกางเกงเพิ่มอีก 1 ตัวเป็นคู่ 2 ตัวสลับใส่รับโปรคู่ลดเพิ่มส่งฟรี EMS รอบเดียวกันเลยไหมคะ",
    ]
    if sched:
        confirm_bubbles.append(f"บันทึกนัดส่งวันที่ {sched} ให้เรียบร้อยค่ะ ส่งฟรี EMS นะคะ")
    return {"order": order, "confirm_bubbles": confirm_bubbles}


def update_order_and_reconfirm(
    psid: str,
    customer_name: str,
    last_cust_text: str,
    dry_run: bool = True,
) -> Dict[str, Any]:
    existing = get_latest_order_by_psid(psid)
    if not existing:
        return {"order": None, "confirm_bubbles": []}

    # NEVER treat bank-transfer slip OCR text as an order edit or shipping address!
    if re.search(r"(?:โอนเงินสำเร็จ|จำนวนเงิน|รหัสอ้างอิง|ไปยัง\s*(?:กรุงไทย|กสิกร|ไทยพาณิชย์|กรุงเทพ|กรุงศรี|ออมสิน)|พร้อมเพย์|XXXX)", last_cust_text or "", re.IGNORECASE):
        return {"order": existing, "confirm_bubbles": []}

    new_items = existing["items"]
    skus = [re.sub(r"\s+", "", s).upper() for s in SKU_RE.findall(last_cust_text)]
    sizes = [re.sub(r"\s+", "", s).upper() for s in SIZE_RE.findall(last_cust_text)]
    if skus or sizes:
        old_parts = existing["items"].split("/")
        sku_part = "/".join(dict.fromkeys(skus)) if skus else old_parts[0]
        size_part = sizes[-1] if sizes else (old_parts[-1] if len(old_parts) > 1 else "")
        new_items = f"{sku_part}/{size_part}".strip("/")

    new_payment = "โอน" if "โอน" in last_cust_text else ("ปลายทาง" if "ปลายทาง" in last_cust_text else existing["payment_method"])
    new_phone_m = PHONE_RE.search(last_cust_text)
    new_phone = new_phone_m.group(0).replace(" ", "").replace("-", "") if new_phone_m else existing["phone"]
    new_address = last_cust_text.strip() if any(k in last_cust_text for k in ["ที่อยู่", "บ้านเลขที่", "ต.", "อ.", "จ."]) else existing["address"]

    transfer_line = f"โอน : {existing['amount']}" if new_payment == "โอน" else "โอน :"
    cod_line = f"ปลายทาง : {existing['amount']}" if new_payment == "ปลายทาง" else "ปลายทาง :"
    new_summary = (
        f"[แก้ไขออเดอร์ #{existing['id']}] ลูกค้า : จากเพจ\n\n"
        f"สรุปออเดอร์การสั่งซื้อ\n"
        f"จำนวน : {new_items}\n"
        f"{transfer_line}\n"
        f"{cod_line}\n"
        f"ชื่อ : {existing['recipient_name']}\n"
        f"ที่อยู่ : {new_address}\n"
        f"เบอร์ : {new_phone}\n"
        f"FB : {customer_name}"
    )

    update_order_by_id(
        existing["id"],
        {
            "items": new_items,
            "payment_method": new_payment,
            "phone": new_phone,
            "address": new_address,
            "raw_summary": new_summary,
        },
    )
    updated = {**existing, "items": new_items, "payment_method": new_payment, "phone": new_phone, "address": new_address, "raw_summary": new_summary}
    if not dry_run:
        send_order_to_telegram(updated)

    short_name = (customer_name or "พี่").split()[0]
    confirm_bubbles = [
        f"รับทราบค่ะพี่{short_name} หนูแก้ไขออเดอร์ให้เรียบร้อยแล้วนะคะ เป็น {new_items} ({new_payment}) ยอด {existing['amount']:,} บาทค่ะ",
        f"จัดส่งไปที่: {new_address} โทร {new_phone} (ส่งฟรี EMS 1–2 วันถึงเหมือนเดิมค่ะ)",
        f"ข้อมูลถูกต้องครบถ้วนนะคะพี่{short_name} ถ้ามีตรงไหนอยากปรับเพิ่มแจ้งหนูได้เลยค่ะ",
    ]
    return {"order": updated, "confirm_bubbles": confirm_bubbles}
