"""3-Enter Context-Aware AI Response Generator (Master Zero-Key NLU + Optional Gemini)."""

import json
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from db import find_customer_crm, find_media_for_context, get_settings, list_ad_knowledge, list_learned_patterns
from grill_engine import is_auto_ad_greeting_text

BRAND_KNOWLEDGE = """
ร้าน Jeans Around (ยีนส์ อะราวด์) — กางเกงยีนส์ กระโปรงยีนส์ งานปักฉลุพรีเมียม และรุ่นเสื้อใส่เข้าชุด (รวมเซ็ตเสื้อ+กางเกง 1,590 บาท):
- จุดเด่น: ผ้ายีนส์ยืดเนื้อนิ่ม ใส่สบาย ไม่อึดอัด พรางหน้าท้องและสะโพก ยืดหยุ่นได้อีก 1-2 นิ้ว
- สีของสินค้า: กางเกง/กระโปรงแต่ละรุ่นจะมี **สีเดียวตรงตามแบบในรูป** (ห้ามถามลูกค้าว่าชอบสีเข้มหรือสีฟอกสว่าง และห้ามถามจุกจิกหลายคำถามเด็ดขาด)
- ตารางไซส์จริงหน้าร้าน:
  • M: เอว 26–28 / สะโพก 36–38 นิ้ว
  • L: เอว 28–30 / สะโพก 38–40 นิ้ว
  • XL: เอว 30–32 / สะโพก 40–42 นิ้ว
  • 2XL: เอว 32–34 / สะโพก 42–44 นิ้ว
  • 3XL: เอว 34–36 / สะโพก 44–46 นิ้ว
  • 4XL: เอว 38–40 (ยืดเต็มที่ได้ ~41–42) / สะโพก 48–50 นิ้ว (ถ้าลูกค้าเอว >= 43 นิ้วให้แจ้งตรงๆ ว่ายังไม่มีไซส์รองรับ)
- ราคา & โปรโมชันจริงตามแต่ละโพส (ต้องยึดราคา/รุ่น/ความยาวตามโพสล่าสุดในแชทนั้น 100% ห้ามเอาโปรเมื่อวานหรือโปรโพสอื่นมาปนเด็ดขาด!):
  • โปรไลฟ์สดวันนี้ (ล่าสุด 28 พ.ย.!): โปรเซนทรัล 1 แถม 1 ราคา 1,999.- เท่านั้น! (แคปรูปในไลฟ์ส่งให้แอดมินได้เลย — ห้ามพูดโปรเก่า 2,300 หรือ 2,400 หรือ 1,590 ในแชทไลฟ์นี้เด็ดขาด!)
  • โพสยีนส์สี่ส่วนปักฉลุ (XRP70 สีฟ้า/สีดำ ยาว 26 นิ้ว): 1,090 บาท | โปร 2 ตัว 2,100 บาท
  • โพสโปรเคลียร์ไซส์ / ขาสั้น (เช่น AR189): 990 หรือ 1,100 / 1,111 บาท (บางรุ่นมีถึง 6XL) | เสื้อแยก 590 บาท
  • โพสขายาว (ยาว 39 นิ้ว) / 8 ส่วน (ยาว 35 นิ้ว) / กระโปรงงานปักฉลุ: 1,290 บาท | เซ็ตเสื้อ+กางเกง 1,590 บาท | โปร 2 ตัว 2,400 บาท | 3 ตัวลดพิเศษ 3,400 บาท
- การชำระเงิน & จัดส่ง:
  • ส่งฟรี EMS ทั่วไทย + มีบริการเก็บเงินปลายทาง (COD) ไม่บวกเพิ่ม แกะเช็คของก่อนได้
  • ช่องทางโอนเงินของร้าน (มีบัญชีเดียวเท่านั้น! ห้ามแต่งเลขบัญชีหรือธนาคารอื่นเช่น กสิกร / 123-4-56789-0 เด็ดขาด!): 📍ช่องทางการโอนเงิน 💙กรุงไทย 752-0-608832 ชื่อบัญชี สุพัตรา จันทร์ดัด โอนแล้วแจ้งสลิปได้เลยค่ะ
  • ใส่ไม่พอดี เปลี่ยนไซส์ได้สบายใจ
  • รายละเอียดเพิ่มเติมจากลูกค้าจริง: ไม่มีซับในแต่ด้านในเก็บเรียบร้อยผ้านุ่มไม่คัน | ไม่ใช่เอวยางยืดสม็อกแต่เป็นผ้ายีนส์ยืดทั้งตัว | เป้าสูง ~13 นิ้ว ปลายขาหน้าผ้ากว้าง ~10–14 นิ้ว (รอบขา 20–28 นิ้ว) | ปกติเย็บมาจากโรงงาน หากให้จ้างช่างนอกเย็บปลายขาเพิ่มคิดค่าบริการ 50 บาท
- หน้าร้าน 3 สาขาเท่านั้น (เปิดทุกวัน 10:30-21:00 โปรหน้าร้านทุกสาขาตอนนี้: โปร 1 แถม 1 ราคา 1,999 บาท ตกตัวละ 999฿ — ห้ามพูดโปรเก่า ลด 10% หรือ ลด 20% เด็ดขาด! — จังหวัดอื่นเช่น กทม./อุบลฯ ยังไม่มีหน้าร้าน แต่สั่งออนไลน์ส่ง EMS 1-2 วันถึงได้):
  • ขอนแก่น (KKC): เซ็นทรัลขอนแก่น (เซ็นทรัล 1 / เซ็นทรัลเก่า) ชั้น G โซน showcase ตรงข้ามแว่นท็อปเจริญ (โทร 082-927-1808)
  • โคราช (KORAT): เซ็นทรัลโคราช ชั้น 1 โซน showcase ติดบันไดเลื่อน ตรงข้ามร้านยืดเปล่า (โทร 083-078-9329) — อย่าลืมเตือนให้แคปคูปอง/ภาพโปร 1 แถม 1 1,999฿ ไปยื่นหน้าสาขาด้วย!
  • อุดรธานี (UDN): เซ็นทรัลอุดรธานี ชั้น 3 ตรงข้ามร้าน moshi moshi (โทร 093-213-5716)
""".strip()

BRANCH_MAP = {
    "KKC": "เซ็นทรัลขอนแก่น ชั้น G (ตรงข้ามแว่นท็อปเจริญ โทร 082-927-1808)",
    "KORAT": "เซ็นทรัลโคราช ชั้น 1 โซน showcase (ติดบันไดเลื่อน ตรงข้ามร้านยืดเปล่า โทร 083-078-9329)",
    "UDN": "เซ็นทรัลอุดรธานี ชั้น 3 (ตรงข้ามร้าน moshi moshi โทร 093-213-5716)",
    "ONLINE": "ออนไลน์ (ส่งฟรี EMS 1-2 วันถึง / เก็บปลายทาง COD ไม่บวกเพิ่ม)",
}


def _clean_short_name(customer_name: str) -> str:
    raw = (customer_name or "").strip()
    if not raw or raw == "ลูกค้า":
        return ""
    first = raw.split()[0]
    for prefix in ("คุณ", "พี่", "น้อง"):
        if first.startswith(prefix) and len(first) > len(prefix):
            first = first[len(prefix):]
    # Kill robotic AI smell: never attach English names, shop names, numbers, or family/title words to "พี่"
    if re.search(r"[A-Za-z0-9\.\'\-_@]", first):
        return ""
    bad_starts = ("แม่", "พ่อ", "ป้า", "น้า", "ลุง", "ยาย", "ตา", "ผู้ใช้", "ร้าน", "เจ้า", "ครู", "หมอ", "ขนม", "บ้าน", "สวน")
    if any(first.startswith(b) for b in bad_starts) or len(first) < 2 or len(first) > 9:
        return ""
    return first


def _normalize_thai_sizes(text: str) -> str:
    """Normalize Thai phonetic spellings like '4เอ้กแอล', '3เอ็กแอล' into standard XL tokens."""
    t = text or ""
    t = re.sub(r"(?:เอ้กซ์แอล|เอ็กซ์แอล|เอ้กแอล|เอ็กแอล|เอกแอล|เอ้กl|เอ็กl)", "xl", t, flags=re.IGNORECASE)
    t = re.sub(r"(?:ไซส์|ไซด์|เบอร์)\s*แอล\b", "ไซส์ l", t, flags=re.IGNORECASE)
    t = re.sub(r"(?:ไซส์|ไซด์|เบอร์)\s*เอ็ม\b", "ไซส์ m", t, flags=re.IGNORECASE)
    return t


def _extract_body_facts(text: str, last_cust_only: str = "", asked_waist: bool = False) -> Dict[str, Any]:
    raw_t = re.sub(r"\[image:[^\]]+\]|\[sticker\]", " ", (text or "").lower())
    raw_last = re.sub(r"\[image:[^\]]+\]|\[sticker\]", " ", (last_cust_only or "").lower())
    t = _normalize_thai_sizes(raw_t)
    # Strip size-chart range mentions (e.g. "26-42", "26 ถึง 42", "M-4XL") so shop range never triggers M
    t_clean = re.sub(r"\b(?:2[4-9]|3[0-9]|4[0-2])\s*[-–ถึง~]\s*(?:3[0-9]|4[0-4])\b", " ", t)
    last_clean = re.sub(r"\b(?:2[4-9]|3[0-9]|4[0-2])\s*[-–ถึง~]\s*(?:3[0-9]|4[0-4])\b", " ", _normalize_thai_sizes(raw_last))

    w_matches_last = re.findall(r"(?:หนัก|น้ำหนัก)\s*(\d{2,3})|(\d{2,3})\s*(?:กก|กิโล|kg)", last_clean)
    w_matches_all = re.findall(r"(?:หนัก|น้ำหนัก)\s*(\d{2,3})|(\d{2,3})\s*(?:กก|กิโล|kg)", t_clean)
    w_pair = (w_matches_last or w_matches_all)[-1] if (w_matches_last or w_matches_all) else None
    weight = int(w_pair[0] or w_pair[1]) if w_pair else None

    h_matches = re.findall(r"(?:สูง|ส่วนสูง)\s*(\d{3})|(\d{3})\s*(?:ซม|cm)", last_clean) or re.findall(r"(?:สูง|ส่วนสูง)\s*(\d{3})|(\d{3})\s*(?:ซม|cm)", t_clean)
    height = int(h_matches[-1][0] or h_matches[-1][1]) if h_matches else None

    waist_matches = re.findall(r"(?:เอว|รอบเอว)\D{0,18}(\d{2})(?!\d)", last_clean) or re.findall(r"(?:เอว|รอบเอว)\D{0,18}(\d{2})(?!\d)", t_clean)
    waist = int(waist_matches[-1]) if waist_matches else None
    if waist in (62, 63, 72, 73, 82, 83, 92, 93):
        waist = int(str(waist)[::-1])
    elif waist is not None and not (20 <= waist <= 60):
        waist = None
    if waist is None and asked_waist:
        m_bare = re.match(r"^\s*(\d{2})\s*(?:นิ้ว)?\s*$", (last_cust_only or "").strip())
        if m_bare and 20 <= int(m_bare.group(1)) <= 55:
            waist = int(m_bare.group(1))

    hip_matches = re.findall(r"(?:สะโพก|สพ\.?)\D{0,10}(\d{2})(?!\d)", last_clean) or re.findall(r"(?:สะโพก|สพ\.?)\D{0,10}(\d{2})(?!\d)", t_clean)
    hip = int(hip_matches[-1]) if hip_matches and (32 <= int(hip_matches[-1]) <= 62) else None
    hip_too_big = bool(hip and hip >= 53)
    waist_too_big = bool((waist and waist >= 43) or hip_too_big)
    waist_too_small = bool(waist and waist <= 24)

    rec_size = None
    if waist:
        if waist <= 24:
            rec_size = None
        elif waist <= 25:
            rec_size = "M (เอว 26–28 สะโพก 36–38 — อาจหลวมช่วงเอวนิดหน่อยค่ะ)"
        elif waist <= 28:
            rec_size = "M (เอว 26–28 / สะโพก 36–38\")"
        elif waist <= 30:
            rec_size = "L (เอว 28–30 / สะโพก 38–40\")"
        elif waist <= 32:
            rec_size = "XL (เอว 30–32 / สะโพก 40–42\")"
        elif waist <= 34:
            rec_size = "2XL (เอว 32–34 / สะโพก 42–44\")"
        elif waist <= 36 or (waist == 37 and (hip is None or hip <= 46)):
            rec_size = "3XL (เอว 34–36 ยืดได้ 37–38 / สะโพก 44–46\")"
        elif waist <= 40:
            rec_size = "4XL (เอว 38–40 / สะโพก 48–50\")"
        elif waist <= 42:
            rec_size = "4XL (เอวมาตรฐาน 38–40 ยืดเต็มที่ได้ ~41–42\" / สะโพก 48–50\")"
        else:
            rec_size = None

        # Joint waist + hip refinement (learned from real admin sizing; never force M on waist >= 29)
        if hip is not None and 25 <= waist <= 42:
            if hip >= 47 and waist <= 36:
                rec_size = "4XL (เอว 38–40 / สะโพก 48–50\" เผื่อสะโพกใส่สบายไม่อึดอัดค่ะ)"
            elif hip >= 45 and waist <= 34:
                rec_size = "3XL (เอว 34–36 / สะโพก 44–46\" เผื่อสะโพกใส่สบายค่ะ)"
            elif hip >= 43 and waist <= 32:
                rec_size = "2XL (เอว 32–34 / สะโพก 42–44\" เผื่อสะโพกใส่สบายค่ะ)"
            elif hip >= 41 and waist <= 30:
                rec_size = "XL (เอว 30–32 / สะโพก 40–42\" เผื่อสะโพกใส่สบายค่ะ)"
    elif hip:
        if hip <= 38:
            rec_size = "M (สะโพก 36–38\")"
        elif hip <= 40:
            rec_size = "L (สะโพก 38–40\")"
        elif hip <= 42:
            rec_size = "XL (สะโพก 40–42\")"
        elif hip <= 44:
            rec_size = "2XL (สะโพก 42–44\")"
        elif hip <= 47:
            rec_size = "3XL (สะโพก 44–46\")"
        elif hip <= 51:
            rec_size = "4XL (สะโพก 48–50\")"
    elif weight:
        if weight < 53:
            rec_size = "M"
        elif weight <= 59:
            rec_size = "L"
        elif weight <= 66:
            rec_size = "XL"
        elif weight <= 74:
            rec_size = "2XL (หรือ XL หากชอบพอดีทรง)"
        elif weight <= 84:
            rec_size = "3XL"
        else:
            rec_size = "4XL"

    return {
        "weight": weight,
        "height": height,
        "waist": waist,
        "hip": hip,
        "waist_too_big": waist_too_big,
        "waist_too_small": waist_too_small,
        "rec_size": rec_size,
        "wants_plain": any(k in t for k in ["ไม่ปัก", "ไม่เอาลาย", "แบบเรียบ", "สีพื้น", "ไม่มีลาย"]),
        "wants_black": "สีดำ" in t or "ดำล้วน" in t,
        "wants_dark": "สีเข้ม" in t or "ยีนส์เข้ม" in t,
        "wants_light": "สีฟอก" in t or "สีอ่อน" in t or "สีฟ้า" in t,
    }


def _recent_session_messages(messages: List[Dict[str, Any]], hours: int = 18) -> List[Dict[str, Any]]:
    """Restrict thread context to the active conversation session when ISO timestamps are available."""
    if not messages:
        return []
    last_cust_dt = None
    for m in reversed(messages):
        if m.get("sender_role") == "customer" and m.get("created_time"):
            try:
                last_cust_dt = datetime.fromisoformat(str(m["created_time"]).replace("Z", "+00:00"))
                break
            except Exception:
                pass
    if not last_cust_dt:
        return messages
    cutoff = last_cust_dt - timedelta(hours=hours)
    recent: List[Dict[str, Any]] = []
    for m in messages:
        ts = m.get("created_time")
        if not ts:
            recent.append(m)
            continue
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if dt >= cutoff:
                recent.append(m)
        except Exception:
            recent.append(m)
    return recent or messages


def _is_dup_bubble(bubble: str, recent_texts: List[str]) -> bool:
    norm = re.sub(r"\s+", "", (bubble or "")).lower()
    if len(norm) < 12:
        return False
    probe = norm[:38]
    for prev in recent_texts or []:
        pnorm = re.sub(r"\s+", "", prev or "").lower()
        if probe in pnorm or (len(pnorm) >= 24 and pnorm[:38] in norm):
            return True
    return False


def _detect_ad_price_label(ad_intro: str, cust_text: str, is_shorts: bool) -> str:
    # Prioritize explicit selling/promo price in right-side ad_intro first, ignoring "ปกติ 1,590" anchor prices
    for src in (ad_intro or "", cust_text or ""):
        cleaned = re.sub(r"ปกติ\s*(?:ราคา\s*)?[12],?\d{3}", "", src)
        m_promo = re.search(
            r"(?:เหลือ|ราคา(?:พิเศษ|โปร)?|ตัวละ|ลดเหลือ|โปรโมชั่น)\D{0,10}(990|1[,]?090|1[,]?100|1[,]?190|1[,]?290|1[,]?590)",
            cleaned,
        )
        if m_promo:
            val = m_promo.group(1).replace(",", "")
            return f"{int(val):,} บาท"
        for num, label in (
            ("990", "990 บาท"),
            ("1,090", "1,090 บาท"), ("1090", "1,090 บาท"),
            ("1,100", "1,100 บาท"), ("1100", "1,100 บาท"),
            ("1,190", "1,190 บาท"), ("1190", "1,190 บาท"),
            ("1,290", "1,290 บาท"), ("1290", "1,290 บาท"),
            ("1,590", "1,590 บาท"), ("1590", "1,590 บาท"),
        ):
            if num in cleaned:
                return label
    return "990 บาท" if is_shorts else "1,290 บาท"


def _is_bot_style_msg(txt: str) -> bool:
    low = (txt or "").lower()
    return any(
        mk in low
        for mk in (
            "จากคลิป/แอดที่พี่ทักเข้ามา",
            "หนูขออนุญาตส่งข้อมูลเพิ่มเติม",
            "เก็บข้อมูลไว้ค่อยตัดสินใจ",
            "ใส่ไม่พอดีทางร้านเปลี่ยนไซส์",
            "ได้รับข้อมูลครบถ้วนแล้วนะคะ",
            "รอบส่งวันนี้ยังทันตัดรอบ",
            "ส่งฟรี ems หรือเก็บเงินปลายทางไม่บวกเพิ่ม",
            "อยากให้หนูจับคู่ลายสวยๆ",
        )
    )


def _extract_saved_address_from_history(messages: List[Dict[str, Any]]) -> str:
    """Scan full conversation history (newest first) to extract a returning customer's real shipping address + phone."""
    if not messages:
        return ""
    shop_exclude = re.compile(r"(093-?213-?5716|082-?927-?1808|083-?078-?9329|098-?110-?8961|752-?0-?60883-?2|กรุงไทย|สุพัตรา|เซ็นทรัล|หน้าร้าน|โปรหน้าร้าน|ลด 10%|ลด 20%)")
    phone_re = re.compile(r"(?:\+66|0)[689]\d[\s-]?\d{3}[\s-]?\d{4}")
    addr_kw = re.compile(r"(หมู่|ม\.|ต\.|ตำบล|อ\.|อำเภอ|จ\.|จังหวัด|ซอย|ซ\.|ถ\.|ถนน|แขวง|เขต|บ้านเลขที่|รหัสไปรษณีย์|\b[1-9]\d{4}\b)")
    for m in reversed(messages):
        txt = (m.get("text") or m.get("message") or "").strip()
        if len(txt) < 22 or shop_exclude.search(txt):
            continue
        role = m.get("sender_role", "")
        # Prefer customer-sent shipping address, or admin/system shipping summary ("จัดส่งไปที่:" / "ผู้รับ:")
        is_cust_addr = (role == "customer") and bool(phone_re.search(txt)) and (bool(addr_kw.search(txt)) or len(txt) >= 32)
        is_admin_summary = (role in ("admin", "bot")) and bool(re.search(r"(จัดส่งไปที่|ผู้รับ\s*:)", txt)) and bool(addr_kw.search(txt))
        if is_cust_addr or is_admin_summary:
            cleaned = re.sub(r"\s+", " ", txt).strip()
            # Trim overly verbose bill headers if admin summary
            cleaned = re.sub(r"^.*?จัดส่งไปที่\s*[:：]?\s*", "", cleaned).strip()
            if len(cleaned) > 190:
                cleaned = cleaned[:187].rstrip() + "..."
            return cleaned
    return ""


def _polish_human_flow(
    bubbles: List[str],
    call_name: str,
    branch: str,
    branch_desc: str,
    already_covered: Dict[str, Any],
    facts: Dict[str, Any],
) -> List[str]:
    """Strip repeated boilerplate across continuing turns so replies sound natural and human."""
    if len(bubbles) < 2:
        return bubbles
    recent_texts = already_covered.get("recent_bot_texts") or []
    short_branch = {"KORAT": "เซ็นทรัลโคราช", "KKC": "เซ็นทรัลขอนแก่น", "UDN": "เซ็นทรัลอุดรธานี"}.get(branch, branch_desc)
    out = list(bubbles)

    # Shorten repeated full branch address on continuing turns
    if branch != "ONLINE" and already_covered.get(f"sent_branch_{branch.lower()}"):
        out = [b.replace(branch_desc, short_branch) for b in out]

    # Replace duplicate or price-spam middle value-add bubble (NEVER repeat price/EMS when already stated!)
    _price_spam = bool(
        already_covered.get("sent_price")
        and any(k in out[1] for k in ("1,290", "ราคาตัวละ", "ราคา 1,", "ส่งฟรี EMS 1–2"))
        and not any(k in (facts.get("_last_cust") or "") for k in ("ราคา", "กี่บาท", "เท่าไหร่", "โปร"))
    )
    _cod_spam = bool(
        already_covered.get("sent_cod")
        and "ปลายทาง" in out[1]
        and "เปลี่ยนไซส์" not in out[1]
        and not any(k in (facts.get("_last_cust") or "") for k in ("ปลายทาง", "cod", "โอน", "จ่าย"))
    )
    if len(out) >= 3 and not out[1].startswith("📍") and (
        _is_dup_bubble(out[1], recent_texts)
        or _price_spam
        or _cod_spam
    ):
        alt_mid = [
            f"ตัวนี้ผ้ายีนส์ยืดนิ่มฟอกแล้ว ซักไม่หด สีไม่ตก ใส่สบายไม่อึดอัดเลยค่ะ{call_name}",
            "งานปักสวยตรงปกมากค่ะ ถ้าใส่ไม่พอดีที่ร้านเปลี่ยนไซส์ได้ค่ะ",
            (f"หน้าร้าน {short_branch} มีห้องลองให้ลองใส่จริง พร้อมโปร 1 ตัวลด 10% / 2 ตัวลด 20% เลยนะคะ" if branch != "ONLINE" else "ทรงนี้เก็บพุงเก็บสะโพกสวยมากค่ะ ใส่แล้วดูเพรียวขึ้นเลย"),
        ]
        for cand in alt_mid:
            if not _is_dup_bubble(cand, recent_texts) and cand not in out:
                out[1] = cand
                break

    # Replace duplicate or already-asked-size closing question
    last_q = out[-1]
    reasks_size = any(k in last_q for k in ("เอว-สะโพก", "เอวประมาณเท่าไหร่", "ใส่เอว"))
    if _is_dup_bubble(last_q, recent_texts) or (already_covered.get("asked_size") and reasks_size):
        rec_sz = facts.get("rec_size")
        alt_q = []
        if rec_sz:
            alt_q.extend([
                f"รับไซส์ {rec_sz} เป็นโอน หรือเก็บปลายทางดีคะ",
                f"ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า",
            ])
        else:
            alt_q.extend([
                f"ปกติ{call_name}ใส่เอวเท่าไหร่แจ้งหนูเช็กไซส์ให้ได้เลยค่า",
                f"ถ้า{call_name}สนใจรับ แจ้งไซส์หรือชื่อ-ที่อยู่-เบอร์โทรจัดส่งไว้ได้เลยค่า",
            ])
        for cand in alt_q:
            if not _is_dup_bubble(cand, recent_texts) and cand not in out:
                out[-1] = cand
                break

    return out


def _is_size_chart_request(text: str) -> bool:
    """Detect Thai size-chart requests including common spelling variants (ไซส์/ไซด์/ตาราง/ขนาด)."""
    t = (text or "").lower()
    return any(
        k in t
        for k in [
            "ตารางขนาด", "ตารางไซ", "ขอตาราง", "ดูตาราง",
            "ขอดูไซ", "ดูไซ", "ขอดูขนาด", "ขยาด", "สัดส่วน",
            "มีไซส์อะไร", "มีไซด์อะไร", "ขนาดไหนบ้าง", "ขอไซ", "รายละเอียดไซ",
        ]
    ) or ("ขนาด" in t and "ขนาดนั้น" not in t)


def _is_english_query(text: str) -> bool:
    """Always reply in 100% Thai only as instructed by the shop owner."""
    return False


def _build_fallback_3enter(
    customer_name: str,
    branch: str,
    intent: str,
    already_covered: Dict[str, Any],
    ad_context: str = "",
    is_followup: bool = False,
    followup_stage: int = 0,
    messages: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    short_name = _clean_short_name(customer_name)
    call_name = f"พี่{short_name}" if short_name else "พี่"
    branch_desc = BRANCH_MAP.get(branch, BRANCH_MAP["ONLINE"])
    session_msgs = _recent_session_messages(messages or [], hours=18)
    bill_markers = ("สรุปออเดอร์การสั่งซื้อ", "เปิดบิลแล้ว", "marked the order as", "ทำเครื่องหมายคำสั่งซื้อ", "คุณร้องขอไป")
    last_bill_idx = -1
    for i, m in enumerate(session_msgs):
        if any(mk in (m.get("text") or "") for mk in bill_markers):
            last_bill_idx = i
    if last_bill_idx >= 0 and any(m.get("sender_role") == "customer" for m in session_msgs[last_bill_idx + 1 :]):
        session_msgs = session_msgs[last_bill_idx + 1 :]
    cust_text = " ".join((m.get("text") or "") for m in session_msgs if m.get("sender_role") == "customer").lower()
    ad_intro = " ".join(
        (m.get("text") or "")
        for m in session_msgs[:6]
        if m.get("sender_role") != "bot" and not _is_bot_style_msg(m.get("text") or "")
    ).lower()
    last_cust = next(((m.get("text") or "").lower() for m in reversed(messages or []) if m.get("sender_role") == "customer"), "")
    has_prior_reply = any(
        (m.get("sender_role") == "bot")
        or (
            m.get("sender_role") == "admin"
            and not is_auto_ad_greeting_text(
                m.get("text") or "",
                session_msgs[idx - 1].get("text") or "" if idx > 0 else "",
            )
        )
        for idx, m in enumerate(session_msgs[:-1])
    )
    combined_ctx = f"{cust_text} {ad_intro} {(ad_context or '').lower()}"

    sku_matches = re.findall(r"\b(XRP\s*\d+|AR\s*\d+|JA\s*\d+)\b", combined_ctx, re.IGNORECASE)
    ad_sku = re.sub(r"\s+", "", sku_matches[-1]).upper() if sku_matches else ""

    raw_last_cust = last_cust
    cust_text = _normalize_thai_sizes(cust_text)
    last_cust = _normalize_thai_sizes(last_cust)

    facts_last = _extract_body_facts(last_cust, last_cust_only=last_cust, asked_waist=bool(already_covered.get("asked_size")))
    facts = _extract_body_facts(cust_text, last_cust_only=last_cust, asked_waist=bool(already_covered.get("asked_size")))
    # Strip [sticker], [image:...], and size-chart ranges ("M-4XL", "S-4XL") before extracting customer's picked size
    clean_cust_for_sz = re.sub(r"\[image:[^\]]+\]|\[sticker\]", " ", cust_text)
    clean_cust_for_sz = re.sub(r"(?:[sml]|2?xl)\s*[-–ถึง~]\s*4\s*xl", " ", clean_cust_for_sz, flags=re.IGNORECASE)
    clean_last_for_sz = re.sub(r"\[image:[^\]]+\]|\[sticker\]", " ", last_cust)
    clean_last_for_sz = re.sub(r"(?:[sml]|2?xl)\s*[-–ถึง~]\s*4\s*xl", " ", clean_last_for_sz, flags=re.IGNORECASE)

    # Always respect customer's explicit size pick in latest message first (supports "4xlนะคะ", "รับ1ตัวค่ะ.Lใส่สวยค่ะ", "ไซส์ 2XL")
    customer_picked_size = False
    _sz_pat = (
        r"(?:รับ|เอา|ขอ|สั่ง|เลือก|ใส่|ไซส์|ไซด์|size)\s*[:.]?\s*(4\s*XL|3\s*XL|2\s*XL|XL|L|M)(?![A-Za-z0-9\-–])"
        r"|(?<![A-Za-z0-9])(4\s*XL|3\s*XL|2\s*XL)(?![A-Za-z0-9\-–])"
        r"|(?<![A-Za-z0-9])\.?(XL|L|M)(?=(?:\s|$|ค่ะ|คะ|ค่า|จ้า|นะ|ใส่))"
    )
    m_cust_picks = re.findall(_sz_pat, clean_last_for_sz, re.IGNORECASE) or re.findall(_sz_pat, clean_cust_for_sz, re.IGNORECASE)
    if m_cust_picks:
        last_pick = m_cust_picks[-1]
        picked = re.sub(r"\s+", "", (last_pick[0] or last_pick[1] or last_pick[2])).upper()
        facts["rec_size"] = picked
        facts_last["rec_size"] = picked
        customer_picked_size = True
    ask_model_size = any(k in last_cust for k in ["แม่ค้า", "นางแบบ", "คนใส่"]) and any(k in last_cust for k in ["ไซส์", "ไซด์", "เอว", "เท่าไหร่", "ใส่ไร"])
    is_skirt = "กระโปรง" in combined_ctx or "โปรง" in combined_ctx
    is_shirt = "เสื้อ" in last_cust and "กางเกง" not in last_cust and "กระโปรง" not in last_cust
    is_compliment = (not is_shirt) and any(k in last_cust for k in ["สวย", "น่ารัก", "ปัง", "ดูดี", "เก๋", "ชอบจัง", "ชอบมาก"])
    is_shorts = "ขาสั้น" in combined_ctx
    price_label = _detect_ad_price_label(f"{ad_intro} {(ad_context or '').lower()}", cust_text, is_shorts)
    session_price_blob = " ".join((m.get("text") or "") for m in session_msgs) + " " + (ad_context or "")
    has_explicit_1290 = bool(re.search(r"(?:\b1,?290\b|\b2,?400\b)", session_price_blob))
    allow_2400 = (branch == "ONLINE") and (price_label == "1,290 บาท") and has_explicit_1290 and (not already_covered.get("sent_2400"))

    pain_thigh_belly = any(k in last_cust for k in ["ต้นขา", "สะโพก", "พุง", "หน้าท้อง", "อึดอัด", "ใส่คับ", "กลัวคับ", "เอวคับ", "ขาคับ", "รัด"])
    pain_price = any(k in last_cust for k in ["แพง", "ลดได้", "ลดอีก", "แรง", "3 ตัว", "4 ตัว", "หลายตัว"])
    ask_bank = any(k in last_cust for k in ["เลขบัญชี", "พร้อมเพย์", "คิวอาร์", "qr", "โอนเงิน", "โอนเข้า"])
    ask_branch_promo = (branch != "ONLINE") and any(k in last_cust for k in ["จัดถึงวันไหน", "มีถึงวันไหน", "ถึงวันไหน", "หมดเขต", "กี่โมง", "เปิดกี่โมง"])
    ask_delivery_time = (not ask_branch_promo) and any(k in last_cust for k in ["กี่วัน", "นานไหม", "ทันไหม", "ถึงวันไหน", "ส่งวันไหน"])
    ask_fabric_care = any(k in last_cust for k in ["หด", "สีตก", "ร้อน", "หนา", "บาง", "ย้วย", "ซัก"])
    ask_exchange = any(k in last_cust for k in ["เปลี่ยนไซส์", "ไม่พอดี", "คืนได้", "ส่งคืน", "เปลี่ยนได้"])
    concern_too_long = any(k in last_cust for k in ["ตัดปลายขา", "ตัดขา", "ตัดต่อขา", "ยาวเกิน", "ขากอง", "ขาจะยาว"])
    ask_size_chart = _is_size_chart_request(last_cust)

    if not is_followup and _is_english_query(raw_last_cust):
        en_price = price_label.replace("บาท", "THB").strip()
        if intent == "ASK_BRANCH" or any(k in last_cust for k in ("where", "shop", "store", "branch", "location", "mall", "bangkok", "address")):
            return [
                "Hi! We have 3 physical stores in Thailand: Central Khon Kaen (G Fl.), Central Korat (1st Fl.), and Central Udon Thani (3rd Fl.).",
                f"We also ship nationwide via free EMS (1–2 days delivery, {en_price}) and support Cash on Delivery (COD) with free size exchange if it doesn't fit!",
                "What is your waist and hip size (in inches)? Would you prefer bank transfer or COD so we can check available stock for you?",
            ]
        if ask_exchange or "exchange" in last_cust:
            return [
                "Yes! You can easily exchange the size if it doesn't fit (just keep the tag attached and unwashed).",
                f"Our stretch embroidered denim is super soft and comfortable (sizes M to 4XL, waist 26–42 inches), priced at {en_price} with free EMS shipping.",
                "What is your waist/hip size, and would you prefer transfer or Cash on Delivery (COD)?",
            ]
        if ask_size_chart or intent == "ASK_SIZE":
            return [
                'Here is our size chart (stretch denim, stretches 1–2 inches): M (Waist 26–28" Hip 36–38") | L (28–30" / 38–40") | XL (30–32" / 40–42") | 2XL (32–34" / 42–44") | 3XL (34–36" / 44–46") | 4XL (38–40" / 48–50").',
                f"Price is {en_price} with free EMS shipping (1–2 days) or Cash on Delivery (COD) at no extra cost.",
                "Which size or waist measurement do you wear, and would you like transfer or COD?",
            ]
        return [
            "Hi! Our premium stretch embroidered denim is available in sizes M–4XL (waist 26–42 inches), soft and comfy.",
            f"Price is {en_price} with free EMS shipping (1–2 days) or Cash on Delivery (COD), plus easy size exchange.",
            "What is your waist and hip size (in inches), and would you prefer transfer or COD?",
        ]

    # -1. Waist >= 43 or Hip >= 53: honest max-size response ONLY when current message mentions out-of-range size
    if not is_followup and facts_last["waist_too_big"]:
        if facts_last.get("waist") and facts_last["waist"] >= 43:
            limit_txt = f"ยังไม่มีถึงเอว {facts_last['waist']} นิ้วค่ะ"
        else:
            limit_txt = "รุ่นนี้สะโพกสูงสุดได้ 50 นิ้ว (4XL) ยังไม่มีถึงขนาดที่พี่แจ้งค่ะ"
        return [
            f"ขออภัยด้วยนะคะ{call_name} รุ่นกางเกงและกระโปรงยีนส์ปักฉลุของร้านเราไซส์ใหญ่สุดจะเป็น 4XL (เอวสูงสุด 40–42 นิ้ว / สะโพกสูงสุด 50 นิ้ว) {limit_txt}",
            f"เกรงว่าใส่แล้วช่วงเอว/สะโพกจะรัดเกินไปไม่สบายตัวนะคะ ขอบคุณ{call_name}มากๆ ที่ทักเข้ามาสอบถามค่ะ",
            f"ถ้าอนาคตร้านเราผลิตรุ่นไซส์ใหญ่พิเศษเพิ่ม หรือพี่ต้องการดูขนาดสำหรับท่านอื่น ทักหาหนูได้ตลอดเลยนะคะ?",
        ]

    # -1b. Waist <= 24: honest min-size response (never tell waist 24 to wear M 26-28!)
    if not is_followup and facts_last["waist_too_small"]:
        return [
            f"ขออภัยด้วยนะคะ{call_name} รุ่นกางเกงและกระโปรงของร้านเราไซส์เล็กสุดจะเป็น M (เอว 26–28 นิ้ว) ค่ะ ถ้าเอว {facts_last['waist']} นิ้วเกรงว่าช่วงเอวจะหลวมไปนะคะ",
            f"ถ้าชอบทรงเอว 26 นิ้วขึ้นไปจะใส่สวยพอดีเก็บหน้าท้องเลยค่ะ (หรือลูกค้านำไปเก็บเอวเพิ่มเล็กน้อยก็ใส่ได้นะคะ)",
            f"ไม่ทราบว่า{call_name}ต้องการดูขนาดสำหรับท่านอื่นที่เอว 26 นิ้วขึ้นไปด้วยไหมคะ หรือให้หนูช่วยแนะนำเพิ่มบอกได้เลยค่ะ?",
        ]

    # -1c. After-sales / in-store purchase confirmation -> short human thank-you + polite soft upsell (then close gracefully, never nag on follow-up!)
    if not is_followup and intent == "AFTER_SALES_THANKS":
        is_store_purchase = (branch != "ONLINE") or any(
            k in cust_text for k in ["หน้าร้าน", "สาขา", "ไปซื้อ", "ได้เกง", "ลดให้", "ลอง"]
        )
        if is_store_purchase:
            return [
                f"ขอบคุณ{call_name}มากๆ เลยค่า ดีใจที่ใส่ถูกใจนะคะ ❤️",
                "รอบหน้ารับรุ่นใหม่หรือเสื้อเข้าเซ็ตเพิ่ม แวะหน้าร้านได้ลด 10-20% เลยนะพี่",
            ]
        return [
            f"ขอบคุณ{call_name}มากๆ เลยค่า ดีใจที่ได้รับของเรียบร้อยนะคะ ❤️",
            "ใส่ถูกใจยังไงทักมาคุยกับหนูได้ตลอดเลยน้า",
        ]

    # -1d. Shipping / parcel tracking inquiry -> polite immediate acknowledgement while escalating to admin
    if not is_followup and intent == "SHIPPING_TRACKING":
        return [
            f"รับเรื่องเช็กสถานะพัสดุให้ด่วนเลยค่ะ{call_name} 🙏",
            "ตอนนี้หนูส่งเรื่องให้แอดมินตรวจสอบเลขพัสดุกับขนส่ง EMS ให้ทันทีเลยนะคะ รอสักครู่นะคะ",
            "ถ้าพี่รีบใช้ใช้งานวันไหนแจ้งไว้ได้เลยค่ะ เดี๋ยวแอดมินรีบเช็กและแจ้งกลับให้ไวที่สุดค่ะ",
        ]

    if not is_followup and ask_model_size:
        e1 = f"{call_name}คะ แม่ค้า/นางแบบในรูปใส่ไซส์ M–L ค่ะ แต่รุ่นนี้ร้านเราผลิตครบไซส์ตั้งแต่ M ถึง 4XL เลยนะคะ (เอว 26–42 นิ้วค่ะ)"
        e2 = (
            f"ผ้ายีนส์ยืดเนื้อนิ่มยืดตามตัวอีก 1–2 นิ้ว ราคาตัวละ {price_label} "
            + (f"แวะลองที่ {branch_desc} ลด 10–20% ได้เลยค่ะ" if branch != "ONLINE" else "ส่งฟรี EMS 1–2 วันถึง และเก็บปลายทางไม่บวกเพิ่มค่ะ")
        )
        e3 = f"ปกติ{call_name}ใส่เอว-สะโพกประมาณเท่าไหร่คะ แจ้งมาให้หนูเทียบไซส์ที่ใส่สวยพอดีตัวให้ได้เลยค่ะ?"
        return [e1, e2, e3]

    # -1e. Customer confirms EXISTING ADDRESS / RECIPIENT NAME (e.g. "ที่อยู่เดิม", "ที่อยู่คุณวาสนา", "ส่งที่เดิม")
    # Scan FULL conversation history to pull & paste their exact saved address + phone!
    _existing_addr_re = re.search(
        r"(ที่อยู่เดิม|ส่งที่เดิม|ใช้ที่อยู่เดิม|ตามที่อยู่เดิม|ที่อยู่เก่า|ส่งตามเดิม|ส่งที่เก่า|ที่อยู่คุณ|ที่อยู่พี่|ที่อยู่แม่|ส่งที่อยู่|เหมือนเดิม)",
        last_cust,
    )
    if not is_followup and _existing_addr_re and not any(k in last_cust for k in ["เปลี่ยน", "แก้", "ผิด", "ไม่ถึง", "ตามของ"]):
        saved_addr = _extract_saved_address_from_history(messages or [])
        rec_sz = facts.get("rec_size")
        has_pay = bool(re.search(r"(ปลายทาง|cod|โอน|พร้อมเพย์)", " ".join(
            [(m.get("text") or m.get("message") or "") for m in session_msgs[-6:] if m.get("sender_role") == "customer"]
        ), re.I))
        if saved_addr:
            e1 = f"ได้เลยค่ะ{call_name} หนูดึงที่อยู่เดิมมาให้แล้วนะคะ"
            e2 = f"📍 {saved_addr}"
            if rec_sz and has_pay:
                e3 = f"ส่งตามที่อยู่นี้ ไซส์ {rec_sz} เลยนะคะ เดี๋ยวเปิดบิลให้เลยค่า"
            elif rec_sz:
                e3 = f"ส่งตามที่อยู่นี้ ไซส์ {rec_sz} รับปลายทางหรือโอนดีคะ"
            else:
                e3 = "ส่งตามที่อยู่นี้นะคะ รับไซส์เดิม โอนหรือปลายทางดีคะ"
            return [e1, e2, e3]
        if rec_sz:
            e1 = f"ได้เลยค่ะ{call_name} ใช้ที่อยู่เดิมเลยนะคะ"
            e2 = f"สรุปไซส์ {rec_sz} ส่งฟรี EMS ค่ะ"
            e3 = (
                "เดี๋ยวให้แอดมินดึงที่อยู่เปิดบิลแพ็กส่งให้เลยนะคะ 🙏"
                if has_pay
                else "รับปลายทางหรือโอนดีคะ เดี๋ยวให้แอดมินเปิดบิลให้เลยค่า"
            )
            return [e1, e2, e3]
        return [
            f"ได้เลยค่ะ{call_name} ใช้ที่อยู่เดิมเลยนะคะ",
            "รอบนี้รับไซส์เดิม หรือไซส์ไหนดีคะ",
            "เอาปลายทางหรือโอนแจ้งหนูได้เลยค่า",
        ]

    # -1f. Short order-ready confirmation when size is ALREADY picked (e.g. "เอาเลย", "จัดเลย", "ได้ค่ะ", "ตกลง")
    if (
        not is_followup
        and facts.get("rec_size")
        and re.match(r"^(?:เอาเลย|จัดเลย|รับเลย|สั่งเลย|ได้ค่ะ|ได้คะ|ได้จ้า|โอเค|ok|ตกลง|ค่ะ|คะ|ค่า|จ้า)[!.\s🙏❤️👍]*$", last_cust.strip(), re.I)
    ):
        rec_sz = facts["rec_size"]
        return [
            f"ได้เลยค่ะ{call_name} ล็อกไซส์ {rec_sz} ไว้ให้เลยนะคะ",
            "ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่ะ",
            "รับโอนหรือปลายทางดีคะ",
        ]

    # -1g. Direct ready-to-buy order with explicit size(s) + buy/payment intent (e.g. "เอา 2 ตัว ไซส์ L กับ XL เก็บปลายทาง")
    _picked_sizes = re.findall(r"(?<![A-Za-z0-9])(4XL|3XL|2XL|XL|L|M)(?![A-Za-z0-9])", last_cust.upper())
    _picked_sizes_uniq = list(dict.fromkeys(_picked_sizes))
    _has_buy_verb = bool(re.search(r"(เอา|รับ|สั่ง|จัด)", last_cust))
    _has_pay_in_last = bool(re.search(r"(ปลายทาง|cod|โอน)", last_cust, re.I))
    _has_multi_qty = bool(re.search(r"(2\s*ตัว|สองตัว|3\s*ตัว|คู่)", last_cust)) or len(_picked_sizes_uniq) >= 2
    if not is_followup and _picked_sizes_uniq and _has_buy_verb and (_has_pay_in_last or _has_multi_qty):
        sz_str = ", ".join(_picked_sizes_uniq)
        pay_str = "เก็บปลายทาง" if re.search(r"(ปลายทาง|cod)", last_cust, re.I) else ("โอน" if "โอน" in last_cust else "")
        qty_str = "2 ตัว " if _has_multi_qty else ""
        e1 = f"ได้เลยค่ะ{call_name} รับ{qty_str}ไซส์ {sz_str}{' ' + pay_str if pay_str else ''}นะคะ"
        e2 = (
            "โปรคู่ 2 ตัว 2,400 บาท ส่งฟรี EMS ไม่บวกเพิ่มค่ะ"
            if (_has_multi_qty and allow_2400)
            else f"ราคาตัวละ {price_label} ส่งฟรี EMS ไม่บวกเพิ่มค่ะ"
        )
        e3 = (
            "ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลย เดี๋ยวเปิดบิลแพ็กส่งให้เลยค่า"
            if pay_str
            else "ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลย รับโอนหรือปลายทางดีคะ"
        )
        return [e1, e2, e3]

    # -1h. Asking if 2-piece promo allows mixing styles/sizes/colors
    if not is_followup and re.search(r"(คละแบบ|คละไซส์|คละไซด์|คละรุ่น|คละลาย|คละสี)", last_cust):
        return [
            f"คละแบบ คละลาย คละไซส์ได้เลยค่ะ{call_name}",
            "จับคู่ 2 ตัวเหลือ 2,400 บาท ส่งฟรี EMS (ประหยัด 180 บาท) ค่ะ",
            "รับไซส์ไหนบ้างแจ้งหนู หรือส่งชื่อ-ที่อยู่มาได้เลยค่า",
        ]

    # -1i. Asking about other colors / shades
    if not is_followup and re.search(r"(มีสีอื่น|กี่สี|มีสีอะไร|สีเข้มกว่า|สีอ่อนกว่า|สีอะไรบ้าง)", last_cust):
        return [
            f"{call_name}คะ ที่ร้านมีโทนยีนส์อ่อน ยีนส์กลาง และยีนส์เข้มให้เลือกเลยค่ะ",
            "งานปักแต่ละสีสวยคนละฟีล ผ้ายืดนิ่มใส่สบายทุกสีเลยค่ะ",
            "พี่ชอบโทนสีอ่อนหรือสีเข้มดีคะ ปกติใส่เอวเท่าไหร่เอ่ย",
        ]

    # -1j. Asking exact waist/hip measurements of a SPECIFIC size (e.g. "4xlเอวสะโพกเท่าไร", "XL เอวเท่าไหร่")
    _spec_sz_m = re.search(r"(?<![A-Za-z0-9])(4\s*XL|3\s*XL|2\s*XL|XL|L|M)(?![A-Za-z0-9])", last_cust.upper())
    if not is_followup and _spec_sz_m and re.search(r"(เท่าไร|เท่าไหร่|กี่นิ้ว|ขนาด|เอว.{0,6}สะโพก)", last_cust):
        _sz_key = _spec_sz_m.group(1).replace(" ", "")
        _SIZE_SPEC_MAP = {
            "M": "เอว 26–28 นิ้ว สะโพก 36–38 นิ้ว",
            "L": "เอว 28–30 นิ้ว สะโพก 38–40 นิ้ว",
            "XL": "เอว 30–32 นิ้ว สะโพก 40–42 นิ้ว",
            "2XL": "เอว 32–34 นิ้ว สะโพก 42–44 นิ้ว",
            "3XL": "เอว 34–36 นิ้ว สะโพก 44–46 นิ้ว",
            "4XL": "เอว 38–40 นิ้ว สะโพก 48–50 นิ้ว",
        }
        _spec_txt = _SIZE_SPEC_MAP.get(_sz_key, "เอว 26–40 นิ้ว")
        return [
            f"{call_name}คะ ไซส์ {_sz_key} {_spec_txt} ค่ะ",
            "ผ้ายีนส์ยืดนิ่ม ยืดตามตัวได้อีก 1–2 นิ้ว ใส่สบายไม่รัดค่ะ",
            f"รับเป็นไซส์ {_sz_key} โอนหรือปลายทางแจ้งชื่อ-ที่อยู่ได้เลยค่า",
        ]

    # 0. Multi-fact intelligent response (ONLY if not already recommended in recent bot messages, and never on COD/address/length-concern turns)
    recent_bot_joined = " ".join(already_covered.get("recent_bot_texts", []))
    already_recommended_size = "หนูแนะนำเป็นไซส์" in recent_bot_joined
    ask_cod_or_pay = any(k in last_cust for k in ["ปลายทาง", "cod", "โอน", "เลขบัญชี", "พร้อมเพย์"])
    def _pick_var(variants: List[str], salt: str = "") -> str:
        recent_b = already_covered.get("recent_bot_texts") or []
        fresh = [v for v in variants if not _is_dup_bubble(v, recent_b)] or variants
        idx = sum(ord(ch) for ch in f"{customer_name}:{last_cust}:{salt}") % len(fresh)
        return fresh[idx]

    has_cust_measurements = bool(customer_picked_size or facts.get("waist") or facts.get("hip") or facts.get("weight"))
    if (
        not is_followup
        and (
            (has_cust_measurements and (facts_last["rec_size"] or (facts["rec_size"] and not already_recommended_size)))
            or facts["wants_plain"]
            or facts["wants_black"]
        )
        and not (already_recommended_size and not facts_last["waist"] and not facts_last["weight"] and not customer_picked_size)
        and intent not in {"ASK_WAIST_RISE", "ASK_COLOR_LENGTH", "ASK_STYLE_FIT", "ASK_BRANCH", "ASK_COD"}
        and not (branch != "ONLINE" and any(k in last_cust for k in ["หน้าร้าน", "สาขา", "อยู่ไหน", "อยู่ตรงไหน", "พิกัด", "แผนที่"]))
        and not any([ask_size_chart, ask_bank, ask_exchange, concern_too_long, ask_delivery_time, ask_fabric_care, ask_cod_or_pay])
    ):
        parts_e1 = []
        if facts["rec_size"] and has_cust_measurements:
            stat_txt = []
            if facts["height"]:
                stat_txt.append(f"สูง {facts['height']}")
            if facts["weight"]:
                stat_txt.append(f"หนัก {facts['weight']} กก.")
            if facts["waist"]:
                stat_txt.append(f"เอว {facts['waist']}")
            if facts.get("hip"):
                stat_txt.append(f"สะโพก {facts['hip']}")
            stat_label = " ".join(stat_txt)
            if customer_picked_size and not stat_txt:
                parts_e1.append(_pick_var([
                    f"{call_name}คะ รับเป็นไซส์ {facts['rec_size']} นะคะ (ผ้ายีนส์ยืดนิ่ม ยืดหยุ่นได้อีก 1–2 นิ้ว)",
                    f"ได้เลยค่ะ{call_name} ไซส์ {facts['rec_size']} มีของพร้อมส่งเลยนะคะ ผ้ายืดนิ่มใส่สบายค่ะ",
                    f"รับทราบไซส์ {facts['rec_size']} นะคะ{call_name} รุ่นนี้ผ้ายืดนิ่มเก็บทรงสวย ใส่สบายไม่อึดอัดค่ะ",
                ], "pick"))
            elif stat_label:
                parts_e1.append(_pick_var([
                    f"{call_name}คะ จาก{stat_label} หนูแนะนำเป็นไซส์ {facts['rec_size']} จะใส่สบายพอดีตัวที่สุดเลยค่ะ (ผ้ายีนส์ยืดนิ่ม ยืดหยุ่นได้อีก 1–2 นิ้ว)",
                    f"จาก{stat_label} ใส่ไซส์ {facts['rec_size']} กำลังสวยพอดีเลยค่ะ{call_name} เนื้อผ้ายีนส์ยืดตามตัวได้อีก 1–2 นิ้วไม่อึดอัดค่ะ",
                    f"{call_name}ใส่ไซส์ {facts['rec_size']} ได้พอดีเลยนะคะรุ่นนี้ จาก {stat_label} ผ้ายืดนิ่มเก็บทรงสวยค่ะ",
                    f"สัดส่วน{stat_label} หนูเทียบให้เป็นไซส์ {facts['rec_size']} นะคะ{call_name} ตัวนี้ผ้ายีนส์ยืดนิ่มใส่สบายค่ะ",
                ], "stat"))
            if facts["height"] and facts["height"] <= 158 and not is_skirt and not is_shorts:
                parts_e1.append("ช่วงความยาวขายาวประมาณ 38–39 นิ้ว สามารถพับปลายขาหรือตัดขาให้พอดีทรงสวยได้ค่ะ")
        if facts["wants_plain"] or facts["wants_black"]:
            if facts["wants_plain"] and not facts["wants_black"]:
                parts_e1.append("รุ่นเรียบไม่ปักลายเลยที่ร้านยังไม่มีนะคะพี่ จุดเด่นของร้านเราจะเป็นงานยีนส์ปักฉลุทั้งหมดเลยค่ะ (แต่มีรุ่นปักลายน้อยๆ ดูเรียบหรูสุภาพด้วยนะคะ)")
            elif facts["wants_black"]:
                parts_e1.append("โทนสีดำ/ยีนส์เข้ม ที่ร้านมีรุ่นปักฉลุลายน้อยๆ ดูเรียบหรูสุภาพ เดี๋ยวหนูให้แอดมินคัดรูปงานจริงส่งเทียบให้ชมนะคะ")

        e1 = " ".join(parts_e1)
        e2 = (
            _pick_var([
                f"ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึง หรือเก็บเงินปลายทางไม่บวกเพิ่ม และถ้าใส่ไม่พอดีสามารถเปลี่ยนไซส์ได้ค่ะ",
                f"ตัวนี้ราคา {price_label} ส่งฟรี EMS ถึงบ้านเลยค่ะ เก็บปลายทางไม่บวกเพิ่ม แกะเช็คหน้าบ้านก่อนจ่ายได้ด้วยนะคะ",
                f"งานตรงปก 100% ราคาตัวละ {price_label} ส่งฟรี EMS / เก็บเงินปลายทางไม่บวกเพิ่ม ใส่ไม่ได้เปลี่ยนไซส์ได้ค่ะ",
            ], "e2_sz")
            if branch == "ONLINE"
            else f"ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึง หรือเก็บเงินปลายทางไม่บวกเพิ่ม (แวะลองที่ {branch_desc} ลด 10–20% ได้เลยค่ะ)"
        )
        if is_skirt:
            e3 = (
                f"มีของพร้อมส่งเลยนะคะ รับกระโปรงไซส์ {facts['rec_size']} เป็นโอนส่งฟรี EMS หรือเก็บเงินปลายทางดีคะ ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า?"
                if facts.get("rec_size")
                else f"{call_name}ชอบกระโปรงทรงเอไลน์ยาวประมาณคลุมเข่า หรือยาวพอดีข้อเท้าดีคะ เดี๋ยวหนูคัดรุ่นสวยๆ ส่งรูปให้ชมค่ะ?"
            )
        elif is_shorts:
            e3 = (
                f"มีของพร้อมส่งเลยนะคะ รับขาสั้นไซส์ {facts['rec_size']} เป็นโอนส่งฟรี EMS หรือเก็บเงินปลายทางดีคะ ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า?"
                if facts.get("rec_size")
                else f"{call_name}ชอบกางเกงขาสั้นความยาวประมาณเหนือเข่านิดหน่อย หรือคลุมเข่าดีคะ เดี๋ยวหนูคัดรุ่นที่ตรงใจส่งรูปให้ชมค่ะ?"
            )
        elif facts.get("rec_size") and not facts["wants_plain"]:
            if branch != "ONLINE":
                short_branch = {"KORAT": "เซ็นทรัลโคราช", "KKC": "เซ็นทรัลขอนแก่น", "UDN": "เซ็นทรัลอุดรธานี"}.get(branch, branch_desc)
                e3 = (
                    f"ที่{short_branch}มีพร้อมลอง หรือถ้าไม่สะดวกแวะรับจัดส่งฟรี EMS / เก็บเงินปลายทางได้เลยค่ะ "
                    f"รับไซส์ {facts['rec_size']} เป็นโอน ปลายทาง หรือแวะลองที่สาขาดีคะ?"
                )
            else:
                e3 = (
                    f"มีของพร้อมส่งเลยนะคะ รับไซส์ {facts['rec_size']} เป็นโอนส่งฟรี EMS หรือเก็บเงินปลายทางดีคะ "
                    f"ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า?"
                )
        else:
            e3 = (
                f"{call_name}ชอบทรงขากระบอกเล็กเก็บทรง หรือทรงปล่อยใส่สบายๆ มากกว่ากันคะ เดี๋ยวหนูคัดรุ่นที่ตรงใจส่งรูปให้ชมค่ะ?"
                if not facts["wants_plain"]
                else f"{call_name}ดูเป็นขายาวเรียบๆ หรือมีดีเทลกระเป๋าดีคะ เดี๋ยวส่งรูปให้เลือกค่ะ"
            )
        return [e1, e2, e3]

    # 1. Proactive Slow-Reply Follow-ups (3-Enter: บอกเล่า + บอกเล่า + ตั้งคำถาม, context-matched to Ad/SKU/Branch, anti-spam!)
    if is_followup:
        recent_texts = already_covered.get("recent_bot_texts", [])
        base_fup_item = "กระโปรงยีนส์ปักฉลุ" if is_skirt else ("กางเกงยีนส์ขาสั้น" if is_shorts else "กางเกงยีนส์ปักฉลุ")
        item_label = f"{base_fup_item} ({ad_sku})" if ad_sku else base_fup_item
        if branch != "ONLINE":
            short_branch = {"KORAT": "เซ็นทรัลโคราช", "KKC": "เซ็นทรัลขอนแก่น", "UDN": "เซ็นทรัลอุดร"}.get(branch, branch_desc)
            stages = [
                [
                    f"{call_name}คะ ตัวที่ดูไว้ที่{short_branch}มีของน้า",
                    "แวะมาลองวันไหนดีคะ",
                    "แจ้งเอวไว้ให้หนูเก็บไซส์ให้ได้ค่า",
                ],
                [
                    f"หน้าร้าน{short_branch}มีห้องลองให้ชิลๆ น้า",
                    "โปร 1 ตัวลด 10% ซื้อ 2 ตัวลด 20% ค่า",
                    f"ปกติ{call_name}ใส่เอวเท่าไหร่เอ่ย",
                ],
                [
                    "ผ้าตัวนี้ยืดนิ่มซักไม่หดสีไม่ตกน้า",
                    f"ที่{short_branch}มีหลายทรงให้ลองเทียบเลย",
                    "ชอบทรงกระบอกหรือขาม้าดีคะ",
                ],
                [
                    f"{call_name}คะ ถ้ายังไม่สะดวกแวะ{short_branch}",
                    "สั่งออนไลน์ส่งฟรี EMS ถึงบ้านได้น้า",
                    "มีปลายทางไม่บวกเพิ่ม เปลี่ยนไซส์ได้ค่า",
                ],
                [
                    f"ไซส์ฮิตที่{short_branch}กำลังขายดีเลยน้า",
                    "กลัวแวะมาแล้วไซส์หมดก่อนค่ะ",
                    "บอกไซส์ให้หนูเช็กไซส์ไว้ให้ก่อนได้ค่า",
                ],
                [
                    f"{short_branch}มีโปรคู่ 2 ตัวลด 20% คุ้มมากน้า",
                    "หยิบคู่กระโปรงหรืออีกสีสลับใส่ได้เลย",
                    "แวะมาวันไหนทักบอกหนูได้เลยค่า",
                ],
                [
                    f"{call_name}คะ เผื่อวันว่างแวะมาลองที่ร้านได้น้า",
                    f"เปิดทุกวัน 10:30–21:00 ที่{short_branch}ค่า",
                    "อยากดูรุ่นไหนเพิ่มทักบอกหนูได้ตลอดน้า",
                ],
                [
                    f"{call_name}คะ หนูไม่รบกวนแล้วน้า",
                    "ว่างวันไหนแวะมาลองหรือทักมาได้ตลอดเลย",
                    "ขอบคุณมากๆ ค่า 🙏",
                ],
            ]
        else:
            rec_sz = facts.get("rec_size") or ""
            sz_phrase = f"ไซส์ {rec_sz}" if rec_sz else "ตัวนี้"
            stages = [
                [
                    f"ยังสนใจมั้ยคะ{call_name} {sz_phrase}พร้อมส่งน้า",
                    f"ราคา {price_label} ส่งฟรีมีปลายทางค่ะ",
                    f"รับ{sz_phrase}โอนหรือปลายทางดีคะ" if rec_sz else f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ",
                ],
                [
                    "กำลังแพ็กของตัดรอบส่งวันนี้เลยน้า",
                    "ของตรงปกแกะเช็กหน้าบ้านได้ เปลี่ยนไซส์ได้ค่ะ",
                    f"รับ{sz_phrase}ส่งรอบนี้เลยไหมคะ" if rec_sz else "บอกเอวมาเดี๋ยวหนูเช็กไซส์ส่งวันนี้ให้ค่า",
                ],
                [
                    f"{call_name}คะ เก็บปลายทางไม่บวกเพิ่มน้า",
                    "ใส่ไม่พอดีที่ร้านเปลี่ยนไซส์ได้ค่ะ",
                    f"ส่งชื่อที่อยู่เบอร์โทรให้หนูจอง{sz_phrase}เลยไหมคะ",
                ],
                [
                    "รุ่นนี้ผ้ายืดนิ่มใส่สบายมากเลยน้า",
                    "ส่งฟรี EMS 1-2 วันถึงหน้าบ้านเลยค่ะ",
                    f"รับ{sz_phrase}โอนหรือปลายทางดีแจ้งหนูได้เลยค่า",
                ],
                [
                    "ผ้าตัวนี้ยืดนิ่มเก็บพุงดีไม่อึดอัดเลยน้า",
                    "ลูกค้าใส่แล้วกลับมาซื้อซ้ำกันเยอะมากค่ะ",
                    f"ให้หนูล็อก{sz_phrase}ไว้ให้เลยไหมคะ",
                ],
                [
                    f"แจ้งเผื่อไว้หน่อยน้า {sz_phrase}เหลือไม่กี่ตัวแล้ว",
                    "กลัวรอบนี้หมดต้องรอล็อตหน้านานค่ะ",
                    "รับโอนหรือปลายทางแจ้งชื่อที่อยู่ได้เลยค่า",
                ],
                [
                    f"{call_name}คะ เผื่อยังลังเลเรื่องไซส์หรือสีอยู่",
                    "บอกเอวสะโพกมาให้หนูช่วยเทียบเป๊ะๆ ได้น้า",
                    "ไม่ซื้อไม่เป็นไรทักคุยกันได้ค่า",
                ],
                [
                    f"{call_name}คะ หนูไม่รบกวนแล้วน้า",
                    "พร้อมรับวันไหนทักหาหนูได้ตลอดเลยค่ะ",
                    "ขอบคุณมากๆ ค่า 🙏",
                ],
            ]
        start_idx = max(0, followup_stage)
        has_known_waist = bool(facts.get("waist") or facts.get("rec_size"))
        has_known_weight = bool(facts.get("weight"))
        for cand_idx in range(start_idx, len(stages)):
            cand = stages[cand_idx]
            cand_joined = " ".join(cand)
            if has_known_waist and ("ใส่เอว" in cand_joined or "เอวหรือสะโพก" in cand_joined or "เทียบไซส์พอดีตัว" in cand_joined):
                continue
            if (has_known_weight or has_known_waist) and "น้ำหนัก-ส่วนสูง" in cand_joined:
                continue
            if already_covered.get("sent_2400") and "2,400" in cand_joined:
                continue
            if not _is_dup_bubble(cand[0], recent_texts):
                return cand
        return []

    # Helper for high-converting closing question (varied phrasing, never copy-pasted)
    def _close_e3(default_ask_waist: str) -> str:
        rec = facts.get("rec_size")
        if rec and branch == "ONLINE":
            return _pick_var([
                f"รับไซส์ {rec} โอนหรือปลายทางดีคะ ส่งที่อยู่ได้เลยน้า",
                f"ไซส์ {rec} พร้อมส่งวันนี้ค่ะ เอาโอนหรือปลายทางดีคะ",
                f"จัดไซส์ {rec} เลยไหมคะ แจ้งชื่อที่อยู่เบอร์โทรได้เลยค่า",
            ], "close_onl")
        if rec and branch != "ONLINE":
            sb = {"KORAT": "โคราช", "KKC": "ขอนแก่น", "UDN": "อุดร"}.get(branch, branch_desc)
            return f"รับไซส์ {rec} แวะลองที่{sb}หรือให้ส่งฟรีดีคะ"
        return default_ask_waist

    if ask_bank and not is_followup:
        e1 = "📍ช่องทางการโอนเงิน 💙กรุงไทย 752-0-608832 ชื่อบัญชี สุพัตรา จันทร์ดัด โอนแล้วแจ้งสลิปได้เลยค่ะ"
        e2 = (
            f"ยอดปกติตัวละ {price_label} (โปรจับคู่ 2 ตัว 2,400 บาทค่ะ) โอนเสร็จส่งสลิปพร้อมชื่อ-ที่อยู่-เบอร์โทรได้เลย"
            if allow_2400
            else f"ตัวละ {price_label} ส่งฟรี EMS โอนเสร็จส่งสลิปพร้อมชื่อ-ที่อยู่-เบอร์โทรได้เลยค่ะ"
        )
        e3 = f"รอบนี้{call_name}รับเป็นรุ่นไหน ไซส์อะไรดีคะ เดี๋ยวหนูสรุปยอดสุทธิให้ค่ะ?"
        return [e1, e2, e3]

    if ask_branch_promo and not is_followup:
        e1 = f"{call_name}คะ สาขา {branch_desc} เปิดให้บริการทุกวัน 10:30–21:00 น. เลยค่ะ สินค้ารุ่นงานปักฉลุมีให้ลองครบไซส์ M–4XL ค่ะ"
        e2 = "โปรหน้าร้านตอนนี้ซื้อ 1 ตัวลด 10%, 2 ตัวลด 20% และซื้อครบ 3,000 บาทแถมฟรีเสื้อยืด 1 ตัวด้วยนะคะ"
        e3 = f"{call_name}วางแผนแวะมาช่วงวันไหน หรือใส่เอวประมาณเท่าไหร่คะ เดี๋ยวหนูเช็กไซส์ที่สาขาไว้ให้ค่า?"
        return [e1, e2, e3]

    if ask_delivery_time and not is_followup:
        e1 = f"{call_name}คะ ที่ร้านส่งด่วน EMS ทุกวัน รอ 1–2 วันถึงค่ะ"
        e2 = "ส่งฟรีไม่มีค่าส่งเพิ่ม เก็บเงินปลายทางก็ไม่บวกเพิ่มค่ะ"
        e3 = _close_e3(f"รับกี่ตัวดีคะ{call_name} เอวเท่าไหร่ เอาโอนหรือปลายทางส่งที่อยู่มาได้เลยค่า")
        return [e1, e2, e3]

    if ask_fabric_care and not is_followup:
        e1 = f"{call_name}คะ ผ้ายีนส์ยืดของร้านเป็นผ้าฟอกนิ่มใส่สบาย ระบายอากาศดีไม่ร้อน ผ่านการฟอกแล้วซักไม่หดและสีไม่ตกค่ะ"
        e2 = "ใส่ไปนานๆ ผ้ายังอยู่ทรงเก็บหน้าท้องได้ดี ไม่ย้วยง่าย และใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"
        e3 = _close_e3(f"มีของพร้อมส่งเลยนะคะ ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ?")
        return [e1, e2, e3]

    if concern_too_long and not is_followup:
        e1 = f"เข้าใจเลยค่ะ{call_name} ถ้าไม่อยากตัดปลายขาทิ้งลายปัก ที่ร้านมีรุ่นความยาว 35–37 นิ้ว (ทรงขา 8–9 ส่วน) ที่ใส่พอดีสำหรับคนตัวเล็กด้วยนะคะ"
        e2 = (
            f"เดี๋ยวหนูแจ้งแอดมินคัดรูปรุ่นความยาวสั้นที่พร้อมส่งตรงตามไซส์ส่งให้{call_name}เลือกเทียบดูก่อนเลยค่ะ"
            + (f" (หรือแวะลองใส่เทียบความยาวจริงที่ {branch_desc} ได้เลยนะคะ)" if branch != "ONLINE" else "")
        )
        e3 = f"ปกติ{call_name}สูงประมาณเท่าไหร่ และอยากได้ความยาวประมาณกี่นิ้วคะ หนูจะได้ให้แอดมินส่งรุ่นที่ใส่สวยไม่กองให้ทันทีเลยค่ะ?"
        return [e1, e2, e3]

    if ask_exchange and not is_followup:
        e1 = f"{call_name}คะ รับรองใส่ได้ค่ะ และถ้าลองแล้วไม่พอดี สามารถส่งเปลี่ยนไซส์กับที่ร้านได้เลยค่ะ (มีหน้าร้านจริง ของตรงปกค่ะ)"
        e2 = f"ราคา {price_label} ส่งฟรี EMS 1–2 วันถึง หรือเก็บเงินปลายทางไม่บวกเพิ่มค่ะ"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูเช็กไซส์พร้อมส่งให้เลยค่ะ?")
        return [e1, e2, e3]

    if pain_price:
        e1 = f"เข้าใจเลยค่ะ{call_name} รุ่นนี้เป็นงานปักฉลุละเอียด ผ้ายีนส์ยืดนิ่มเก็บทรงสวยไม่ย้วยค่ะ"
        e2 = (
            f"ตัวละ {price_label} ส่งฟรี "
            + (f"หรือแวะหน้าร้าน {branch_desc} มีโปร 1 แถม 1 ราคา 1,999฿ (ตกตัวละ 999฿) ค่ะ" if branch != "ONLINE" else ("รับคู่ 2 ตัวลดเหลือ 2,400 (ตกตัวละ 1,200) คุ้มกว่ามากค่ะ" if allow_2400 else "เก็บปลายทางไม่บวกเพิ่ม เปลี่ยนไซส์ได้ค่ะ"))
        )
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ เดี๋ยวหนูดูตัวที่โปรคุ้มที่สุดให้เลยค่ะ")
        return [e1, e2, e3]

    if ask_size_chart:
        e1 = (
            "ตารางไซส์ M-4XL ค่ะพี่\n"
            "M เอว 26-28 สะโพก 36-38\n"
            "L เอว 28-30 สะโพก 38-40\n"
            "XL เอว 30-32 สะโพก 40-42\n"
            "2XL เอว 32-34 สะโพก 42-44\n"
            "3XL เอว 34-36 สะโพก 44-46\n"
            "4XL เอว 38-40 สะโพก 48-50 นิ้วค่ะ"
        )
        e2 = (
            "ผ้ายีนส์ยืดนิ่ม โปร 2 ตัว 2,400 ส่งฟรีค่ะ"
            if (branch == "ONLINE" and allow_2400)
            else "ผ้ายีนส์ยืดนิ่ม ยืดได้อีก 1–2 นิ้วใส่สบายค่ะ"
        )
        e3 = _close_e3("พี่เอวกับสะโพกเท่าไหร่คะ เดี๋ยวหนูเทียบไซส์เป๊ะๆ ให้")
        return [e1, e2, e3]

    if intent == "ASK_WAIST_RISE":
        if any(k in last_cust for k in ["เอวต่ำ", "เอวกลาง", "เอวปกติ"]):
            e1 = f"{call_name}คะ รุ่นส่วนใหญ่ของร้านเราจะเป็นทรงเอวสูงเก็บพุงเหนือสะดือเล็กน้อยค่ะ ยังไม่ค่อยมีรุ่นเอวต่ำมากนักนะคะ ถ้าชอบใส่สบายไม่รัด อาจขยับเผื่อ 1 ไซส์หรือมาลองทรงที่สาขาได้เลยค่ะ"
        else:
            e1 = f"{call_name}คะ รุ่นนี้เป็นทรงเอวสูงเก็บทรง (ระดับสะดือพอดี) ช่วยเก็บหน้าท้องและไม่รั้งเป้าเวลานั่งค่ะ ผ้ายีนส์ยืดนิ่มยืดตามตัวอีก 1–2 นิ้วด้วยนะคะ"
        e2 = (
            f"ของพร้อมส่งราคาตัวละ {price_label} "
            + (f"ที่ {branch_desc} มีโปร 1 แถม 1 ราคา 1,999฿ และห้องลองให้ลองเทียบได้เลยค่ะ" if branch != "ONLINE" else ("ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม (จับคู่ 2 ตัว 2,400 บาทค่ะ)" if allow_2400 else "ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"))
        )
        e3 = _close_e3(f"ปกติ{call_name}ใส่กางเกงเอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูเช็กไซส์ให้เลยค่ะ?")
        return [e1, e2, e3]

    asking_back_view = ("ด้านหลัง" in last_cust or "ข้างหลัง" in last_cust)
    if intent == "ASK_COLOR_LENGTH" or asking_back_view:
        m_len = re.search(r"ความยาว\s*(\d{2}(?:\s*[-–]\s*\d{2})?)\s*นิ้ว", combined_ctx)
        len_txt = f"{m_len.group(1)} นิ้ว" if m_len else ("15–17 นิ้ว" if is_shorts else ("32–34 นิ้ว" if is_skirt else "38–39 นิ้ว"))
        item_name = "กระโปรงยีนส์ปักฉลุ" if is_skirt else ("กางเกงยีนส์ขาสั้น" if is_shorts else "กางเกงยีนส์ปักฉลุ")
        if ad_sku:
            item_name = f"{item_name} ({ad_sku})"
        if asking_back_view:
            e1 = f"{call_name}คะ รุ่น{item_name}ด้านหลังจะเป็นทรงเก็บสะโพกสวย พร้อมงานกระเป๋าหลังประณีตค่ะ ความยาวประมาณ {len_txt} (เดี๋ยวหนูส่งรูปเพิ่ม/ให้แอดมินส่งมุมด้านหลังให้นะคะ)"
        else:
            e1 = f"{call_name}คะ รุ่น{item_name}ตัวนี้ความยาวประมาณ {len_txt} ค่ะ มีสีเดียวตรงตามแบบในรูปเลยนะคะ งานผ้ายีนส์ยืดนิ่มเก็บทรงสวยค่ะ"
        e2 = (
            f"ของพร้อมส่งราคาตัวละ {price_label} "
            + (f"ที่ {branch_desc} มีโปรลดหน้าร้าน 10–20% แวะลองเทียบขนาดจริงได้เลยค่ะ" if branch != "ONLINE" else ("ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม (จับคู่ 2 ตัว 2,400 บาทค่ะ)" if allow_2400 else "ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"))
        )
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูจัดไซส์พร้อมส่งให้เลยค่ะ?")
        return [e1, e2, e3]

    if intent == "ASK_STYLE_FIT":
        if "ขาม้า" in last_cust:
            e1 = f"{call_name}คะ ทรงขาม้าของร้านเราจะเป็นปลายขาบานกำลังสวย ไม่บานเว่อร์ ช่วยพรางน่องและทำให้ช่วงขาดูเรียวยาวมากค่ะ (มีครบทั้งขาม้าและขากระบอกตรงนะคะ)"
        elif "กระบอก" in last_cust:
            e1 = f"{call_name}คะ รุ่นนี้จะเป็นทรงขากระบอกตรง/กระบอกเล็กพอดีขา ไม่รัดติ้วและไม่บานเกินไป ช่วยเก็บสะโพกและพรางต้นขาได้สวยมากค่ะ"
        else:
            if is_skirt:
                e1 = f"{call_name}คะ กระโปรงยีนส์ปักฉลุของร้านเราจะเป็นทรงเอไลน์เก็บพุงและพรางสะโพก-ต้นขาได้ดีมากค่ะ ชายกระโปรงฉลุโปร่ง เดินสะดวกไม่รั้งขาเลยนะคะ"
            else:
                e1 = f"{call_name}คะ ทรงกางเกงของร้านเราออกแบบมาเพื่อเก็บพุงและพรางต้นขาโดยเฉพาะ ผ้ายีนส์ยืดเนื้อนิ่ม ใส่แล้วช่วงขาดูเรียวไม่อึดอัดค่ะ"
        e2 = (
            f"มีครบไซส์ M–4XL (เอว 26–42 นิ้ว) ราคาตัวละ {price_label} "
            + (f"ที่ {branch_desc} มีโปรลดหน้าร้าน 10–20% และห้องลองให้ลองใส่ค่ะ" if branch != "ONLINE" else ("ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม (จับคู่ 2 ตัว 2,400 บาทค่ะ)" if allow_2400 else "ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่ม ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"))
        )
        e3 = f"ปกติ{call_name}ใส่เอว-สะโพกประมาณเท่าไหร่คะ เดี๋ยวหนูแนะนำทรงและไซส์ที่ใส่สวยที่สุดให้เลยค่ะ?"
        return [e1, e2, e3]

    if pain_thigh_belly or intent == "ASK_SIZE":
        e1 = f"{call_name}คะ รุ่นนี้ตอบโจทย์คนกังวลช่วงหน้าท้อง-ต้นขาเลยค่ะ เพราะเป็นผ้ายีนส์ยืดเนื้อนิ่ม ยืดหยุ่นเพิ่มได้อีก 1–2 นิ้ว มีครบถึง 4XL (เอว 26–42 นิ้ว) ค่ะ"
        e2 = (
            f"ทรง{'เอไลน์ช่วยพรางสะโพกและต้นขาได้ดีมาก' if is_skirt else 'ขากระบอกเล็ก/ทรงปล่อยช่วงต้นขา ใส่แล้วขาดูเรียวไม่อึดอัด'}ค่ะ "
            + (f"แวะลองที่ {branch_desc} ได้เลยนะคะ" if branch != "ONLINE" else f"ราคา {price_label} ส่งฟรี EMS ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ")
        )
        e3 = f"{call_name}บอกเอว-สะโพก หรือน้ำหนัก-ส่วนสูงคร่าวๆ ให้หนูช่วยเทียบไซส์เป๊ะๆ ให้ได้เลยนะคะ?"
        return [e1, e2, e3]

    if intent == "ASK_PRICE":
        asks_size_too = any(k in last_cust for k in ["ขยาด", "ขนาด", "ไซส์"])
        size_line = (
            " ไซส์ทำตั้งแต่ M (เอว 26–28\") / L (28–30\") / XL (30–32\") / 2XL (32–34\") / 3XL (34–36\") / 4XL (38–40 ยืดสุด 42\") ค่ะ"
            if asks_size_too
            else ""
        )
        if already_covered.get("sent_price"):
            e1 = f"{call_name}คะ นอกจากราคา {price_label} ส่งฟรีแล้ว ตัวนี้คุ้มตรงเป็นผ้ายีนส์ยืดนิ่มปักฉลุ ใส่สบายไม่อึดอัดและไม่หดหลังซักค่ะ"
            e2 = (
                f"ที่ {branch_desc} มีโปรหน้าร้าน 1 ตัวลด 10% / 2 ตัวลด 20% นะคะ{size_line}"
                if branch != "ONLINE"
                else (f"ถ้าจับคู่ 2 ตัวจะเหลือเพียง 2,400 บาท (ประหยัด 180 บาท) พร้อมเก็บเงินปลายทางไม่บวกเพิ่มและเปลี่ยนไซส์ได้ค่ะ{size_line}" if allow_2400 else f"พร้อมบริการเก็บเงินปลายทางไม่บวกเพิ่มและเปลี่ยนไซส์ได้ค่ะ{size_line}")
            )
        else:
            e1 = f"{call_name}คะ รุ่นนี้ราคาตัวละ {price_label} ค่ะ งานผ้ายีนส์ยืดปักฉลุละเอียด ใส่สบายเก็บทรงสวยมากค่ะ{size_line}"
            e2 = (
                f"ส่งฟรี EMS ถึงบ้าน หรือเก็บเงินปลายทาง (COD) ไม่บวกเพิ่ม แกะเช็คของก่อนได้ "
                + (f"และที่ {branch_desc} มีโปรลดหน้าร้าน 10–20% ด้วยนะคะ" if branch != "ONLINE" else ("ถ้าจับคู่ 2 ตัวเหลือเพียง 2,400 บาทค่ะ" if allow_2400 else "ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"))
            )
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูเช็กไซส์ให้เลยค่ะ?")
        return [e1, e2, e3]

    if intent == "ASK_BRANCH":
        other_city = next(
            (c for c in ["กทม", "กรุงเทพ", "ชลบุรี", "ระยอง", "ระยอ", "สัตหีบ", "ชล", "พัทยา", "เชียงใหม่", "ภูเก็ต", "สงขลา", "หาดใหญ่", "สุรินทร์", "บุรีรัมย์", "ร้อยเอ็ด", "มหาสารคาม", "ศรีสะเกษ", "อุบล"] if c in last_cust),
            "",
        )
        if other_city in ("ระยอ", "สัตหีบ", "ชล"):
            other_city = "ชลบุรี/ระยอง"
        if branch == "ONLINE":
            if other_city:
                e1 = f"{call_name}คะ ตอนนี้ที่ร้านยังไม่มีสาขาที่{other_city}เลยค่ะ 🙏 หน้าร้านเรามี 3 สาขาคือ เซ็นทรัลขอนแก่น ชั้น G, เซ็นทรัลโคราช ชั้น 1 และเซ็นทรัลอุดรธานี ชั้น 3 นะคะ"
            else:
                e1 = f"{call_name}คะ หน้าร้านเรามี 3 สาขาคือ เซ็นทรัลขอนแก่น ชั้น G, เซ็นทรัลโคราช ชั้น 1 และเซ็นทรัลอุดรธานี ชั้น 3 ค่ะ แต่ถ้าไม่สะดวกแวะสาขา สั่งออนไลน์ส่งฟรี EMS 1–2 วันถึงบ้านเลยนะคะ"
            e2 = f"ออนไลน์ของพร้อมส่งราคา {price_label} เก็บเงินปลายทาง (COD) ไม่บวกเพิ่ม แกะเช็คก่อนได้ และใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ" + (" (โปรคู่ 2 ตัว 2,400 บาท)" if allow_2400 else "")
            e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูเช็กไซส์ให้เลยค่ะ?")
        else:
            e1 = f"{call_name}คะ หน้าร้านของเราอยู่ที่ {branch_desc} ค่ะ รุ่นงานปักฉลุมีครบไซส์ M–4XL มีห้องให้ลองใส่จริงหลายแบบเลยนะคะ"
            e2 = "แวะมาลองที่ร้านได้เลยค่ะ ตอนนี้หน้าร้านมีโปรซื้อ 1 ตัวลด 10%, 2 ตัวลด 20% และครบ 3,000 แถมเสื้อยืด 1 ตัวด้วยค่ะ"
            e3 = _close_e3(f"{call_name}ใส่เอวเท่าไหร่คะ แวะมาวันไหนดี เดี๋ยวเช็กไซส์ที่สาขาไว้ให้ค่า")
        return [e1, e2, e3]

    if intent == "ASK_COD":
        e1 = f"{call_name}คะ มีเก็บปลายทาง (COD) ส่งฟรี EMS 1–2 วันถึงบ้าน ไม่มีบวกค่าส่งหรือค่าปลายทางเพิ่มเลยค่ะ"
        e2 = f"ของพร้อมส่งราคา {price_label} รับของแล้วแกะเช็กงานก่อนจ่ายได้ และใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"
        e3 = _close_e3(f"รับกี่ตัวดีคะ{call_name} ปกติใส่เอวเท่าไหร่คะ แจ้งไซส์พร้อมชื่อ ที่อยู่ เบอร์โทรมาได้เลยได้เลยค่ะ?")
        return [e1, e2, e3]

    if facts_last.get("wants_dark") or facts_last.get("wants_light") or any(k in last_cust for k in ["อ้วน", "พลาง", "พราง", "เก็บพุง"]):
        if facts_last.get("wants_dark") or "สีเข้ม" in last_cust:
            e1 = f"แนะนำสียีนส์เข้มเลยค่ะ{call_name} ใส่แล้วช่วยพรางสัดส่วนและทำให้ช่วงขาดูเรียวยาวขึ้นเยอะมาก ผ้ายีนส์ยืดเนื้อนิ่มเก็บพุงสบายๆ ครบถึงไซส์ 4XL (เอว 38–40 สะโพก 48–50\") เลยค่ะ"
        elif facts_last.get("wants_light"):
            e1 = f"โทนสียีนส์ฟอกสว่างใส่แล้วดูสดใสขับผิวและแมตช์กับเสื้อได้ง่ายค่ะ{call_name} ผ้ายืดนิ่มพรางสัดส่วนได้ดี ครบไซส์ M–4XL เลยนะคะ"
        else:
            e1 = f"{call_name}คะ รุ่นนี้ออกแบบมาช่วยพรางหน้าท้อง-สะโพกและเก็บทรงสำหรับคนมีเนื้อมีพุงโดยเฉพาะ ผ้ายีนส์ยืดนิ่มยืดตามตัว มีถึง 4XL (เอว 38–40 ยืดเต็มที่ ~41–42\" สะโพก 48–50\") เลยค่ะ"
        e2 = (
            f"ราคาตัวละ {price_label} "
            + (f"ที่ {branch_desc} มีห้องลองและโปรลด 10–20% ด้วยนะคะ" if branch != "ONLINE" else ("ส่งฟรี EMS / เก็บปลายทางไม่บวกเพิ่ม (ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ)" if not allow_2400 else "ส่งฟรี EMS / เก็บปลายทางไม่บวกเพิ่ม (จับคู่ 2 ตัว 2,400 บาท ใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ)"))
        )
        e3 = f"ปกติ{call_name}ใส่กางเกงเอวประมาณเท่าไหร่คะ เดี๋ยวหนูเทียบไซส์พอดีตัวและส่งรูปสี{'เข้ม' if facts_last.get('wants_dark') else ''}สวยๆ ให้ชมค่ะ?"
        return [e1, e2, e3]

    if not is_followup and any(k in last_cust for k in ["ซับใน", "มีซับ", "มีทรัพ", "กลัวคัน", "คันไหม", "คันมั้ย"]):
        e1 = f"ไม่มีซับในนะคะ{call_name} แต่ด้านในงานปักเก็บเรียบร้อย และผ้ายีนส์ฟอกนุ่มมาก ใส่แล้วไม่คันไม่ระคายเคืองแน่นอนค่ะ (ขายมาหลายพันตัวลูกค้าชมใส่สบายค่ะ)"
        e2 = f"ของพร้อมส่งครบไซส์ M–4XL ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึง หรือเก็บเงินปลายทางไม่บวกเพิ่ม (ใส่ไม่พอดีเปลี่ยนได้ค่ะ)"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ แจ้งเอวไว้ให้หนูเช็กไซส์ให้เลยค่ะ?")
        return [e1, e2, e3]

    if not is_followup and any(k in last_cust for k in ["สม้อก", "สม็อก", "ยางยืดหลัง", "ยางยืดข้างหลัง", "เอวยางยืด"]):
        e1 = f"{call_name}คะ รุ่นนี้ไม่ใช่เอวสม็อกยางยืดนะคะ แต่เป็นผ้ายีนส์ยืดทั้งตัว ยืดหยุ่นตามตัวได้อีก 1–2 นิ้ว ใส่สบายไม่อึดอัดและเก็บหน้าท้องสวยกว่ายางยืดค่ะ"
        e2 = f"ของพร้อมส่งครบไซส์ M–4XL ราคา {price_label} ส่งฟรี EMS 1–2 วันถึง เก็บเงินปลายทางไม่บวกเพิ่ม และใส่ไม่พอดีเปลี่ยนไซส์ได้ค่ะ"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ แจ้งเอวและชื่อ-ที่อยู่-เบอร์โทรให้หนูเตรียมจัดส่งได้เลยค่ะ?")
        return [e1, e2, e3]

    if not is_followup and any(k in last_cust for k in ["เป้าถึงเอว", "ความยาวเป้า", "ปลายขากว้าง", "รอบปลายขา"]):
        e1 = f"{call_name}คะ รุ่นนี้เป้าสูงประมาณ 13 นิ้ว (ทรงเอวสูงเก็บพุง) ส่วนปลายขาหน้าผ้ากว้างประมาณ 10–14 นิ้ว (รอบขา 20–28 นิ้ว ตามทรงขากระบอกหรือขาบาน) ค่ะ"
        e2 = f"ผ้ายีนส์ยืดนิ่มยืดได้อีก 1–2 นิ้ว ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึง เก็บเงินปลายทางไม่บวกเพิ่มค่ะ"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ เดี๋ยวหนูเช็กไซส์ให้เลยค่ะ?")
        return [e1, e2, e3]

    if not is_followup and any(k in last_cust for k in ["เย็บปลายขา", "เย็บขา"]):
        e1 = f"ปกติปลายขาเป็นงานเย็บจากโรงงานค่ะ{call_name} ถ้าอยากให้ที่ร้านจ้างช่างนอกตัด/เย็บปลายขาขึ้นให้ มีค่าบริการเย็บขาเพิ่ม 50 บาทค่ะ"
        e2 = f"หรือถ้าเป็นรุ่นความยาว 35–39 นิ้ว ลูกค้าสามารถพับหรือตัดขาเองได้ไม่เสียทรงค่ะ (ราคาตัวละ {price_label} ส่งฟรี EMS / เก็บปลายทางไม่บวกเพิ่ม)"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่และสูงเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ?")
        return [e1, e2, e3]

    if not is_followup and any(k in last_cust for k in ["สั่งยังไง", "สังยังไง", "สั่งซื้อยังไง", "วิธีสั่ง", "สั่งแบบไหน"]):
        e1 = f"สั่งง่ายมากเลยค่ะ{call_name} เพียงแจ้งไซส์หรือรอบเอว-สะโพกที่ใส่ แล้วเลือกส่งแบบโอนส่งฟรี EMS หรือเก็บเงินปลายทางไม่บวกเพิ่มค่ะ"
        e2 = f"ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึงบ้าน แกะเช็คของก่อนจ่ายได้ และถ้าใส่ไม่พอดีสามารถเปลี่ยนไซส์ได้ค่ะ"
        e3 = _close_e3(f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ ขอชื่อ ที่อยู่ เบอร์โทรมาได้เลยได้เลยค่ะ?")
        return [e1, e2, e3]

    if is_compliment:
        item_label = "กระโปรงยีนส์ปักฉลุ" if is_skirt else ("กางเกงยีนส์ขาสั้น" if is_shorts else "กางเกงยีนส์ปักฉลุ")
        if branch != "ONLINE":
            branch_short = {"KORAT": "เซ็นทรัลโคราช", "KKC": "เซ็นทรัลขอนแก่น", "UDN": "เซ็นทรัลอุดรธานี"}.get(branch, branch_desc)
            e1 = f"ขอบคุณมากๆ เลยค่ะ{call_name} 💖 คลิป/แอดที่พี่ทักเข้ามาเป็นงานจริงที่หน้าร้านสาขา {branch_desc} เลยค่ะ"
            e2 = f"แวะมาลองจริงที่ {branch_short} ได้สบายๆ เลยนะคะ โปรหน้าร้านตอนนี้ซื้อ 1 ตัวลด 10%, 2 ตัวลด 20% และครบ 3,000 แถมเสื้อยืด 1 ตัวค่ะ"
            e3 = f"รุ่น{item_label}ผ้ายีนส์ยืดนิ่มเก็บทรงสวย ทำไซส์ M–4XL (เอว 26–42 นิ้ว) ราคาตัวละ {price_label} ค่ะ"
            e4 = f"{call_name}อยู่แถวไหนคะ แวะลองที่ {branch_short} วันไหนดี หรือแจ้งเอวมาเช็กไซส์ก่อนได้ค่า"
            return [e1, e2, e3, e4]
        e1 = f"ขอบคุณมากๆ เลยค่ะ{call_name} 💖 รุ่น{item_label}ตัวนี้ลูกค้าใส่จริงชมทุกคนเลยค่ะว่าทรงสวยเก็บพุง ผ้ายีนส์ยืดนิ่มใส่สบายมาก (ทำไซส์ M–4XL เอว 26–42 นิ้วค่ะ)"
        e2 = (
            f"ตอนนี้พร้อมส่งราคา {price_label} ส่งฟรี EMS หรือเก็บเงินปลายทาง (COD) ไม่บวกเพิ่ม "
            + ("(โปรจับคู่ 2 ตัว 2,400 บาทคุ้มมากค่ะ)" if allow_2400 else "")
        )
        e3 = f"{call_name}รับเป็นรุ่นนี้สักตัวเลยไหมคะ ปกติใส่เอว-สะโพกประมาณเท่าไหร่ เดี๋ยวหนูเช็กไซส์ที่ใส่สวยเป๊ะให้เลยค่ะ?"
        return [e1, e2, e3]

    if is_shirt:
        e1 = f"มีรุ่นเสื้อของร้านเราให้เลือกใส่เข้าชุดด้วยนะคะ{call_name} เดี๋ยวหนูให้แอดมินส่งแบบเสื้อพร้อมเช็กไซส์รอบอกให้ชมทันทีเลยค่ะ"
        e2 = "ถ้าสนใจรับคู่เซ็ตเสื้อ+กางเกงยีนส์ปักฉลุก็คุ้มมากค่ะ (กางเกง/กระโปรงออนไลน์ส่งฟรี EMS 1–2 วันถึง เก็บปลายทางไม่บวกเพิ่ม หน้าร้านมีโปรลด 10–20% ค่ะ)"
        e3 = f"ปกติ{call_name}ใส่เสื้อรอบอกประมาณกี่นิ้ว และสนใจกางเกง/กระโปรงไซส์ไหนคู่กันด้วยไหมคะ?"
        return [e1, e2, e3]

    # Quick conversational ack on a continuing thread ("ค่ะ", "จ้า", "โอเค") -> warm & gently nudge, NEVER match sentences just ending in คะ!
    if has_prior_reply and not is_followup and not is_compliment and intent == "GREETING_INTEREST" and re.match(
        r"^(?:ได้|โอเค|ok|รับทราบ|อืม|อ่อ|อ๋อ|ค่ะ|คะ|ค่า|จ้า|จร้า|นะคะ|นะค่ะ|ครับ|คับ)+[!.\s🙏❤️🥰👍]*$",
        last_cust.strip(),
    ):
        return [
            f"ได้ค่ะ{call_name} ถ้าเลือกแบบหรือเช็กไซส์ตรงไหนเพิ่ม ทักหนูเช็กไซส์ให้ได้เลยนะคะ (ช่วงนี้บางไซส์ออกไวมากค่ะ)",
            "แจ้งเอว-สะโพกทิ้งให้หนูคัดตัวที่ใส่สวยและคุ้มโปรที่สุดไว้ให้ได้เลยนะคะ 🙏",
        ]

    # GREETING_INTEREST / ASK_STOCK_MODEL + Returning VIP check
    vip = find_customer_crm(customer_name)
    ad_hint = "" if has_prior_reply else ("จากคลิป/แอดที่พี่ทักเข้ามา " if (ad_context or ad_intro) else "")
    greet_prefix = "" if has_prior_reply else "สวัสดีค่ะ"
    base_item = "กระโปรงยีนส์ปักฉลุ" if is_skirt else ("กางเกงยีนส์ขาสั้น" if is_shorts else "กางเกงยีนส์ปักฉลุ")
    item_label = f"{base_item} ({ad_sku})" if ad_sku else base_item
    if vip and not is_followup and not has_prior_reply and not any(k in last_cust for k in ["เปลี่ยน", "เป้ายิ้ม", "ตำหนิ", "ผิด", "แก้"]):
        prev_sku = vip.get("last_sku") or "รุ่นเดิม"
        e1 = f"ยินดีต้อนรับกลับมานะคะ{call_name} รุ่น{item_label}ตอนนี้มีของพร้อมส่งครบไซส์ M–4XL เลยนะคะ"
        e2 = f"หนูมีข้อมูลเดิมของ{call_name} อยู่แล้ว (รอบก่อนรับ {prev_sku}) ส่งฟรี EMS หรือเก็บปลายทางไม่บวกเพิ่มเหมือนเดิมค่ะ"
        e3 = f"รอบนี้{call_name}รับไซส์เดิมที่อยู่เดิมเลยไหมคะ ปลายทางเหมือนเดิมนะคะ?"
        return [e1, e2, e3]

    if branch != "ONLINE":
        branch_short = {"KORAT": "เซ็นทรัลโคราช", "KKC": "เซ็นทรัลขอนแก่น", "UDN": "เซ็นทรัลอุดรธานี"}.get(branch, branch_desc)
        e1 = f"{greet_prefix}{call_name}{'คะ ' if has_prior_reply else ' '}{ad_hint}หน้าร้านของเราอยู่ที่ {branch_desc} นะคะ"
        e2 = f"แวะมาลองที่ {branch_short} ได้สบายๆ เลยนะคะ โปรหน้าร้านตอนนี้ซื้อ 1 ตัวลด 10%, 2 ตัวลด 20% และครบ 3,000 บาทแถมฟรีเสื้อยืด 1 ตัวค่ะ"
        e3 = f"รุ่น{item_label}ผ้ายีนส์ยืดนิ่มทำไซส์ตั้งแต่ M–4XL (เอว 26–42 นิ้ว) ราคาตัวละ {price_label} ค่ะ"
        e4 = f"{call_name}แวะมาลองที่ {branch_short} วันไหนดีคะ หรือแจ้งเอวมาให้หนูเช็กไซส์ไว้ให้ก่อนได้ค่า"
        return [e1, e2, e3, e4]

    e1 = _pick_var([
        f"{greet_prefix}{call_name}{'คะ ' if has_prior_reply else ' '}{ad_hint}รุ่น{item_label}ของพร้อมส่งครบไซส์ M–4XL (เอว 26–42 นิ้ว) ผ้ายีนส์ยืดนิ่มใส่สบาย มีหน้าร้านจริงของตรงปกค่ะ",
        f"{greet_prefix}{call_name}{'คะ ' if has_prior_reply else ' '}รุ่น{item_label}มีของพร้อมส่งครบไซส์ M–4XL (เอว 26–42 นิ้ว) ผ้ายืดนิ่มเก็บทรงสวย ตรงปก 100% ค่ะ",
        f"{greet_prefix}{call_name}{'คะ ' if has_prior_reply else ' '}รุ่น{item_label}ผ้ายีนส์ยืดนิ่ม ใส่สบายไม่รั้งเป้า มีครบไซส์ M–4XL พร้อมส่งเลยนะคะ",
    ], "greet_e1")
    e2 = _pick_var([
        f"ราคาตัวละ {price_label} ส่งฟรี EMS 1–2 วันถึง หรือเก็บเงินปลายทางไม่บวกเพิ่ม"
        + (" (โปรคู่ 2 ตัว 2,400 บาทคุ้มมากค่ะ)" if allow_2400 else " (ใส่ไม่พอดีส่งเปลี่ยนได้ค่ะ)"),
        f"ตัวละ {price_label} ส่งฟรี EMS / เก็บปลายทางไม่บวกเพิ่ม แกะเช็คหน้าบ้านก่อนจ่ายได้นะคะ"
        + (" (รับ 2 ตัวเหลือ 2,400 บาทค่ะ)" if allow_2400 else ""),
        f"ราคา {price_label} พร้อมส่งรอบวันนี้เลยค่ะ ฟรี EMS 1–2 วันถึง หรือปลายทางไม่บวกเพิ่ม ใส่ไม่ได้เปลี่ยนไซส์ได้ค่ะ",
    ], "greet_e2")
    e3 = _close_e3(_pick_var([
        f"ปกติ{call_name}ใส่เอวเท่าไหร่คะ รับโอนหรือเก็บเงินปลายทางดีคะ ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า?",
        f"{call_name}ใส่เอวประมาณกี่นิ้วคะ โอนหรือเก็บเงินปลายทางแจ้งหนูเช็กไซส์พร้อมส่งวันนี้ได้เลยนะคะ?",
        f"แจ้งรอบเอวของ{call_name} พร้อมเลือกโอนหรือปลายทางมาได้เลยค่ะ เดี๋ยวหนูเช็กไซส์แพ็กส่งให้เลยค่า?",
    ], "greet_e3"))
    return [e1, e2, e3]


# Visually verified Meta permanent reusable attachment IDs (never expire unlike CDN URLs)
CURATED_ATTACHMENTS = {
    "SIZE_CHART": "1857306062190394",         # Clear M-4XL size chart board + real jeans
    "BRANCH_KKC": "28941682505460629",        # Central Khon Kaen storefront
    "BRANCH_UDN": "1438370284538274",         # Central Udon storefront
    "BRANCH_KORAT": "2228176728130443",       # Central Korat storefront
    "BRANCH_KKC_2": "1471592311733779",       # Central Khon Kaen storefront 2
    "BRANCH_UDN_2": "1761824871569198",       # Central Udon storefront 2
    "BRANCH_KORAT_2": "1948095589506224",     # Central Korat storefront 2
    "SKIRT": "2526174217871126",              # A-line embroidered denim skirt on model
    "SKIRT_CHOICE": "2134820130482245",       # Dark + light lace-hem skirts held in store
    "STYLE_FLARE": "29138109175828179",       # Flared embroidered jeans on model
    "PRODUCT_FLOWER": "1959782458794345",     # Light-wash flower embroidered jeans at counter
    "PRODUCT_RHINESTONE": "1014104184291093", # Side-crystal straight jeans in store
    "PRODUCT_SUNFLOWER": "937712419275470",   # Sunflower embroidered jeans on model
}

BRANCH_IMAGES = {
    "KORAT": [
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_KORAT']}",
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_KORAT_2']}",
    ],
    "KKC": [
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_KKC']}",
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_KKC_2']}",
    ],
    "UDN": [
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_UDN']}",
        f"attachment_id:{CURATED_ATTACHMENTS['BRANCH_UDN_2']}",
    ],
}


def pick_images_for_reply(
    messages: List[Dict[str, Any]],
    intent: str,
    branch: str = "ONLINE",
    ad_context: str = "",
    is_followup: bool = False,
    followup_stage: int = 0,
    ad_photo_urls: Optional[List[str]] = None,
) -> List[str]:
    """STRICT ZERO-WRONG-PHOTO POLICY:
    1) Verified SIZE_CHART when customer explicitly asks for size chart.
    2) Exact Ad-Post photos (pulled directly from this chat's exact ad_id) ONLY when customer asks to see photos/colors.
    3) NEVER guess random product or branch photos.
    """
    if is_followup or not messages:
        return []
    last_c = next(((m.get("text") or "").strip().lower() for m in reversed(messages) if m.get("sender_role") == "customer"), "")
    # 1) ALWAYS send SIZE_CHART when customer explicitly asks for size chart (NEVER block just because admin sent a product photo!)
    already_sent_chart = any(
        m.get("sender_role") in ("admin", "bot") and ("ตารางไซส์ M" in (m.get("text") or "") or "[BOT_SENT_IMAGE]" in (m.get("text") or ""))
        for m in messages[-4:]
    )
    if "SIZE_CHART" in CURATED_ATTACHMENTS and re.search(r"(ตารางไซ|ตารางขนาด|ขอตาราง|ดูตาราง|ขอดูไซ|ขอดูขนาด)", last_c):
        if not already_sent_chart:
            return [f"attachment_id:{CURATED_ATTACHMENTS['SIZE_CHART']}"]
        return []
    recent_page_imgs = any(
        m.get("sender_role") in ("admin", "bot") and "[ADMIN_SENT_IMAGE]" in (m.get("text") or "")
        for m in messages[-6:]
    )
    if recent_page_imgs:
        return []
    if ad_photo_urls and re.search(r"(ขอดูรูป|ขอดูสี|มีกี่สี|ขอดูงานจริง|ขอดูชัด|ส่งรูป|ดูสีจริง|ดูรูปจริง)", last_c):
        return [u for u in ad_photo_urls[:2] if u]
    return []


def pick_image_for_reply(
    messages: List[Dict[str, Any]],
    intent: str,
    branch: str = "ONLINE",
    ad_context: str = "",
    is_followup: bool = False,
) -> Optional[str]:
    imgs = pick_images_for_reply(messages, intent, branch, ad_context, is_followup)
    return imgs[0] if imgs else None


def _resolve_fast_model(settings: Dict[str, str]) -> str:
    m = (settings.get("gemini_model") or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")).strip()
    return "gemini-2.5-flash" if (not m or m in ("gemini-3.8-flash", "gemini-3-flash-preview")) else m


def analyze_customer_image_with_gemini(image_url: str) -> Optional[Dict[str, Any]]:
    """Use Gemini Vision (when GEMINI_API_KEY is set) to OCR slips, address screenshots, or product photos."""
    settings = get_settings()
    api_key = os.getenv("GEMINI_API_KEY") or settings.get("GEMINI_API_KEY", "")
    model_name = _resolve_fast_model(settings)
    if not api_key or not image_url:
        return None
    try:
        import requests as _req
        from google import genai
        from google.genai import types

        img_bytes = _req.get(image_url, timeout=15).content
        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        prompt = (
            "วิเคราะห์รูปภาพที่ลูกค้าส่งมาในแชทร้านยีนส์ ตอบเป็น JSON เท่านั้น: "
            '{"type": "SLIP" | "ADDRESS" | "PRODUCT" | "OTHER", '
            '"extracted_text": "สรุปยอดโอน/ชื่อ-ที่อยู่-เบอร์โทร/รุ่นสินค้าที่เห็นในภาพ", '
            '"amount": 0}'
        )
        for cand_model in dict.fromkeys([model_name, "gemini-2.5-flash"]):
            try:
                resp = client.models.generate_content(
                    model=cand_model,
                    contents=[
                        types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.1),
                )
                return json.loads(resp.text)
            except Exception:
                continue
        return None
    except Exception as e:
        print(f"[BrainVision] Error: {e}")
        return None


LAST_LLM_STATUS: Dict[str, Any] = {"model": "", "ok": False, "error": "", "at": ""}


def generate_3enter_reply(
    customer_name: str,
    branch: str,
    intent: str,
    messages: List[Dict[str, Any]],
    already_covered: Dict[str, Any],
    ad_name: str = "",
    campaign_name: str = "",
    is_followup: bool = False,
    followup_stage: int = 0,
    ad_post_text: str = "",
) -> List[str]:
    """Generate 3 sequential Messenger bubbles tailored to Ad context, Chat history & Grill constraints."""
    settings = get_settings()
    api_key = os.getenv("GEMINI_API_KEY") or settings.get("GEMINI_API_KEY", "")
    model_name = _resolve_fast_model(settings)

    ad_context = " | ".join(
        p for p in [
            f"Campaign: {campaign_name}" if campaign_name else "",
            f"Ad: {ad_name}" if ad_name else "",
            f"Post: {ad_post_text}" if ad_post_text else "",
        ] if p
    )
    ads_kb = list_ad_knowledge()
    matched_ad_kb = next(
        (a for a in ads_kb if ad_name and a.get("ad_name") == ad_name),
        None,
    )
    patterns = list_learned_patterns(branch=branch)[:6]

    last_c_raw = next(((m.get("text") or "").lower() for m in reversed(messages or []) if m.get("sender_role") == "customer"), "")

    # Deferral / polite-close guard: never re-pitch a customer who just said "ไว้ดูก่อน / ยังไม่สั่ง / ขอบคุณ"
    if not is_followup and last_c_raw and len(last_c_raw) <= 80 and not _is_english_query(last_c_raw):
        _q = any(k in last_c_raw for k in ("?", "ไหม", "มั้ย", "เท่าไหร่", "เท่าไร", "เอว", "สะโพก", "ไซส์", "ราคา", "โอน", "ปลายทาง", "ที่อยู่", "เปลี่ยน", "ตำหนิ", "ผิด"))
        if not _q:
            if any(k in last_c_raw for k in ("ไว้ดู", "ดูก่อน", "ยังไม่สั่ง", "ยังไม่เอา", "ยังไม่รับ", "คิดดูก่อน", "ไว้ก่อน", "ไว้โอกาสหน้า", "เดี๋ยวแวะ", "ไว้แวะ", "ถามเฉย", "ดูเฉย")):
                already_polite_closed = any(
                    m.get("sender_role") in ("bot", "admin")
                    and any(ck in (m.get("text") or "") for ck in ("ไม่เป็นไร", "ทักหนูได้ตลอด", "พร้อมเมื่อไหร่ทัก"))
                    for m in (messages or [])[-10:]
                )
                if already_polite_closed:
                    return []
                return ["ได้เลยค่ะพี่ ไม่เป็นไรเลยน้า พร้อมเมื่อไหร่ทักหนูได้เลยค่ะ"]
            if any(k in last_c_raw for k in ("ขอบคุณ", "ขอบพระคุณ", "รับทราบ", "โอเค", "เรียบร้อยแล้ว")):
                return []
    # Post-order guard: never interrupt a JUST-closed order from human admin (within last 12h ONLY — never block returning VIPs from days/weeks ago!)
    if not is_followup and messages:
        from grill_engine import parse_iso_dt as _pdt
        last_c_dt_guard = next((_pdt(m.get("created_at")) for m in reversed(messages) if m.get("sender_role") == "customer" and _pdt(m.get("created_at"))), None)
        recent_tail = messages[-6:]
        has_recent_order_close = False
        for m in recent_tail:
            if any(k in (m.get("text") or "") for k in ("สรุปออเดอร์การสั่งซื้อ", "รับออเดอร์ค่ะ", "คุณร้องขอไป ฿", "ทำเครื่องหมายคำสั่งซื้อว่า")):
                m_dt_guard = _pdt(m.get("created_at"))
                if not last_c_dt_guard or not m_dt_guard or (last_c_dt_guard - m_dt_guard).total_seconds() <= 12 * 3600:
                    has_recent_order_close = True
                    break
        has_new_followup_question = any(
            k in last_c_raw for k in ("อีก", "เพิ่ม", "เสื้อ", "กระโปรง", "รุ่นนี้", "รุ่นอื่น", "ตัวนี้", "สนใจ", "ราคา", "กี่บาท", "ไซส์", "เอว", "หนาไหม")
        )
        if has_recent_order_close and not has_new_followup_question:
            return []

    facts_check = _extract_body_facts(last_c_raw, last_cust_only=last_c_raw)
    # Smart Free-Tier Quota Optimizer:
    # Reserve Gemini 3.1 Flash-Lite 100% for ALL live INSTANT_REPLY + hot early Follow-up stages (0..2);
    # use crisp 3-Enter templates for late Follow-up stages (3..7) so 540 free req/day covers ~1,200+ turns/day at 0 THB!
    use_deterministic_only = (
        not api_key
        or intent in ("AFTER_SALES_THANKS", "SHIPPING_TRACKING")
        or (is_followup and followup_stage >= 3)
    )
    if not use_deterministic_only:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

            chat_lines = []
            for m in messages[-16:]:
                role = "ลูกค้า" if m.get("sender_role") == "customer" else "แอดมิน/บอท"
                txt = (m.get("text") or "").strip()
                if txt.startswith("[IMAGE:"):
                    txt = "(ลูกค้าส่งรูปภาพสินค้า)"
                elif txt == "[ADMIN_SENT_IMAGE]":
                    txt = "(แอดมินส่งรูปภาพ)"
                elif txt == "[STICKER]":
                    txt = "(ลูกค้าส่งสติกเกอร์สนใจสินค้า)"
                elif not txt:
                    continue
                chat_lines.append(f"- {role}: {txt}")
            chat_history_str = "\n".join(chat_lines) if chat_lines else "(ลูกค้าเพิ่งทักเข้ามา)"
            latest_cust_line = "(ลูกค้ากดไลก์/ส่งสติกเกอร์สนใจสินค้า)" if last_c_raw.strip() == "[sticker]" else (last_c_raw.strip() or "(ลูกค้าส่งรูปภาพ/สติกเกอร์)")

            patterns_str = "\n".join(
                f"- [{p['topic']} / {p['customer_intent']}] ลูกค้า: \"{p['customer_example']}\" -> แอดมิน: \"{p['admin_reply_example']}\""
                for p in patterns
            )

            # Auto-detect VIP Returning Customer from chat history (prior order/address + prior size)
            all_hist_txt = " ".join((m.get("text") or "") for m in (messages or []))
            saved_addr_raw = _extract_saved_address_from_history(messages or [])
            saved_addr_short = re.sub(r"\s+", " ", saved_addr_raw).strip()[:95] if saved_addr_raw else ""
            has_past_purchase = bool(
                saved_addr_short
                or re.search(r"(สรุปออเดอร์|รับออเดอร์|จัดส่งให้|ที่อยู่\s*:|เบอร์\s*:|0[689]\d[\-\s]?\d{3}[\-\s]?\d{4}|รหัส\s*:|ตำบล|อำเภอ|แขวง|เขต)", all_hist_txt)
            )
            past_size_matches = re.findall(r"\b(4XL|3XL|2XL|XL|L|M)\b", all_hist_txt.upper())
            past_size_hint = past_size_matches[-1] if past_size_matches else ""
            addr_clause = f" | ที่อยู่เดิมที่ดึงได้จากแชท: \"{saved_addr_short}\"" if saved_addr_short else ""
            vip_returning_rule = (
                f"- กฎ VIP ลูกค้าเก่าเคยซื้อแล้ว (พบประวัติสั่งซื้อเดิม! ไซส์เดิม={past_size_hint or 'เช็กจากแชทข้างบน'}{addr_clause}): "
                "ถ้าลูกค้าทักมาสนใจซื้อเพิ่ม (ไม่ได้มาตามของ/เปลี่ยนของ/เคลม/แจ้งได้รับของแล้ว) **ต้องโชว์กึ๋นจำลูกค้าได้ทันที!** "
                "ทวนไซส์เดิม + ที่อยู่เดิมแบบเนียนๆ เช่น 'รอบก่อนพี่รับไซส์เดิม ส่งที่อยู่เดิมเลยใช่ไหมคะ ไม่ต้องพิมพ์ใหม่' + อัพเซลตรงตามราคาโพส 24 ชม. + ปิดด้วย 'รับปลายทางส่งฟรีเหมือนเดิมเลยนะคะ' (ห้ามพ่น 2,400/1,590 ถ้าไม่ใช่รุ่น 1,290 และห้ามคิดยอดเงินรวมเอง!)"
                if has_past_purchase
                else "- กฎอัพเซล + ทริคเร่งปิดแบบมีกึ๋น (ห้ามถามไปเรื่อย ห้ามยัดเยียดข้ามราคา!): (1) ใช้ Assumptive Close ให้เลือก 2 ทาง ('รับสีฟ้าหรือสีดำดีคะ' / 'รับโอนหรือปลายทางแกะเช็กหน้าบ้านดีคะ') + ย้ำส่งทันรอบแพ็กวันนี้ + รับประกันเปลี่ยนไซส์ได้ (2) พอรู้ไซส์แล้ว ให้ขอชื่อ-ที่อยู่-เบอร์โทร + โอน/ปลายทางจบในเทิร์นเดียว (3) ยึดราคาโพส 24 ชม. 100% (1,290->2,400/1,590 | 1,100-1,190->2,200 | 1,090->2,100 | 990/ไม่รู้ราคา->ไม่ระบุตัวเลข) (4) ห้ามคำนวณยอดรวมบิลเองเด็ดขาด!"
            )

            # STRICT CURRENT-SESSION PRICE & POST LOCK (scan ONLY active 24h session + ad_context so yesterday's promo or last week's order NEVER overrides today's post!)
            session_24h_msgs = _recent_session_messages(messages or [], hours=24)
            session_24h_txt = " ".join((m.get("text") or "") for m in session_24h_msgs)
            price_scan_blob = f"{ad_context} {session_24h_txt}"
            chat_has_1999 = bool(re.search(r"(?:1,?999|โปรเซนทรัล\s*1\s*แถม\s*1|Live\s*โปร\s*1\s*แถม\s*1|1\s*แถม\s*1|โปรไลฟ์|คละทุกรุ่น)", price_scan_blob, re.I))
            chat_has_2300 = (not chat_has_1999) and bool(re.search(r"(?:2,?300|ได้ฟรี\s*1|รวม\s*3\s*ชิ้น)", price_scan_blob))
            chat_has_1950 = (not chat_has_1999) and (not chat_has_2300) and bool(re.search(r"(?:1\s*แถม\s*1|1,?950)", price_scan_blob))
            chat_has_1090 = bool(re.search(r"(?:\b1,?090\b|\b2,?100\b|สี่ส่วน|ยาว\s*26|XRP70)", price_scan_blob, re.I))
            chat_has_990 = bool(re.search(r"\b990\b", price_scan_blob))
            chat_has_1100 = bool(re.search(r"\b(?:1,?100|1,?111|1,?140|1,?190|2,?200)\b", price_scan_blob))
            chat_has_1290 = bool(re.search(r"\b1,?290\b", price_scan_blob)) and not (chat_has_1999 or chat_has_2300 or chat_has_1950 or chat_has_1090 or chat_has_990 or chat_has_1100)
            if chat_has_1999:
                price_lock_rule = "- ล็อกโปร 1 แถม 1 วันนี้ 100%: โปร 1 แถม 1 ราคา 1,999.- (ตกตัวละ 999฿) เท่านั้น! ห้ามพูด 2,300, 1,950, 2,400 หรือ 1,590 เด็ดขาด!"
            elif chat_has_2300:
                price_lock_rule = "- ล็อกโปรไลฟ์แชทนี้ 100%: ซื้อ 2 ตัว แถมฟรีเสื้อยืด 1 ตัว (รวม 3 ชิ้น) จ่ายเพียง 2,300 บาท เท่านั้น! ห้ามพูด 1,950 หรือ 2,400 เด็ดขาด!"
            elif chat_has_1950:
                price_lock_rule = "- ล็อกโพส/ราคาแชทนี้ 100%: โพสโปร 1 แถม 1 = 1,950 บาท (โอนส่งฟรี / ปลายทาง +50 = 2,000) ห้ามพูด 1,290, 2,400 หรือ 1,590 เด็ดขาด!"
            elif chat_has_1090:
                price_lock_rule = "- ล็อกโพส/ราคาแชทนี้ 100%: โพสยีนส์สี่ส่วนปักฉลุ (มี 2 สี: ฟ้า 🩵 / ดำ 🖤, ยาว 26 นิ้ว) ราคา 1,090 / โปร 2 ตัว 2,100 เท่านั้น! ห้ามพูด 1,290, 2,400, 1,950 หรือ 1,590 เด็ดขาด!"
            elif chat_has_1100:
                price_lock_rule = "- ล็อกโพส/ราคาแชทนี้ 100%: รุ่น 1,100/1,190 -> โปร 2 ตัว 2,200 บาท เท่านั้น! ห้ามคำนวณลดราคาเอง และห้ามพูด 1,290, 2,400, 1,950 หรือ 1,590 เด็ดขาด!"
            elif chat_has_990:
                price_lock_rule = "- ล็อกโพส/ราคาแชทนี้ 100%: รุ่นโปร 990 (ยีนส์เพชรขาบาน ยาว 35 นิ้ว มีสีเดียวตามโพส) เท่านั้น! ห้ามคำนวณลดราคาเอง และห้ามพูด 1,290, 2,400, 1,950 หรือ 1,590 เด็ดขาด! ให้อัพเซลเป็น 'รับ 2 ตัวไว้สลับใส่ หรือรับเสื้อใส่คู่เพิ่มไหมคะ'"
            elif chat_has_1290:
                price_lock_rule = "- ล็อกโพส/ราคาแชทนี้ 100%: รุ่น 1,290 -> อัพเซลได้เฉพาะ 2 ตัว 2,400 หรือจับเซ็ตเสื้อ+กางเกง 1,590 เท่านั้น (ห้ามพูด 1,999 หรือ 1,950!)"
            else:
                if branch != "ONLINE":
                    price_lock_rule = (
                        f"- ล็อกราคาหน้าร้านสาขา {branch}: **ห้ามเลือก HANDOFF_ADMIN (ห้ามเงียบ!) เมื่อลูกค้าถามราคาหรือขอดูแบบ!** "
                        "ให้ตอบทันทีด้วยโปรจริงหน้าร้าน: หน้าร้านมีโปร 1 แถม 1 ราคา 1,999 บาท (ตกตัวละ 999฿) และงานยีนส์ปักฉลุปกติเริ่มต้น 990–1,290 บาท + ระบุจุดสังเกตสาขาให้ครบ + ถามทางเลือก A หรือ B ทันที!"
                    )
                else:
                    price_lock_rule = (
                        "- ล็อกราคาแชทนี้ (ยังไม่เห็นตัวเลขโพสตรงๆ): **ห้ามเลือก HANDOFF_ADMIN (ห้ามเงียบ!) เมื่อลูกค้าถาม 'ราคา' หรือ 'มีแบบมั้ยราคา'!** "
                        "ห้ามตอบกว้างๆ ว่า 'พันกว่าบาท' เด็ดขาด แต่ให้ตอบช่วงราคาจริงของร้านทันทีว่า 'ยีนส์ปักฉลุของร้านราคา 990–1,290 บาท ส่งฟรี EMS เก็บปลายทางไม่บวกเพิ่มค่ะ (สี่ส่วน 1,090 / ขายาว-กระโปรง 1,290)' "
                        "+ Enter 2 อัพเซล 2 ตัวคุ้มกว่า + Enter 3 ถามทางเลือก A หรือ B (ชอบสี่ส่วนหรือขายาว / ปกติใส่เอวเท่าไหร่) เพื่อปิดการขายทันที!"
                    )

            no_repeat_rules = [
                price_lock_rule,
                "- กฎเหล็ก #0 แยกโหมด 'บู๊ vs บุ๋น' + อัพเซลถูกจังหวะ (ห้ามโป๊ะเป็นบอท!): (1) สายบู๊/กำลังถามไซส์-สี-ราคา-พร้อมซื้อ -> สั้นคม 3 Enter โดย **Enter 2 แทรกอัพเซลตรงตามราคาโพสแชทนี้เสมอ** (รุ่น 1,290 -> คู่ 2 ตัว 2,400 / เซ็ตเสื้อ 1,590, รุ่น 1,100-1,190 -> คู่ 2 ตัว 2,200, รุ่น 1,090 สี่ส่วน -> จัดคู่ 2 สี ฟ้า+ดำ 2,100, รุ่น 990/ไม่ระบุราคา -> รับ 2 ตัวสลับใส่หรือจับคู่เสื้อ, หน้าร้าน -> 1 แถม 1 1,999 ตกตัวละ 999) + Enter 3 ปิดด้วยคำถาม Hook ให้ตอบกลับทันที | (2) สายบุ๋น/ลูกค้าบ่นไม่มั่นใจหุ่น ('อ้วน'/'มีพุง'/'ต้นขาใหญ่'/'ไม่มั่นใจ'/'กลัวใส่ไม่ได้') -> **ห้ามอัพเซล 2 ตัวในเทิร์นนี้เด็ดขาด!** ให้ปลอบและให้ความมั่นใจแบบพี่สาวคนจริง (ผ้ายืดนิ่มเก็บพุงพรางต้นขา มีถึง 4XL เอว 40 สะโพก 50) + ถามเอว/สะโพกเบาๆ แล้วค่อยอัพเซลเมื่อลูกค้าเลือกไซส์แล้ว | (3) เคสตามของ/เปลี่ยนไซส์/เคลม/แจ้งได้รับของแล้ว -> ห้ามอัพเซล เลือก HANDOFF_ADMIN หรือขอบคุณสั้นๆ ทันที | (4) ปฏิเสธ/เลื่อนซื้อ/สั่งแล้ว -> เลือก SKIP_CLOSED ทันที",
                vip_returning_rule,
                "- กฎเหล็ก #1 สูตร 3 Enter นักปิดการขายตัวท็อป (ต้องไวกว่าคน สั้นคมกว่าคน ฉลาดกว่าคน ห้ามเกริ่น 'ดีใจจังที่พี่สนใจ' / 'รุ่นนี้สวยมากค่ะพี่'!): "
                "Enter 1 = ตอบ Fact คำถามล่าสุดตรงเป้าแบบสั้นคม (4-10 คำ) | "
                "Enter 2 = ปิดจุดลังเล/เร่งรอบส่งวันนี้ หรืออัพเซลตรงราคารุ่นนั้น (ห้ามซ้ำจุดขายเดิมที่เคยพูดไปแล้วในแชทนี้!) | "
                "Enter 3 = **ต้องปิดด้วยคำถาม 'ทางเลือก A หรือ B' ที่มีกึ๋นให้ลูกค้าเลือกตอบทันทีทุกเทิร์น (ห้ามจบแบบประโยคบอกเล่าเฉยๆ และห้ามถามซ้ำประโยคเดิมกับ 4 ข้อความล่าสุด!)** เช่น: "
                "(ยังไม่รู้เอว) 'ปกติพี่ใส่เอวเท่าไหร่คะ ชอบใส่พอดีตัวหรือเผื่อหลวมนิดๆ ดีคะ' / "
                "(รู้ไซส์แล้ว) 'ไซส์นี้ใส่สวยพอดีเลย รับตัวเดียวหรือจับคู่ 2 ตัวคุ้มกว่าดีคะ' / "
                "(พร้อมปิด) 'ให้หนูล็อกแพ็กส่งรอบวันนี้เลย รับโอนหรือเก็บปลายทางแกะเช็กหน้าบ้านดีคะ' / "
                "(ถามสาขา) 'พี่แวะเข้าเซ็นทรัลวันนี้หรือพรุ่งนี้ดีคะ เดี๋ยวหนูแจ้งน้องหน้าร้านเตรียมไซส์ไว้ให้' / "
                "(ถามทรง/แบบ) 'พี่ชอบทรงกระบอกเก็บพุงหรือขาม้าพรางขาดีคะ เดี๋ยวหนูเลือกตัวปังสุดให้'",
                "- กฎเหล็ก #2 ห้ามใช้ '?' ในภาษาไทย และห้ามใช้คำโป๊ะบอท (สะดวก/ทางร้าน/ลองสวม/สบายใจ/มีบริการ/เกรดพรีเมียม/ขอบพระคุณ/รอให้บริการ/ยินดีต้อนรับด้วยความจริงใจ/เนื้อผ้ายีนส์ยืดนิ่มฟอกแล้ว)",
                "- กฎเหล็ก #3 ยึดราคาจากแชทแอดมิน/โพสก่อนเสมอ 100%: ห้ามคำนวณส่วนลดเอง (เช่น ห้ามคูณ 10%/20% ออกมาเป็น 1,806 เด็ดขาด!) และห้ามคิดเลขรวมยอดเงินโอน/แต่งราคาโปร 2 ตัวเองเด็ดขาด! ถ้าลูกค้าถาม 'โปร 2 ตัวเท่าไหร่' หรือต่อราคา แล้วในโพส/แชทแอดมินไม่ได้ระบุราคาโปร 2 ตัวนั้นไว้ชัดเจน ให้เลือก action='HANDOFF_ADMIN' ทันที ห้ามเดาตัวเลขเด็ดขาด!",
                "- กฎเหล็ก #4 ตอบตามภาษาที่ลูกค้าพิมพ์ล่าสุด 100% (ไทย/อังกฤษ/พม่า/ลาว)",
                "- กฎเหล็ก #5 ห้ามเดาไซส์ M ถ้ายังไม่รู้เอว, ห้ามเดารหัสสินค้า, ห้ามโกหกว่ามีของถ้าถามไซส์หมด, เอว >= 43 หรือถามหา 5XL/6XL (5เอ็ดแอล/5เอ็กซ์แอล) แจ้งตรงๆ อย่างสุภาพว่าใหญ่สุดคือ 4XL (เอว 38-40 ยืดสุด 42) และ**ห้ามตื๊อให้ลอง 4XL เด็ดขาด!**, และ**ถ้าลูกค้าบอกว่าเคยใส่ไซส์ไหนของร้านแล้วคับ/หลวม (เช่น 'เคยสั่ง M คับ ต้อง L แล้วมั้ง') ให้ขยับแค่ +1 ไซส์ตามที่ลูกค้าเคยใส่จริง (เช่น M -> L) ห้ามกระโดดข้ามไซส์ไปแย้งลูกค้าตามตารางแข็งๆ เด็ดขาด!**",
                "- กฎเหล็ก #6 ห้ามส่งพิกัดร้าน/โซน showcase/โปรลด 10-20% ซ้ำถ้าเคยส่งไปแล้วในแชทนี้! และถ้าลูกค้านัดวันเวลาแวะหน้าร้านแล้ว (เช่น 'วันเสาร์', 'บ่าย 3') ให้ตอบรับอบอุ่นสั้นๆ แค่ 1-2 บรรทัด ห้ามทวนพิกัดหรือถามซ้ำ!",
                "- กฎเหล็ก #7 ห้ามถามหรือพูดซ้ำสิ่งที่เพิ่งตอบไปใน 4 ข้อความล่าสุด (เช่น เพิ่งบอกไซส์ L / 2,100 / สีฟ้า-ดำ ไปเมื่อกี่วิก่อน แล้วลูกค้าพิมพ์เสริมแค่ 'เอว 29' -> ห้ามพ่นไซส์/ราคา/สีซ้ำรอบ 2 ให้เลือก SKIP_CLOSED หรือตอบสั้น 1 บรรทัดพอ!) และห้ามใช้ภาษาแปลกๆ แบบ 'รับที่อยู่จัดส่งทางไหนดีคะ' (ให้ใช้ 'ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า' แทน)",
                "- กฎเหล็ก #8 อ่านรวมทุกข้อความที่ลูกค้าพิมพ์รัวติดกัน + ตอบจุดสังเกตหน้าร้านให้ครบ 100%: ถ้าลูกค้าส่งหลายข้อความติดกันก่อนเพจตอบ (เช่น 'ร้านยุติดอะไรคะอุดร' + 'เด่วไปที่ร้านค่ะ') ต้องตอบคำถามที่ยังไม่ได้ตอบให้ครบทุกข้อใน Enter 1 ห้ามข้ามเด็ดขาด! โดยเฉพาะถ้าถามว่า 'ร้านอยู่ติดอะไร / ตรงไหน / โซนไหน / ใกล้ร้านไหน' ต้องระบุจุดสังเกต+ชั้น+เบอร์ครบทันที: "
                "(ขอนแก่น = เซ็นทรัล 1 ชั้น G โซน Showcase ตรงข้ามร้านแว่นท็อปเจริญ โทร 082-927-1808 | "
                "โคราช = เซ็นทรัลโคราช ชั้น 1 โซน Showcase ติดบันไดเลื่อน ตรงข้ามร้านยืดเปล่า โทร 083-078-9329 | "
                "อุดร = เซ็นทรัลอุดร ชั้น 3 ตรงข้ามร้าน Moshi Moshi โทร 093-213-5716) ห้ามตอบสั้นแค่ชื่อห้างกับชั้นเฉยๆ เด็ดขาด!",
                "- กฎเหล็ก #9 โหมดนักปิดออเดอร์เดี่ยว (Solo Closer — ปิดจนได้ชื่อ-ที่อยู่-เบอร์โทรในคนเดียว ไม่ปล่อยหลุด!): "
                "(A) ถ้าลูกค้าพิมพ์ 'ปลายทาง / เก็บปลายทาง / COD' -> ห้ามถามซ้ำว่าโอนหรือปลายทาง! ให้ยืนยันปลายทางส่งฟรีแกะเช็กหน้าบ้านได้ + ล็อกไซส์/รุ่น + ขอ 'ชื่อ-ที่อยู่-เบอร์โทร' ปิดบิลทันทีในเทิร์นนั้น! "
                "(B) ถ้าลูกค้าพิมพ์ 'โอน / โอนค่ะ / ขอเลขบัญชี' -> ส่ง '📍ช่องทางการโอนเงิน 💙กรุงไทย 752-0-608832 ชื่อบัญชี สุพัตรา จันทร์ดัด ค่ะ' + ขอสลิปพร้อม 'ชื่อ-ที่อยู่-เบอร์โทร' ทันที! "
                "(C) ถ้าลูกค้าพิมพ์บอก 'เอว/สะโพก' (เช่น 'เอว 34', 'เอว 40') -> Enter 1 บอกไซส์เป๊ะทันที + Enter 2 ย้ำพร้อมส่งวันนี้/โปรคู่ + Enter 3 ปิดบิลทันที ('รับโอนหรือปลายทางดีคะ ส่งชื่อ-ที่อยู่-เบอร์โทรมาให้หนูเปิดบิลส่งรอบวันนี้ได้เลยค่า') ห้ามคุยอ้อมไปมา!",
            ]
            _asking_all_branches = bool(re.search(r"(มีกี่สาขา|สาขาไหนบ้าง|มีสาขาไหน|หน้าร้านอยู่ไหน|อยู่จังหวัดไหน|จังหวัดอะไร|กทม|กรุงเทพ|เชียงใหม่|ชลบุรี|ภูเก็ต|หาดใหญ่)", last_c_raw or ""))
            if _asking_all_branches or (intent == "ASK_BRANCH" and branch == "ONLINE"):
                no_repeat_rules.append(
                    "- ลูกค้าถามเรื่องสาขา/หน้าร้าน: ร้านเรามีทั้งหมด 3 สาขาเท่านั้นคือ "
                    "(1) เซ็นทรัลขอนแก่น ชั้น G (2) เซ็นทรัลโคราช ชั้น 1 โซน showcase (3) เซ็นทรัลอุดรธานี ชั้น 3 — "
                    "**ห้ามบอกเด็ดขาดว่ามีแค่สาขาเดียว!** ต้องแจ้งครบทั้ง 3 สาขา + บอกว่าสั่งออนไลน์ส่งฟรี EMS 1-2 วันถึง มีปลายทาง"
                )
            elif branch == "ONLINE" and intent != "ASK_BRANCH":
                no_repeat_rules.append("- แชทนี้อยู่ช่องทาง ONLINE: ห้ามเอ่ยถึงหน้าร้านหรือสาขาโคราช/ขอนแก่น/อุดรเด็ดขาด")
            elif branch == "KORAT":
                no_repeat_rules.append(
                    f"- แชทนี้อยู่สาขา KORAT ({BRANCH_MAP.get('KORAT', '')}): "
                    "หน้าสาขาโคราชมีโปร 1 แถม 1 ราคา 1,999 (ตกตัวละ 999฿) และ**ต้องย้ำให้ลูกค้าแคปภาพโปร หรือเอาคูปองไปแจ้งพนักงานหน้าร้านโคราชด้วยเสมอ** "
                    "(หากลูกค้าถามว่ามีกี่สาขา/สาขาไหนบ้าง ต้องตอบครบทั้ง 3 สาขา: ขอนแก่น โคราช อุดร ห้ามบอกว่ามีสาขาเดียว!)"
                )
            elif branch in ("KKC", "UDN"):
                no_repeat_rules.append(
                    f"- แชทนี้อยู่สาขา {branch} ({BRANCH_MAP.get(branch, '')}): ตอบให้ตรงบริบทล่าสุดของลูกค้า "
                    "(หากลูกค้าถามว่ามีกี่สาขา/สาขาไหนบ้าง ต้องตอบครบทั้ง 3 สาขา: เซ็นทรัลขอนแก่น ชั้น G, เซ็นทรัลโคราช ชั้น 1, เซ็นทรัลอุดรธานี ชั้น 3 ห้ามบอกว่ามีสาขาเดียวเด็ดขาด!)"
                )
            no_repeat_rules.append("- กฎเหล็ก #9 ห้ามพิมพ์แท็กภาษาอังกฤษในวงเล็บเหลี่ยมเด็ดขาด (เช่น ห้ามพิมพ์ [ADMIN_SENT_IMAGE...] / [IMAGE] / [PHOTO]!) ถ้าลูกค้าขอดูรูปสี/รูปจริง ให้ตอบสั้นๆ ว่า 'เดี๋ยวหนูส่งรูปให้ดูนะคะ' หรือเลือก HANDOFF_ADMIN ทันที!")
            if already_covered.get("sent_price"):
                no_repeat_rules.append("- ห้ามบอกราคาซ้ำแบบเดิม ให้เสริมความคุ้มค่าแทน")
            if already_covered.get("sent_branch_kkc") or already_covered.get("sent_branch_korat") or already_covered.get("sent_branch_udn"):
                no_repeat_rules.append("- ห้ามส่งพิกัดสาขาซ้ำยืดยาว (ส่งไปแล้ว)")
            if already_covered.get("asked_address"):
                no_repeat_rules.append("- ห้ามทวงชื่อ-ที่อยู่-เบอร์โทร หรือเร่งให้สั่งเด็ดขาด!")
            no_repeat_rules.append(
                "- กฎเหล็ก #8 เรื่องสีและจำนวน Enter (ห้ามมั่วว่ามีสีเดียวเด็ดขาด!): อ่านสีจากโพส/แอด/ข้อความแอดมินเป็นหลัก "
                "(เช่น รุ่นยีนส์สี่ส่วน ยาว 26 นิ้ว 1,090 มี 2 สีคือ ฟ้า 🩵 / ดำ 🖤) ถ้าโพสไม่ได้เขียนว่า 'มีสีเดียว' ห้ามเดาว่ามีสีเดียวเด็ดขาด "
                "ถ้าไม่ชัวร์จำนวนสีให้บอกว่า 'เดี๋ยวหนูส่งรูปสีที่มีให้พี่เลือกดูนะคะ' และต้องตอบครบ 3 Enter เร่งปิดการขายเสมอ (1.ตอบตรงคำถาม 2.เสริมจุดเด่น/โปรพร้อมส่งวันนี้ 3.ถามปิดเอว/ไซส์)"
            )
            if already_covered.get("asked_size"):
                no_repeat_rules.append("- ถามไซส์/เอวไปแล้ว ห้ามถามเอวซ้ำ และห้ามถามคำถามจุกจิกที่ไม่จำเป็น ให้ช่วยเช็กสต็อก/สรุปปิดการขาย หรือนัดวันเข้าสาขาแทน")
            recent_sent = already_covered.get("recent_bot_texts") or []
            if recent_sent:
                no_repeat_rules.append("- ห้ามใช้ประโยคซ้ำกับที่เพิ่งส่งไป: " + " | ".join(t[:60] for t in recent_sent[-3:]))

            mode_desc = (
                f"FOLLOW-UP (ลูกค้าตอบช้า รอบที่ {followup_stage + 1}): ทวนบริบทเดิมอย่างสุภาพ + เพิ่มข้อมูลใหม่ที่มีประโยชน์ + ไม่กดดัน"
                if is_followup
                else f"INSTANT REPLY (ตอบทันที): ตอบตรงคำถามล่าสุดของลูกค้า (Intent: {intent})"
            )
            branch_already_sent = (
                already_covered.get("sent_branch_kkc")
                or already_covered.get("sent_branch_korat")
                or already_covered.get("sent_branch_udn")
                or any(
                    any(k in (m.get("text") or "").lower() for k in ("showcase", "พิกัดร้าน", "ติดบันไดเลื่อน", "ลด 10", "โซนโชว์เคส"))
                    for m in (messages or [])[-12:]
                    if m.get("sender_role") in ("bot", "admin")
                )
            )
            skip_4enter = any(
                k in last_c_raw
                for k in (
                    "ยังไม่ได้ไป", "ยังไม่สะดวก", "วันหลัง", "โอกาสหน้า", "ขอบคุณ",
                    "ซื้อมาแล้ว", "ซื้อแล้ว", "ซักได้", "สีตก", "ตัดขา", "เปลี่ยนไซส์",
                    "อุบล", "กทม", "กรุงเทพ", "เชียงใหม่", "ภูเก็ต", "ชลบุรี", "พัทยา", "หาดใหญ่",
                )
            )
            is_branch_4enter = (
                branch in ("KORAT", "KKC", "UDN")
                and (not is_followup)
                and (not branch_already_sent)
                and (not skip_4enter)
                and intent in ("GREETING_INTEREST", "ASK_BRANCH")
            )
            enter_spec = (
                "4 ข้อความสั้นๆ (4 Enter): enter1 พิกัด+เบอร์สาขานี้, enter2 ห้องลอง+โปรหน้าร้าน 10%-20%, enter3 ผ้า+ไซส์ M-4XL+ราคา, enter4 คำถามเปิด 1 ข้อ"
                if is_branch_4enter
                else "1-3 ข้อความสั้นๆ (Enter ละ 1 ประโยคสั้นๆ) **ตอบตามบริบทจริงล่าสุดของลูกค้าเป็นหลัก**: ถ้าลูกค้าเล่าว่าซื้อแล้ว/ชม/ขอบคุณ ให้ขอบคุณอย่างจริงใจและแนะนำถนอมผ้าสั้นๆ ห้ามขายซ้ำหรือส่งพิกัดซ้ำ; ถ้าลูกค้าถามเฉพาะจุดให้ตอบตรงประเด็นนั้นอย่างเป็นธรรมชาติเหมือนแอดมินคนจริงๆ"
            )
            json_fmt = '{"action": "SEND|SKIP_CLOSED|HANDOFF_ADMIN", "reason": "เหตุผลสั้นๆ", "enter1": "...", "enter2": "...", "enter3": "...", "enter4": "..."}' if is_branch_4enter else '{"action": "SEND|SKIP_CLOSED|HANDOFF_ADMIN", "reason": "เหตุผลสั้นๆ", "enter1": "...", "enter2": "...", "enter3": "..."}'

            fact_hints = []
            if facts_check.get("rec_size"):
                fact_hints.append(f"ไซส์ที่คำนวณได้แม่นยำ: {facts_check['rec_size']} (ยึดไซส์นี้เป๊ะ ห้ามเดาไซส์อื่นทับ!)")
            if facts_check.get("waist_too_big"):
                fact_hints.append(f"ลูกค้าเอว {facts_check.get('waist')} นิ้ว เกินไซส์ใหญ่สุดของร้าน (4XL เอว 38-42) ต้องแจ้งตรงๆ อย่างสุภาพว่าใหญ่สุดคือ 4XL")
            if facts_check.get("waist_too_small"):
                fact_hints.append(f"ลูกค้าเอว {facts_check.get('waist')} นิ้ว เล็กกว่าไซส์เล็กสุดของร้าน (M เอว 26-28) ต้องแจ้งตรงๆ อย่างสุภาพ")
            # Explicit HOT / WARM sales funnel stage signal so AI closes solo!
            if re.search(r"(ปลายทาง|cod|เก็บเงินปลายทาง)", latest_cust_line or "", re.I):
                fact_hints.append("🔥 HOT LEAD (เลือกเก็บปลายทางแล้ว) -> ยืนยันส่งฟรีไม่บวกเพิ่ม + ขอชื่อ-ที่อยู่-เบอร์โทรปิดบิลทันที!")
            elif re.search(r"(โอนค่ะ|โอนครับ|โอนเลย|ขอเลขบัญชี|เลขบัญชี|พร้อมโอน)", latest_cust_line or "", re.I):
                fact_hints.append("🔥 HOT LEAD (เลือกโอนแล้ว) -> ส่งบัญชี กรุงไทย 752-0-608832 สุพัตรา จันทร์ดัด + ขอสลิปพร้อมชื่อ-ที่อยู่-เบอร์โทรทันที!")
            elif facts_check.get("waist") or facts_check.get("size"):
                fact_hints.append("🔥 WARM-HOT LEAD (บอกเอว/ไซส์แล้ว) -> ล็อกไซส์เป๊ะ + อัพเซลคู่ 2 ตัว + ขอโอน/ปลายทางพร้อมชื่อ-ที่อยู่-เบอร์โทรปิดบิลทันที!")
            fact_hint_str = (" | ".join(fact_hints)) if fact_hints else "ยังไม่มีสัดส่วนชัดเจน (ถ้าลูกค้าถามไซส์ให้ถามเอว/สะโพก)"

            prompt = f"""คุณคือ "เซียนแอดมินปิดการขายคนจริง" ของร้าน Jeans Around พูดจาเป็นธรรมชาติเหมือนคนพิมพ์แชทจริงๆ (ห้ามใช้ภาษาหุ่นยนต์/ภาษาทางการแข็งๆ ห้ามขึ้นต้นซ้ำซากแบบเทมเพลต) ใช้แทนตัวว่า "หนู" หรือตอบกระชับเป็นกันเอง เรียกลูกค้าว่า "พี่{_clean_short_name(customer_name)}" (ไม่จำเป็นต้องเรียกชื่อทุกประโยค)
ภารกิจ: ตอบแชทลูกค้าเป็น {enter_spec}

ข้อมูลร้าน:
{BRAND_KNOWLEDGE}

สาขา/ช่องทางของแชทนี้: {branch} ({BRANCH_MAP.get(branch, '')})
บริบท Ad ที่ลูกค้าทักมา: {ad_context or 'ไม่ระบุ'}
{('รายละเอียด Ad: ' + matched_ad_kb.get('creative_summary', '')) if matched_ad_kb else ''}
ข้อมูลสัดส่วนที่คำนวณได้: {fact_hint_str}

ตัวอย่างคำตอบแอดมินเพจที่เรียนรู้มา:
{patterns_str or '(ใช้มาตรฐานร้าน)'}

โหมดการทำงาน: {mode_desc}

กฎเหล็กห้ามซ้ำ/ห้ามปนสาขา/ห้ามทำให้ลูกค้าด่า (Grill Guard):
- ตอบคำถามล่าสุดของลูกค้าก่อนเสมอใน enter1 แบบคนจริงคุยกัน (เช่น ถามซิปหน้าตอบเรื่องซิปหน้า ถามยืดไหมตอบเรื่องยืด ถามราคาตอบราคาตรง Ad) อย่าเพิ่งยิงขายยาวถ้ายังไม่ตอบคำถามเขา
- ห้ามอารัมภบทหรือเกริ่นยาวเด็ดขาด! แต่ละ enter ต้องสั้นมาก **ไม่เกิน 1 บรรทัด (ไม่เกิน 45 ตัวอักษร)** เหมือนแม่ค้าคนจริงพิมพ์แชทในมือถือแล้วซอย enter และถ้าลูกค้าจบประโยค/ตัดสินใจแล้ว (เช่น "เดี๋ยวแวะมาดูเอง", "สั่งแล้ว") ให้ตอบรับสั้นๆ 1 ประโยคพอ ห้ามชวนคุยขายซ้ำ!
- อ่านประวัติแชททั้งหมดและข้อความล่าสุดของลูกค้าให้เข้าใจบริบทก่อนตอบเสมอ ห้ามตอบหลุดบริบทหรือถามซ้ำสิ่งที่ลูกค้าพิมพ์บอกมาแล้ว
- ตอบราคา รุ่น รหัส ประเภทสินค้า (กางเกง/กระโปรง/ขาสั้น) และสาขาให้ตรงตามบริบท Ad/Post และข้อความลูกค้าเป๊ะ 100% ห้ามมั่วเด็ดขาด (ถ้า Ad/Post เขียน 990 ห้ามตอบ 1,290; ถ้า Ad/Post เป็นกระโปรง ห้ามถามเรื่องขากางเกง)
- ถ้าลูกค้าระบุไซส์ที่ต้องการแล้ว (เช่น "เอา 4 XL", "รับ 2XL") ให้ยืนยันไซส์นั้นทันที ห้ามแนะนำไซส์อื่นทับ และห้ามเดาสัดส่วนเอง
- ห้ามใช้เครื่องหมาย ** (markdown bold) ในข้อความเด็ดขาด
{chr(10).join(no_repeat_rules)}

ประวัติแชทล่าสุด (16 ข้อความ):
{chat_history_str}

>>> ข้อความล่าสุดที่ลูกค้าเพิ่งพิมพ์ (ต้องตอบให้ตรงบริบทข้อความนี้เป็นหลัก): "{latest_cust_line}"

สำคัญมาก — กฎวิจารณญาณ (AI Self-Gatekeeper) ก่อนตอบทุกครั้งให้เลือก action:
- เลือก "SKIP_CLOSED" (และปล่อย enter1-3 ว่าง) ทันที ถ้า: ลูกค้าจบบทสนทนาแล้ว / บอกจะโอนพรุ่งนี้-เดี๋ยวทักกลับ-ขอเดินช็อปปิ้งก่อน / นัดวันเวลาเรียบร้อยแล้ว / แอดมินตอบครบแล้ว / หรือถ้าส่งข้อความตอนนี้จะดูจี้ซ้ำน่ารำคาญ
- เลือก "HANDOFF_ADMIN" (และปล่อย enter1-3 ว่าง) ทันที ถ้า: ลูกค้าถามสเปกวัดจริงเฉพาะรุ่นที่ไม่มีข้อมูลแน่นอน / ถามว่า "มีกี่แบบ / มีแบบไหนบ้าง / ขอดูแบบ / ขอดูลาย" ที่ต้องให้แอดมินส่งรูปรุ่นจริงในสต็อก / ต่อราคาหรือเทียบราคา TikTok-Shopee / เทียบหลายรุ่น / เคสละเอียดอ่อนที่แอดมินคนจริงควรตอบเอง (ห้ามเดามั่ว!)
- เลือก "SEND" เฉพาะเมื่อมั่นใจ 100% ว่าตอบตรงบริบทจริง สั้นคมเหมือนคน และไม่ซ้ำซาก

ตอบกลับเป็น JSON เท่านั้น: {json_fmt}"""

            _m429 = globals().setdefault("_MODEL_429_UNTIL", {})
            now_ts = time.time()
            cand_models = [
                m for m in dict.fromkeys([
                    "gemini-3.5-flash",
                    "gemini-2.5-flash",
                    "gemini-flash-latest",
                    "gemini-3-flash-preview",
                    model_name,
                    "gemini-flash-lite-latest",
                ])
                if m and now_ts >= _m429.get(m, 0.0)
            ]
            for cand_model in cand_models:
                is_gemma = cand_model.startswith("gemma")
                use_smart_thinking = cand_model == "gemini-2.5-flash"
                try:
                    if is_gemma:
                        gen_cfg = types.GenerateContentConfig(temperature=0.35)
                    elif use_smart_thinking:
                        gen_cfg = types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.35,
                            thinking_config=types.ThinkingConfig(thinking_budget=256),
                        )
                    else:
                        gen_cfg = types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.35,
                        )
                except Exception:
                    gen_cfg = types.GenerateContentConfig(temperature=0.65)
                try:
                    resp = client.models.generate_content(
                        model=cand_model,
                        contents=prompt,
                        config=gen_cfg,
                    )
                    LAST_LLM_STATUS.update({"model": cand_model, "ok": True, "error": "", "at": time.strftime("%H:%M:%S")})
                    raw_out = (resp.text or "").strip()
                    if is_gemma and not raw_out.startswith("{"):
                        m_js = re.search(r"\{.*\}", raw_out, re.S)
                        if m_js:
                            raw_out = m_js.group(0)
                    data = json.loads(raw_out)
                    ai_action = str(data.get("action") or "SEND").strip().upper()
                    if ai_action in ("SKIP_CLOSED", "HANDOFF_ADMIN", "SKIP", "STOP"):
                        # NEVER stay silent on a fresh customer price/style/dot question!
                        if not is_followup and re.search(r"(ราคา|กี่บาท|เท่าไหร่|เท่าไร|มีแบบ|ขอดูแบบ|^\.+$)", latest_cust_line or ""):
                            print(f"[Brain3Enter] Overriding silent {ai_action} on active price/dot question -> fallback closer!")
                            break
                        print(f"[Brain3Enter] AI Self-Gatekeeper -> {ai_action}: {data.get('reason', '')}")
                        return []
                    keys = ("enter1", "enter2", "enter3", "enter4") if is_branch_4enter else ("enter1", "enter2", "enter3")
                    bubbles = [(data.get(k) or "").replace("**", "").strip() for k in keys if (data.get(k) or "").strip()]
                    joined_b = " ".join(bubbles)
                    asking_store = intent == "ASK_BRANCH" or any(k in latest_cust_line for k in ("หน้าร้าน", "สาขา", "อยู่ไหน", "จังหวัด", "where", "shop", "store", "branch", "location", "address", "mall"))
                    other_branches = () if (asking_store or _is_english_query(latest_cust_line)) else {
                        "KORAT": ("เซ็นทรัลขอนแก่น", "สาขาขอนแก่น", "เซ็นทรัลอุดร", "สาขาอุดร"),
                        "KKC": ("เซ็นทรัลโคราช", "สาขาโคราช", "เซ็นทรัลอุดร", "สาขาอุดร"),
                        "UDN": ("เซ็นทรัลโคราช", "สาขาโคราช", "เซ็นทรัลขอนแก่น", "สาขาขอนแก่น"),
                        "ONLINE": ("เซ็นทรัลโคราช", "สาขาโคราช", "เซ็นทรัลขอนแก่น", "สาขาขอนแก่น", "เซ็นทรัลอุดร", "สาขาอุดร"),
                    }.get(branch, ())
                    leaked_branch = any(ob in joined_b for ob in other_branches)
                    if bubbles and not leaked_branch and not (is_followup and _is_dup_bubble(bubbles[0], recent_sent)):
                        # Hard code guard: NEVER let AI invent/calculate ANY unauthorized price or discount (e.g. "1,806 บาท")!
                        _OFFICIAL_SHOP_PRICES = {
                            "990", "1090", "1100", "1140", "1190", "1200", "1250", "1290", "1390", "1590",
                            "1950", "1999", "2000", "2100", "2200", "2300", "2400", "2500", "2580", "3000",
                        }
                        admin_nums = set(
                            re.sub(r",", "", n)
                            for m in (messages or [])
                            if m.get("sender_role") == "admin"
                            for n in re.findall(r"\b\d{1,2},?\d{3}\b", m.get("text") or "")
                        )
                        post_nums = set(re.sub(r",", "", n) for n in re.findall(r"\b\d{1,2},?\d{3}\b", price_scan_blob or ""))
                        allowed_nums = admin_nums | post_nums | _OFFICIAL_SHOP_PRICES
                        safe_bubbles = []
                        for b_line in bubbles:
                            # Hard vague-price guard: NEVER tell a customer "พันกว่าบาท" / "หลักพัน"!
                            if re.search(r"(พันกว่า|หลักพัน|ประมาณพัน|ราวๆ\s*พัน|เกือบพัน)", b_line):
                                print(f"[Brain3Enter] BLOCKED vague price phrasing in '{b_line}' -> Silent HANDOFF_ADMIN!")
                                return []
                            # If AI invented ANY non-whitelisted 4-digit price (like 1,806) -> ABORT SILENTLY for human admin!
                            _line_prices = [re.sub(r",", "", n) for n in re.findall(r"\b[1-9],?\d{3}\b", b_line)]
                            _bad_prices = [p for p in _line_prices if p not in allowed_nums and not p.startswith("202")]
                            if _bad_prices:
                                print(f"[Brain3Enter] BLOCKED hallucinated price {_bad_prices} in '{b_line}' -> Silent HANDOFF_ADMIN!")
                                return []
                            if re.search(r"(ยอดโอน|ยอดรวม|ยอดทั้งหมด|รวมทั้งหมด|รวมเป็น|ยอดชำระ)", b_line):
                                quoted_nums = [re.sub(r",", "", n) for n in re.findall(r"\b\d{1,2},?\d{3}\b", b_line)]
                                if quoted_nums and not all(qn in admin_nums for qn in quoted_nums):
                                    b_line = "เดี๋ยวให้แอดมินสรุปยอดบิลที่ถูกต้องให้เลยนะคะ"
                            # Hard price-lock guard: NEVER allow wrong/yesterday promo prices to leak!
                            if chat_has_1999 and re.search(r"\b(?:2,?300|1,?950|2,?400|1,?590)\b", b_line):
                                b_line = "โปรไลฟ์สดวันนี้ 1 แถม 1 ราคา 1,999.- เท่านั้นค่ะพี่ แคปรูปส่งมาได้เลย"
                            elif chat_has_2300 and re.search(r"\b(?:1,?950|2,?400|1,?590)\b|1\s*แถม\s*1", b_line):
                                b_line = "โปรไลฟ์วันนี้ 2 ตัวแถมฟรีเสื้อ 1 ตัว รวม 3 ชิ้น 2,300 บาทค่ะพี่"
                            elif (chat_has_1950 or chat_has_1090 or chat_has_990 or chat_has_1100) and re.search(r"\b(?:1,?290|2,?400|1,?590)\b", b_line):
                                if chat_has_1950:
                                    b_line = "โปร 1 แถม 1 เหลือ 1,950 โอนส่งฟรี ปลายทาง 2,000 ค่ะพี่"
                                elif chat_has_1090:
                                    b_line = "รุ่นสี่ส่วนตัวละ 1,090 โปร 2 ตัว 2,100 คุ้มกว่าเยอะเลยค่ะพี่"
                                elif chat_has_1100:
                                    b_line = "รุ่นนี้โปร 2 ตัว 2,200 คุ้มกว่าส่งฟรี EMS ค่ะพี่"
                                else:
                                    b_line = "รุ่นโปร 990 ส่งฟรี EMS รับ 2 ตัวสลับใส่คุ้มกว่าค่ะพี่"
                            # Hard color-truth guard: NEVER hallucinate "มีสีเดียว" unless explicitly stated in post/chat!
                            if "มีสีเดียว" in b_line and "มีสีเดียว" not in (price_scan_blob or ""):
                                if chat_has_1090 or any(k in (price_scan_blob or "") for k in ("สี่ส่วน", "4ส่วน", "4 ส่วน", "ยาว26", "ยาว 26")):
                                    b_line = "รุ่นนี้มี 2 สี ฟ้า 🩵 / ดำ 🖤 ค่ะพี่"
                                else:
                                    b_line = "เดี๋ยวหนูส่งรูปสีที่มีให้พี่เลือกดูนะคะ"
                            safe_bubbles.append(b_line)
                        # Global anti-repeat guard: never repeat any bubble already sent by Page/Bot in last 8 messages!
                        recent_page_8 = [
                            (m.get("text") or "").strip()
                            for m in (messages or [])[-8:]
                            if m.get("sender_role") in ("bot", "admin") and (m.get("text") or "").strip()
                        ]
                        dedup_bubbles = [b_ln for b_ln in safe_bubbles if not _is_dup_bubble(b_ln, recent_page_8)]
                        if not dedup_bubbles:
                            return []
                        return _enforce_1line_human_bubbles(dedup_bubbles, max_len=68, max_bubbles=4 if is_branch_4enter else 3)
                except Exception as inner_e:
                    err_s = str(inner_e)
                    LAST_LLM_STATUS.update({"model": cand_model, "ok": False, "error": err_s[:180], "at": time.strftime("%H:%M:%S")})
                    print(f"[Brain3Enter] {cand_model} error: {inner_e}")
                    if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                        # Per-model cooldown (5m) so other Gemini models keep working seamlessly!
                        _m429[cand_model] = time.time() + 300
                        continue
                    continue
        except Exception as e:
            LAST_LLM_STATUS.update({"model": "init", "ok": False, "error": str(e)[:180], "at": time.strftime("%H:%M:%S")})
            print(f"[Brain3Enter] Gemini fallback due to error: {e}")

    # HARD KILL SWITCH: NEVER dump dumb fallback templates when GEMINI_API_KEY is missing or all Gemini models failed!
    # Only allow deterministic template for explicit safe cases (AFTER_SALES_THANKS / waist>=43 / waist<=24 / SHIPPING_TRACKING).
    if not use_deterministic_only:
        reason_tag = "MISSING_GEMINI_API_KEY" if not api_key else "ALL_GEMINI_MODELS_FAILED"
        LAST_LLM_STATUS.update({"model": "SILENT_GUARD", "ok": False, "error": reason_tag, "at": time.strftime("%H:%M:%S")})
        print(f"[Brain3Enter] HARD KILL SWITCH ({reason_tag}) -> Stay 100% silent instead of sending dumb fallback template!")
        return []

    res = _build_fallback_3enter(
        customer_name=customer_name,
        branch=branch,
        intent=intent,
        already_covered=already_covered,
        ad_context=ad_context,
        is_followup=is_followup,
        followup_stage=followup_stage,
        messages=messages,
    )
    # Hard single-line guard: NEVER send multi-line (\n) robotic walls of text! Split cleanly into <=3 short Enters.
    if res:
        flat_res = []
        for b_item in res:
            for part in str(b_item).splitlines():
                p = part.strip()
                if p:
                    flat_res.append(p)
        res = flat_res[:3]
    if not is_followup and intent not in ("AFTER_SALES_THANKS", "SHIPPING_TRACKING") and messages:
        last_c = next(((m.get("text") or "").lower() for m in reversed(messages) if m.get("sender_role") == "customer"), "")
        session_msgs = _recent_session_messages(messages, hours=18)
        has_prior = any(
            (m.get("sender_role") == "bot")
            or (
                m.get("sender_role") == "admin"
                and not is_auto_ad_greeting_text(
                    m.get("text") or "",
                    session_msgs[idx - 1].get("text") or "" if idx > 0 else "",
                )
            )
            for idx, m in enumerate(session_msgs[:-1])
        )
        if has_prior and not _is_english_query(last_c):
            short_name = _clean_short_name(customer_name)
            call_name = f"พี่{short_name}" if short_name else "พี่"
            cust_text = " ".join((m.get("text") or "") for m in session_msgs if m.get("sender_role") == "customer").lower()
            facts = _extract_body_facts(cust_text, last_cust_only=last_c, asked_waist=bool(already_covered.get("asked_size")))
            facts["_last_cust"] = last_c
            res = _polish_human_flow(res, call_name, branch, BRANCH_MAP.get(branch, BRANCH_MAP["ONLINE"]), already_covered, facts)
    return _enforce_1line_human_bubbles(res)


def _enforce_1line_human_bubbles(bubbles: List[str], max_len: int = 68, max_bubbles: int = 3) -> List[str]:
    """Keep each bubble to a crisp 1-line human-style chat message (max 3 short bubbles) without breaking mid-phrase."""
    cleaned = [(b or "").strip() for b in bubbles if (b or "").strip()]
    if not cleaned:
        return bubbles
    closing = cleaned[-1]
    body = cleaned[:-1]
    out: List[str] = []
    def _split_clean_1line(text: str, limit: int) -> List[str]:
        if len(text) <= limit or "http" in text or "ตาราง" in text or "\n" in text:
            return [text]
        # Protect parenthesized segments and Thai measurement pairs (e.g. "เอว 36", "สะโพก 42", "ไซส์ 3XL")
        tokens = re.findall(r"\([^)]*\)|(?:เอว|สะโพก|ไซส์|ราคา|ตัวละ)\s+\S+|\S+", text)
        if len(tokens) <= 1:
            return [text]
        chunks: List[str] = []
        cur = ""
        for tok in tokens:
            cand = f"{cur} {tok}".strip() if cur else tok
            if len(cand) <= limit or not cur:
                cur = cand
            else:
                chunks.append(cur)
                cur = tok
        if cur:
            chunks.append(cur)
        return chunks

    for s in body:
        if len(s) <= max_len or "http" in s or "ตาราง" in s or "\n" in s or s.startswith("📍"):
            out.append(s)
            continue
        parts = [p.strip() for p in re.sub(r"(นะคะ|นะครับ|เลยค่ะ|เลยน้า|ได้ค่ะ|ได้น้า|ค่ะ|คะ|ค่า)(?=\s|$)\s*", r"\1|||", s).split("|||") if p.strip()]
        # Merge short salutation like "พี่นุชคะ" with the actual answer so we NEVER drop the core answer!
        if len(parts) > 1 and len(parts[0]) < 18:
            parts = [f"{parts[0]} {parts[1]}".strip()] + parts[2:]
        if len(parts) > 1 and len(parts[0]) <= max_len + 16:
            out.append(parts[0])
        elif parts and len(parts[0]) <= max_len + 16:
            out.append(parts[0])
        else:
            out.extend(_split_clean_1line(parts[0] if parts else s, max_len + 10)[:2])
    # Keep at most (max_bubbles - 1) body bubbles + ALWAYS keep the closing question at the end
    out = out[: max(1, max_bubbles - 1)]
    clean_closing = re.sub(r"\?+", "", closing).strip() if ("http" not in closing and re.search(r"[ก-๙]", closing)) else closing
    if len(clean_closing) <= max_len + 8 or "http" in clean_closing or "ตาราง" in clean_closing or "\n" in clean_closing:
        out.append(clean_closing)
    else:
        c_parts = [p.strip() for p in re.sub(r"(ค่ะ|นะคะ|เลยน้า|ได้น้า|ค่า|คะ)(?=\s|$)\s*", r"\1|||", clean_closing).split("|||") if p.strip()]
        chosen = c_parts[-1] if (c_parts and len(c_parts[-1]) >= 12) else clean_closing
        out.extend(_split_clean_1line(chosen, max_len + 8)[:2])
    # Human-tone sanitizer + remove '?' from Thai messages + drop any standalone '?' or duplicate bubble
    _TONE_FIXES = (
        ("ลองสวม", "ลองใส่"),
        ("สวมเทียบ", "ลองเทียบ"),
        ("ได้สบายใจ", "ได้ค่ะ"),
        ("มีบริการเก็บเงินปลายทาง", "มีเก็บปลายทาง"),
        ("ทางร้าน", "ที่ร้าน"),
        ("ขอบพระคุณ", "ขอบคุณ"),
        ("สะดวกให้หนู", "ให้หนู"),
        ("พี่สะดวกโอน", "พี่รับโอน"),
        ("พี่สะดวกรับ", "พี่รับ"),
        ("สะดวกโอน", "รับโอน"),
        ("สะดวกรับ", "รับ"),
        ("สะดวกเป็น", "รับเป็น"),
        ("สะดวกแวะ", "แวะ"),
        ("สะดวกไป", "ไป"),
        ("สะดวกมา", "แวะมา"),
        ("สะดวกเข้ามา", "แวะเข้ามา"),
        ("สะดวกเข้า", "แวะเข้า"),
        ("สะดวกแจ้ง", "แจ้ง"),
        ("สะดวกช่วง", "ว่างช่วง"),
        ("สะดวกวันไหน", "ว่างวันไหน"),
        ("ถ้าไม่สะดวก", "ถ้าไม่ว่าง"),
        ("ยังไม่สะดวก", "ยังไม่ว่าง"),
        ("สะดวก", ""),
        ("รับที่อยู่จัดส่งทางไหนดีคะพี่", "ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า"),
        ("รับที่อยู่จัดส่งทางไหนดีคะ", "ส่งชื่อ-ที่อยู่-เบอร์โทรมาได้เลยค่า"),
        ("ได้เลยได้เลย", "ได้เลย"),
    )
    final_out: List[str] = []
    for item in out:
        # Hard-strip internal bracket placeholders like [ADMIN_SENT_IMAGE_BLACK_COLOR] so they NEVER leak to customers!
        if re.search(r"\[[A-Z0-9_]{4,}\]", item):
            item = re.sub(r"\[[A-Z0-9_]{4,}\]", "", item).strip()
        # Hard-block outdated in-store % discount hallucinations ("ลด 10%", "ลด 20%")
        if re.search(r"ลด\s*(?:10|15|20|30)\s*%", item):
            item = "หน้าสาขามีโปร 1 แถม 1 ราคา 1,999 บาท ตกตัวละ 999฿ ค่ะ" if any(k in item for k in ("หน้าร้าน", "สาขา")) else "รับ 2 ตัวมีโปรคุ้มกว่าส่งฟรี EMS ให้เลยค่ะ"
        # HARD BANK ACCOUNT GUARD: NEVER allow ANY hallucinated bank name or fake account number (e.g. 123-4-56789-0 / กสิกรไทย)!
        if re.search(r"(?:เลขบัญชี|ชื่อบัญชี|ธนาคารกสิกร|กสิกรไทย|ไทยพาณิชย์|ธนาคารกรุงเทพ|กรุงศรี|ออมสิน|123-?4-?56789|\b\d{3}-\d-\d{5}-\d\b)", item):
            if "752-0-608832" not in item and "7520608832" not in item:
                item = "📍ช่องทางการโอนเงิน 💙กรุงไทย 752-0-608832 ชื่อบัญชี สุพัตรา จันทร์ดัด โอนแล้วแจ้งสลิปได้เลยค่ะ"
        if not item:
            continue
        if "http" not in item:
            if not item.startswith("📍"):
                for _old, _new in _TONE_FIXES:
                    if _old in item:
                        item = item.replace(_old, _new)
            if re.search(r"[ก-๙]", item) or re.fullmatch(r"[\s?.,!]+", item):
                item = re.sub(r"\?+", "", item).strip()
        if item and item not in final_out:
            final_out.append(item)
    return final_out
