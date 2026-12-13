import re
import unicodedata
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional

def extract_business_date(dt_th: datetime, text: str, msg_id: Any = None) -> str:
    """
    Handle:
    1. Explicit date written in text (e.g. '23/10', 'วันที่ 23/10/69', '23-10')
       used when admins post late orders from the previous day.
    2. Late-night orders posted past midnight (00:00 - 05:59)
       that belong to yesterday's batch (e.g. sequence number > 10 like order #39 continuing #38).
    3. Known late-post sequential anomalies (e.g. order #12 posted morning of next day).
    """
    lines = [l.strip() for l in (text or "").strip().split('\n') if l.strip()]
    first_line = lines[0] if lines else ""
    
    # Check explicit date with prefix in first 3 lines
    for line in lines[:3]:
        m_exp = re.search(r'(?:วันที่|date)\s*[:=]?\s*(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?', line, re.IGNORECASE)
        if m_exp:
            d, m = int(m_exp.group(1)), int(m_exp.group(2))
            if 1 <= d <= 31 and 1 <= m <= 12:
                y = int(m_exp.group(3)) if m_exp.group(3) else dt_th.year
                if y == 69:
                    y = 2026
                elif y < 100:
                    y = 2000 + y
                return f"{y:04d}-{m:02d}-{d:02d}"

    # Check explicit date in first line (e.g. '1 ลูกค้าเก่า** 23/10')
    m_date = re.search(r'(\d{1,2})[/-](\d{1,2})', first_line)
    if m_date:
        d, m = int(m_date.group(1)), int(m_date.group(2))
        if m in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] and 1 <= d <= 31:
            return f"{dt_th.year:04d}-{m:02d}-{d:02d}"

    # Late-night orders (00:00 - 05:59) with high sequence number continuing yesterday
    m_seq = re.match(r'^(\d+)', first_line)
    if dt_th.hour < 6 and m_seq and int(m_seq.group(1)) > 10:
        return (dt_th - timedelta(days=1)).strftime("%Y-%m-%d")
        
    return dt_th.strftime("%Y-%m-%d")

def normalize_sku(raw_sku: str) -> str:
    """Normalize SKU string, e.g. 'xrp 67' -> 'XRP67', 'ar-01' -> 'AR01', 'AR23 ขาว' -> 'AR23ขาว'"""
    if not raw_sku:
        return ""
    clean = re.sub(r"[\s\-_]+", "", raw_sku).upper()
    if clean.startswith("XP") and not clean.startswith("XRP"):
        clean = "XRP" + clean[2:]
    elif clean.startswith("XR") and not clean.startswith("XRP"):
        clean = "XRP" + clean[2:]
    elif clean.startswith("JR"):
        clean = "JA" + clean[2:]
    # Handle Thai suffix like ขาว
    if "ขาว" in raw_sku:
        clean = clean.replace("ขาว", "") + "ขาว"
    return clean


def extract_admin_name(text: str, default_sender: str = "") -> str:
    """Extract admin name from text or fallback to telegram sender name"""
    patterns = [
        r"(?:แอดมิน|admin|Admin|ผู้ขาย|พนักงาน|น้อง)\s*[:=]?\s*([ก-๙a-zA-Z0-9]+)",
        r"#([ก-๙a-zA-Z0-9]+)",
        r"\[([ก-๙a-zA-Z0-9]+)\]",
        r"\(([ก-๙a-zA-Z0-9]+)\)$",
        r"แอดมิน([ก-๙a-zA-Z0-9]+)"
    ]
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            name = m.group(1).strip()
            if name.lower() not in ["jeans", "around", "group", "bot"]:
                return name
    if default_sender and default_sender.strip():
        return default_sender.strip()
    return "แอดมินทั่วไป"


def extract_payment_and_amount(text: str) -> Dict[str, Any]:
    """Determine payment method and total amount paid/cod accurately"""
    text = (text or "").replace("‚", ",").replace("，", ",").replace("、", ",")
    cod_amount = 0.0
    transfer_amount = 0.0
    cash_amount = 0.0

    # 1. Check COD explicitly: 'ปลายทาง : 1290', 'ปลายทาง 1290', 'ปลายทาง :  1290'
    m_cod = re.search(r'(?:ปลายทาง|เก็บปลายทาง|cod|เก็บเงินปลายทาง)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', text, re.IGNORECASE)
    if m_cod:
        try:
            val = float(m_cod.group(1).replace(",", ""))
            if 50 <= val <= 100000:
                cod_amount = val
        except ValueError:
            pass

    # 2. Check Transfer explicitly: 'โอน : 1290', 'โอน 1290'
    m_tr = re.search(r'(?:โอน|ยอดโอน)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', text, re.IGNORECASE)
    if m_tr:
        try:
            val = float(m_tr.group(1).replace(",", ""))
            if 50 <= val <= 100000:
                transfer_amount = val
        except ValueError:
            pass

    # 3. Check Cash explicitly: 'เงินสด : 1200', 'สด 1200'
    m_cash = re.search(r'(?:เงินสด|สด|cash)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', text, re.IGNORECASE)
    if m_cash:
        try:
            val = float(m_cash.group(1).replace(",", ""))
            if 50 <= val <= 100000:
                cash_amount = val
        except ValueError:
            pass

    if cod_amount > 0:
        return {
            "payment_method": "ปลายทาง",
            "total_sales": cod_amount,
            "cod_amount": cod_amount,
            "transfer_amount": 0.0
        }
    elif transfer_amount > 0:
        return {
            "payment_method": "โอน",
            "total_sales": transfer_amount,
            "cod_amount": 0.0,
            "transfer_amount": transfer_amount
        }
    elif cash_amount > 0:
        return {
            "payment_method": "เงินสด",
            "total_sales": cash_amount,
            "cod_amount": 0.0,
            "transfer_amount": 0.0
        }

    # Fallback to general price
    p_gen = re.findall(r"\b([1-9]\d{2,4})\b", text)
    amount = 0.0
    for p in reversed(p_gen):
        try:
            val = float(p)
            if 190 <= val <= 20000 and val not in [2024, 2025, 2026]:
                amount = val
                break
        except ValueError:
            pass

    is_cod = bool(re.search(r"(ปลายทาง|เก็บปลายทาง|cod)", text, re.IGNORECASE))
    method = "ปลายทาง" if is_cod else "โอน"
    return {
        "payment_method": method,
        "total_sales": amount,
        "cod_amount": amount if method == "ปลายทาง" else 0.0,
        "transfer_amount": amount if method != "ปลายทาง" else 0.0
    }




def parse_order_items(text: str, sku_cost_map: Dict[str, float]) -> List[Dict[str, Any]]:
    """Extract individual items (SKU, Size, Color, Qty) from message text"""
    items = []

    # Regular expression for matching SKU like AR01, XRP67, JA001, AR-189, XRP 55, AR23ขาว, XP70, XR67, JR001
    sku_pattern = re.compile(r"(?:^|[^a-zA-Z0-9])(AR|XRP|XP|XR|JA|JR)[-_ ]?(\d+)([a-zA-Zก-๙]*)", re.IGNORECASE)
    size_pattern = re.compile(r"\b(2XL|3XL|4XL|XXL|XXXL|FS|FreeSize|ฟรีไซส์|[SMLX]{1,3}|2[4-9]|3[0-9]|4[0-4])\b", re.IGNORECASE)
    size_word_pattern = re.compile(r"(?:ไซส์|size|เอว)\s*[:=]?\s*([0-9a-zA-Z]+)", re.IGNORECASE)
    color_pattern = re.compile(r"(ยีนส์เข้ม|ยีนส์อ่อน|ยีนส์ฟอก|ยีนส์กลาง|ยีนส์ดำ|สีขาว|สียีนส์|สีดำ|ขาว|ดำ|สนิม|มิดไนท์|เข้ม|อ่อน|ฟอก|เทา)", re.IGNORECASE)

    # Find all SKU matches and their spans
    all_sku_matches = list(sku_pattern.finditer(text))
    if not all_sku_matches:
        # Check if known SKUs are in text
        for known_sku in sorted(sku_cost_map.keys(), key=len, reverse=True):
            if known_sku in text.upper():
                cost = sku_cost_map.get(known_sku, 0.0)
                items.append({
                    "sku": known_sku,
                    "size": "",
                    "color": "",
                    "quantity": 1,
                    "unit_cost": cost,
                    "total_cost": cost
                })
                break
        return items

    for i, sm in enumerate(all_sku_matches):
        prefix = sm.group(1).upper()
        if prefix == "JR":
            prefix = "JA"
        num = sm.group(2)
        suffix = sm.group(3) or ""
        raw_matched = f"{prefix}{num}{suffix}"
        sku = normalize_sku(raw_matched)

        # Segment of text belonging to this SKU: from this match start to next match start (or line break/end)
        start_idx = sm.start()
        end_idx = all_sku_matches[i + 1].start() if i + 1 < len(all_sku_matches) else len(text)
        segment = text[start_idx:end_idx]

        unit_cost = sku_cost_map.get(sku, 0.0)
        base_sku = f"{prefix}{num}"
        if unit_cost == 0.0 and base_sku in sku_cost_map:
            unit_cost = sku_cost_map[base_sku]
        embedded_qty = None
        if unit_cost == 0.0 and len(num) >= 3 and re.match(r"^(?:สี|ตัว|ชิ้น)", suffix):
            cand_sku = f"{prefix}{num[:-1]}"
            if cand_sku in sku_cost_map:
                sku = cand_sku
                unit_cost = sku_cost_map[cand_sku]
                if num[-1].isdigit() and int(num[-1]) >= 1:
                    embedded_qty = int(num[-1])

        # Quantity in this segment
        qty = embedded_qty if embedded_qty is not None else 1
        if "สองสี" in segment or "2สี" in segment or "2ตัว" in segment:
            qty = 2
        elif "สามสี" in segment or "3สี" in segment or "3ตัว" in segment:
            qty = 3
        elif "สี่สี" in segment or "4สี" in segment or "4ตัว" in segment:
            qty = 4
        else:
            qty_match = re.search(r"(\d+)\s*(?:ตัว|ชิ้น|ea|pcs|สี)", segment)
            if not qty_match:
                # Avoid matching delivery date like *30ก.ย or *2ต.ค
                qty_match = re.search(r"(?:=|\*|x)\s*(\d+)(?!\s*(?:[ก-๙]{1,3}\.|\d|/))", segment)
            if qty_match:
                try:
                    parsed_qty = int(qty_match.group(1))
                    if 1 <= parsed_qty <= 50:
                        qty = parsed_qty
                except ValueError:
                    pass

        # Size in this segment
        size = ""
        sz_w = size_word_pattern.search(segment)
        if sz_w:
            size = sz_w.group(1).upper()
        else:
            sz_m = size_pattern.search(segment)
            if sz_m:
                size = sz_m.group(1).upper()

        # Color in this segment
        color = ""
        col_m = color_pattern.search(segment)
        if col_m:
            color = col_m.group(1)

        items.append({
            "sku": sku,
            "size": size,
            "color": color,
            "quantity": qty,
            "unit_cost": unit_cost,
            "total_cost": unit_cost * qty
        })

    return items


def parse_storefront_closing_message(text: str, sku_cost_map: Dict[str, float], default_date: str = "") -> Optional[Dict[str, Any]]:
    """
    Check if message is a daily storefront summary report (e.g. from Central Khon Kaen group).
    e.g.:
    สรุปยอดขาย 12 ก.ย.
    เงินสด 2,350
    โอน 4,330
    รวม 6,690
    จำนวน 8 ตัว
    """
    t = text.strip()
    is_closing = bool(re.search(r'(สรุปยอด|ยอดขาย|ปิดยอด|รายงานยอด|ยอดประจำวัน|ยอดหน้าร้าน|ปิดกะ|ยอดกะ|สรุปกะ)', t, re.IGNORECASE))
    has_money = bool(re.search(r'(สด|เงินสด|โอน|รวม|ยอด)', t) and re.search(r'\d+', t))
    if not (is_closing or (has_money and re.search(r'(ตัว|ชิ้น|คน|บิล|บาท)', t))):
        return None

    # Extract date if present in text
    date_val = None
    m_d = re.search(r'(\d{1,2})[\s\-_/]+([a-zA-Zก-๙]+)(?:[\s\-_/]+(\d{2,4}))?', t)
    if m_d:
        try:
            from backend.onedrive_engine import parse_date_str
            date_val = parse_date_str(m_d.group(0))
        except Exception:
            pass

    # Extract Cash
    cash = 0.0
    m_cash = re.search(r'(?:เงินสด|สด)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', t)
    if m_cash:
        try:
            cash = float(m_cash.group(1).replace(",", ""))
        except ValueError:
            pass

    # Extract Transfer
    transfer = 0.0
    m_tr = re.search(r'(?:โอน|ยอดโอน)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', t)
    if m_tr:
        try:
            transfer = float(m_tr.group(1).replace(",", ""))
        except ValueError:
            pass

    # Extract Total Sales
    total_sales = cash + transfer
    if total_sales == 0.0:
        m_tot = re.search(r'(?:รวม|ยอดรวม|ยอดขายรวม|ยอด)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', t)
        if m_tot:
            try:
                total_sales = float(m_tot.group(1).replace(",", ""))
            except ValueError:
                pass

    if total_sales == 0.0:
        return None

    # Extract pieces
    pieces = 1
    m_pcs = re.search(r'(\d+)\s*(?:ตัว|ชิ้น)', t)
    if m_pcs:
        try:
            pieces = int(m_pcs.group(1))
        except ValueError:
            pass

    # Average cost
    avg_cost = sum(sku_cost_map.values()) / max(len(sku_cost_map), 1) if sku_cost_map else 456.83
    cogs_total = round(pieces * avg_cost, 2)

    return {
        "date": date_val or default_date,
        "total_sales": total_sales,
        "transfer_amount": transfer if transfer > 0 else total_sales,
        "cod_amount": cash,
        "payment_method": "เงินสด" if cash > 0 and transfer == 0 else "โอน",
        "total_pieces": pieces,
        "cogs_total": cogs_total,
        "items": [{
            "sku": "KKC_STORE",
            "size": "ALL",
            "color": "",
            "quantity": pieces,
            "unit_cost": avg_cost,
            "total_cost": cogs_total
        }]
    }


def parse_structured_storefront_order(text: str, sku_cost_map: Dict[str, float], default_date: str = "") -> Optional[Dict[str, Any]]:
    """
    Parse staff Telegram order format:
    ลูกค้า : เดินเข้าหน้าร้าน / เพจ FB
    วันที่ : 12/9/69
    รหัสสินค้า : AR37 (or AR18/ XRP67,ฟ้า)
    ไซส์ : XL (or 2XL/ XL)
    โอน : 0
    เงินสด : 1100
    """
    t = text.strip().replace("‚", ",").replace("，", ",").replace("、", ",")
    # Reject if it looks like an online order
    if any(k in t for k in ["สรุปออเดอร์", "ปลายทาง", "facebook", "admin :", "เพจ :", "ที่อยู่ :", "รหัส :1", "รหัส :2", "รหัส :3", "รหัส :4", "รหัส :5", "รหัส :6", "รหัส :7", "รหัส :8", "รหัส :9"]):
        return None

    # Must contain storefront indicators
    is_storefront = ("รหัสสินค้า" in t) or ("ไซส์" in t and ("ลูกค้า" in t or "หน้าร้าน" in t))
    if not is_storefront or not ("โอน" in t or "เงินสด" in t):
        return None


    # Date extraction (e.g. 12/9/69 -> 2026-09-12)
    m_d = re.search(r'วันที่\s*[:=]?\s*(\d{1,2})[\s\-_/]+(\d{1,2})[\s\-_/]+(\d{2,4})', t)
    date_str = ""
    if m_d:
        d, m, y = int(m_d.group(1)), int(m_d.group(2)), int(m_d.group(3))
        if y < 100:
            y = 2000 + (y - 43) if y >= 50 else 2000 + y
        parsed_dt = f"{y:04d}-{m:02d}-{d:02d}"
        if default_date:
            try:
                dt_parsed = datetime.strptime(parsed_dt, "%Y-%m-%d")
                dt_default = datetime.strptime(default_date, "%Y-%m-%d")
                if dt_parsed != dt_default:
                    # Staff frequently copy-paste previous day's template (e.g. 22/9/69 on 23/9/69)
                    parsed_dt = default_date
            except Exception:
                parsed_dt = default_date
        date_str = parsed_dt
    elif default_date:
        date_str = default_date


    # Transfer amount
    m_tr = re.search(r'โอน\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', t)
    transfer = float(m_tr.group(1).replace(",", "")) if m_tr else 0.0

    # Cash amount
    m_cash = re.search(r'(?:เงินสด|สด)\s*[:=]?\s*([0-9,]+(?:\.\d{1,2})?)', t)
    cash = float(m_cash.group(1).replace(",", "")) if m_cash else 0.0

    total_sales = transfer + cash

    # Customer
    m_cust = re.search(r'ลูกค้า\s*[:=]?\s*(.+)', t)
    cust = m_cust.group(1).strip() if m_cust else "ลูกค้าหน้าร้าน"

    # SKU & Size lines
    m_sku = re.search(r'รหัส(?:สินค้า)?\s*[:=]?\s*(.+)', t)
    sku_line = m_sku.group(1).strip() if m_sku else ""

    m_sz = re.search(r'ไซส์\s*[:=]?\s*(.+)', t)
    sz_line = m_sz.group(1).strip() if m_sz else ""

    if not sku_line:
        return None

    # Robust SKU extraction: if multiple known SKU codes appear in sku_line (even space-separated or inside freebie notes),
    # extract every SKU code cleanly (skip for exchanges like "XRP12 เป็น XRP01").
    _explicit_skus = re.findall(r'(?:XRP|AR|JA|XP|XR)\s*\d+', sku_line, flags=re.IGNORECASE) if "เป็น" not in sku_line else []
    if len(_explicit_skus) >= 2:
        raw_skus = [re.sub(r'\s+', '', code).upper() for code in _explicit_skus]
    else:
        raw_skus = [s.strip() for s in re.split(r'[/+]\s*|-(?=(?:AR|XRP|JA|[A-Za-z]{2,})\d+)|,\s*(?=(?:AR|XRP|[A-Za-z]{2,})\d+)|(?<=\))(?=(?:AR|XRP|JA|[A-Za-z]{2,})\d+)', sku_line, flags=re.IGNORECASE) if s.strip()]
    raw_sizes = [s.strip() for s in re.split(r'[/,]\s*', sz_line) if s.strip()]
    if len(raw_skus) == 1 and len(raw_sizes) > 1:
        raw_skus = raw_skus * len(raw_sizes)

    # Also capture freebie SKUs written on a separate line (e.g. "(**แถมเสื้อJA001 M 1 ตัว)")
    for extra_line in t.splitlines():
        if "แถม" in extra_line and extra_line.strip() not in sku_line:
            freebie_skus = re.findall(r'(?:XRP|AR|JA|XP|XR)\s*\d+', extra_line, flags=re.IGNORECASE)
            for fsku in freebie_skus:
                raw_skus.append(re.sub(r'\s+', '', fsku).upper())

    items = []
    for idx, s in enumerate(raw_skus):
        # Extract color if present
        color = ""
        sku_clean = s
        if "," in s:
            parts = s.split(",", 1)
            sku_clean = parts[0].strip()
            color = parts[1].strip()
        sku_norm = normalize_sku(sku_clean)
        sz = raw_sizes[idx] if idx < len(raw_sizes) else (raw_sizes[0] if raw_sizes else "Free")
        cost = sku_cost_map.get(sku_norm, 0.0)
        if cost == 0.0:
            m_base = re.search(r'(AR\d+|XRP\d+|JA\d+)', sku_norm)
            cost = sku_cost_map.get(m_base.group(1), 350.0) if m_base else 350.0
        items.append({
            "sku": sku_norm,
            "size": sz,
            "color": color,
            "quantity": 1,
            "unit_cost": cost,
            "total_cost": cost
        })

    if not items:
        return None

    total_pieces = len(items)
    cogs_total = sum(it["total_cost"] for it in items)

    # Determine payment method
    if cash > 0 and transfer == 0:
        pay_method = "เงินสด"
    elif transfer > 0 and cash == 0:
        pay_method = "โอน"
    else:
        pay_method = "โอน"

    return {
        "source_channel": "kkc",
        "sender_name": "หน้าร้านเซนทรัล KKC",
        "customer_name": cust,
        "order_date": date_str or datetime.now().strftime("%Y-%m-%d"),
        "order_time": f"{date_str or datetime.now().strftime('%Y-%m-%d')} 15:00:00",
        "raw_text": t,
        "total_pieces": total_pieces,
        "total_sales": total_sales,
        "payment_method": pay_method,
        "cod_amount": cash,
        "transfer_amount": transfer,
        "cogs_total": cogs_total,
        "commission_amount": 0.0,
        "items": items
    }


def parse_order_message(
    text: str,
    source_channel: str,
    sku_cost_map: Dict[str, float],
    sender_name: str = "",
    order_date: str = "",
    order_time: str = "",
    message_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Complete parser for an incoming Telegram order message or daily storefront summary.
    Returns structured Order dictionary or None if text is not an order.
    """
    if not text or not text.strip():
        return None

    text = text.replace("‚", ",").replace("，", ",").replace("、", ",")

    # Ignore operational notices like size exchanges, stock adjustments, or sample templates
    if any(k in text for k in ["ตัวอย่าง", "เปลี่ยนไซต์", "เปลี่ยนไซส์", "แก้สต๊อก", "แก้ไขในสต๊อก", "แก้ไขสต็อก", "แจ้งเปลี่ยน"]):
        return None

    # STRICT FILTER: Only parse orders from the official order formats!
    # 1. Storefront channels (KKC, Korat, UDN) MUST contain 'รหัสสินค้า'
    if source_channel in ["kkc", "korat", "udn"]:
        if "รหัสสินค้า" not in text:
            return None
        structured = parse_structured_storefront_order(text, sku_cost_map, order_date)
        if structured:
            structured["message_id"] = message_id
            if sender_name:
                structured["sender_name"] = sender_name
            if source_channel:
                structured["source_channel"] = source_channel
            if order_time:
                structured["order_time"] = order_time
            return structured
        return None

    # 2. Online channel MUST contain 'สรุปออเดอร์' or 'ปลายทาง'
    if source_channel == "online":
        if not any(k in text for k in ["สรุปออเดอร์", "ปลายทาง", "ยอดโอน", "เงินโอน"]):
            return None

    items = parse_order_items(text, sku_cost_map)
    if not items:
        # Check if it is a storefront daily closing summary message
        store_closing = parse_storefront_closing_message(text, sku_cost_map, order_date)
        if store_closing:
            items = store_closing["items"]
            admin_name = extract_admin_name(text, sender_name or "หน้าร้านเซนทรัล KKC")
            final_date = store_closing["date"] or order_date
            return {
                "source_channel": source_channel or "kkc",
                "message_id": message_id,
                "sender_name": admin_name,
                "order_date": final_date,
                "order_time": order_time or f"{final_date} 21:00:00",
                "raw_text": text.strip(),
                "total_pieces": store_closing["total_pieces"],
                "total_sales": store_closing["total_sales"],
                "payment_method": store_closing["payment_method"],
                "cod_amount": store_closing["cod_amount"],
                "transfer_amount": store_closing["transfer_amount"],
                "cogs_total": store_closing["cogs_total"],
                "commission_amount": 0.0,
                "items": items
            }

        # Fallback for online orders: if message has clear order markers, do not drop!
        is_online_order = any(k in text for k in ["สรุปออเดอร์", "ปลายทาง", "facebook", "เพจ :", "ที่อยู่", "admin :", "โอน :"])
        if is_online_order:
            pay_check = extract_payment_and_amount(text)
            if pay_check["total_sales"] > 0:
                sz_m = re.search(r'\b(2XL|3XL|4XL|XXL|XXXL|FS|[SMLX]{1,3}|2[4-9]|3[0-9]|4[0-4])\b', text, re.IGNORECASE)
                sz = sz_m.group(1).upper() if sz_m else "Free"
                qty = 2 if pay_check["total_sales"] >= 2000 else 1
                fallback_sku = "XRP70"
                cost = sku_cost_map.get(fallback_sku, 495.0)
                items = [{
                    "sku": fallback_sku,
                    "size": sz,
                    "color": "",
                    "quantity": qty,
                    "unit_cost": cost,
                    "total_cost": cost * qty
                }]

        if not items:
            return None

    admin_name = extract_admin_name(text, sender_name)
    payment_info = extract_payment_and_amount(text)

    total_pieces = sum(item["quantity"] for item in items)
    cogs_total = sum(item["total_cost"] for item in items)

    # Estimate sales if amount was 0 (e.g. retail price 590 per piece)
    sales = payment_info["total_sales"]
    if sales == 0.0:
        sales = total_pieces * 590.0
        if payment_info["payment_method"] == "ปลายทาง":
            payment_info["cod_amount"] = sales
        else:
            payment_info["transfer_amount"] = sales

    # Commission: 10 THB / piece for online admin
    commission = total_pieces * 10.0 if source_channel == "online" else 0.0

    # Check if text explicitly specifies a date (e.g. "1 ลูกค้าเก่า** 23/10" or "วันที่ 23/10/69")
    final_date = order_date
    m_exp_date = re.search(r'(?:วันที่\s*[:=]?\s*|\b)(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b', text[:100])
    if m_exp_date:
        d_val = int(m_exp_date.group(1))
        m_val = int(m_exp_date.group(2))
        y_val = int(m_exp_date.group(3)) if m_exp_date.group(3) else 2026
        if y_val == 69:
            y_val = 2026
        elif y_val < 100:
            y_val = 2000 + y_val
        if 1 <= d_val <= 31 and 1 <= m_val <= 12:
            cand_date = f"{y_val:04d}-{m_val:02d}-{d_val:02d}"
            try:
                dt_cand = datetime.strptime(cand_date, "%Y-%m-%d")
                dt_post = datetime.strptime(order_date, "%Y-%m-%d") if order_date else dt_cand
                if abs((dt_post - dt_cand).days) <= 7:
                    final_date = cand_date
            except Exception:
                pass

    cust_name = ""
    phone = ""
    m_name = re.search(r'(?:ชื่อ|ลูกค้า)\s*[:=]?\s*([^\n\r]+)', text)
    if m_name:
        cust_name = m_name.group(1).strip()
    m_phone = re.search(r'(?:เบอร์|โทร|tel|phone)\s*[:=]?\s*([0-9\s\-]+)', text, re.IGNORECASE)
    if m_phone:
        phone = re.sub(r'[\s\-]', '', m_phone.group(1))

    return {
        "source_channel": source_channel,
        "message_id": message_id,
        "sender_name": admin_name,
        "customer_name": cust_name,
        "phone": phone,
        "order_date": final_date,
        "order_time": order_time,
        "raw_text": text.strip(),
        "total_pieces": total_pieces,
        "total_sales": sales,
        "payment_method": payment_info["payment_method"],
        "cod_amount": payment_info["cod_amount"],
        "transfer_amount": payment_info["transfer_amount"],
        "cogs_total": cogs_total,
        "commission_amount": commission,
        "items": items
    }
