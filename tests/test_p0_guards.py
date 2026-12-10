"""Mandatory P0 Regression Guard Suite for Jeans Around AI Chatbot.
Run on BOTH Windows & MacBook before ANY git push:
    python tests/test_p0_guards.py
"""
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "chatbot_module"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from brain_3enter import (
    BRAND_KNOWLEDGE,
    TOP_SKU_VISUAL_CATALOG,
    _enforce_1line_human_bubbles,
    pick_images_for_reply,
)
from grill_engine import grill_conversation

# 1. Fake bank account hard-lock (MUST force KTB 752-0-608832 Suputra Jundad)
out1 = _enforce_1line_human_bubbles(["รับทราบค่ะพี่", "เลขบัญชี 123-4-56789-0 ธนาคารกสิกรไทย ชื่อบัญชี จีนส์ อะราวด์ ค่ะ"])
assert any("752-0-608832" in x and "สุพัตรา" in x for x in out1) and not any("123-4-56789" in x or "กสิกร" in x for x in out1), f"T1 FAIL: {out1}"

# 2. Outdated % promo + saduak + ? + bracket tag hard-strip
out2 = _enforce_1line_human_bubbles(["[ADMIN_SENT_IMAGE] หน้าร้านมีโปร 2 ตัวลด 20% นะคะ", "พี่สะดวกแวะมาวันไหนดีคะ?"])
assert all("ลด 20%" not in x and "สะดวก" not in x and "?" not in x and "[ADMIN_SENT" not in x for x in out2), f"T2 FAIL: {out2}"

# 3. Verified SIZE_CHART sent even immediately after [ADMIN_SENT_IMAGE]
assert pick_images_for_reply(
    [{"sender_role": "admin", "text": "[ADMIN_SENT_IMAGE]"}, {"sender_role": "customer", "text": "ขอดูตารางไซส์ด้วยค่ะ"}],
    intent="ASK_SIZE",
) == ["attachment_id:1857306062190394"], "T3 SIZE_CHART FAIL"

# 4. Verified curated photo catalog (skirt, flare, rhinestone, branch, general)
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูแบบกระโปรงหน่อยค่ะ"}], "ASK_STOCK_MODEL") == ["attachment_id:2526174217871126", "attachment_id:2134820130482245"]
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูขาม้าหน่อยค่ะ"}], "ASK_STOCK_MODEL") == ["attachment_id:29138109175828179"]
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูลายเพชรค่ะ"}], "ASK_STOCK_MODEL") == ["attachment_id:1014104184291093"]
assert pick_images_for_reply([{"sender_role": "customer", "text": "หน้าร้านอยู่ตรงไหนคะ"}], "ASK_BRANCH", branch="UDN") == ["attachment_id:1438370284538274"]
assert pick_images_for_reply([{"sender_role": "customer", "text": "เอว 34 ค่ะ"}], "ASK_SIZE") == []

# 5. "." dot interest ping on active Ad chat MUST NOT be blocked
now_iso = datetime.now(timezone.utc).isoformat()
g5 = grill_conversation(
    psid="test_dot",
    customer_name="ลูกค้าทดสอบ",
    messages=[{"sender_role": "admin", "text": "เอวเท่าไรคะพี่", "created_at": now_iso}, {"sender_role": "customer", "text": ".", "created_at": now_iso}],
    conv_meta={"status": "OPEN", "branch": "ONLINE"},
    is_followup=False,
)
assert g5["decision"] == "SEND", f"T5 DOT FAIL: {g5}"

# 6. Official bank account, 3 landmarks, 1-get-1 1999, and 13-SKU catalog present
for kw in ("752-0-608832", "สุพัตรา จันทร์ดัด", "แว่นท็อปเจริญ", "ร้านยืดเปล่า", "moshi moshi", "1 แถม 1 ราคา 1,999"):
    assert kw.lower() in BRAND_KNOWLEDGE.lower(), f"T6 BRAND MISSING: {kw}"
for sku in ("XRP01", "XRP70", "XRP71", "XRP53", "AR44", "XRP62", "AR189"):
    assert sku in TOP_SKU_VISUAL_CATALOG, f"T6 SKU MISSING: {sku}"

print("ALL 12/12 P0 GUARDS & AI_SOLO CATALOG TESTS PASSED 100%!")
