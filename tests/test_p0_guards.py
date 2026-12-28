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

# 3. Strict Branch-Only Photo Lock (boss order Dec 21): ZERO size-chart & ZERO product photos — ONLY branch storefront photos!
assert pick_images_for_reply(
    [{"sender_role": "admin", "text": "[ADMIN_SENT_IMAGE]"}, {"sender_role": "customer", "text": "ขอดูตารางไซส์ด้วยค่ะ"}],
    intent="ASK_SIZE",
) == [], "T3 ZERO_SIZE_CHART_PHOTO FAIL"

# 4. Photo policy: ZERO product SKU photos, ONLY verified branch storefront photos (KKC/KORAT/UDN)
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูแบบกระโปรงหน่อยค่ะ"}], "ASK_STOCK_MODEL") == []
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูขาม้าหน่อยค่ะ"}], "ASK_STOCK_MODEL") == []
assert pick_images_for_reply([{"sender_role": "customer", "text": "ขอดูลายเพชรค่ะ"}], "ASK_STOCK_MODEL") == []
assert pick_images_for_reply([{"sender_role": "customer", "text": "หน้าร้านอยู่ตรงไหนคะ"}], "ASK_BRANCH", branch="UDN") == ["attachment_id:1438370284538274"]
assert pick_images_for_reply([{"sender_role": "customer", "text": "หน้าร้านโคราชอยู่ตรงไหนคะ"}], "ASK_BRANCH", branch="KORAT") == ["attachment_id:2228176728130443"]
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

# 13. Daily 07:00 ads reset MUST stay wired into the scheduler loop (commit fb9667d once silently removed it)
_app_src = open(os.path.join(ROOT, "chatbot_module", "app.py"), encoding="utf-8").read()
assert "check_and_reset_spend_cap_0800" in _app_src and "await asyncio.to_thread(check_and_reset_spend_cap_0800)" in _app_src, "T13 RESET NOT SCHEDULED"
assert "guard_bubbles(" in _app_src and "seconds_since_human_admin(" in _app_src, "T13 REPLY GUARD NOT WIRED"

# 14. Reply guard: mixed basket (long+short leg) must NEVER get pair price 2,100/2,400; no AI disclosure; no phantom price
from reply_guard import guard_bubbles, seconds_since_human_admin
_ctx = [{"sender_role": "customer", "text": "ขอขายาวหนึ่งตัวขาสั้นหนึ่งตัว"}]
_o, _r = guard_bubbles(_ctx, ["โปรสี่ส่วน 2 ตัว 2,100 คุ้มมากค่ะ", "รับเป็นโอนหรือปลายทางดีคะ", "ขออภัยค่ะ AI ตอบ", "ราคา 1,777 บาทค่ะ", "ส่งรูปชุดสวยๆ ในแชทนี้ให้ชมเลยนะคะพี่", "สีดำ 2XL ของหมดเกลี้ยงเลยค่ะพี่", "โปรไลฟ์สดวันนี้ 1 แถม 1 ราคา 1,999.-"])
assert _o == ["รับเป็นโอนหรือปลายทางดีคะ"], f"T14 FAIL {_o}"
_o2, _ = guard_bubbles([{"sender_role": "customer", "text": "สนใจ"}], ["โปรสี่ส่วน 2 ตัว 2,100 คุ้มมากค่ะ"])
assert _o2 == ["โปรสี่ส่วน 2 ตัว 2,100 คุ้มมากค่ะ"], "T14 same-model pair price must stay"
_now = datetime.now(timezone.utc).isoformat()
assert seconds_since_human_admin([{"sender_role": "admin", "text": "ขอชื่อที่อยู่ค่ะ", "created_at": _now}]) < 5
assert seconds_since_human_admin([{"sender_role": "admin", "text": "คุณทำเครื่องหมายคำสั่งซื้อว่าจัดส่งแล้ว", "created_at": _now}]) is None
# 15. Zero-Hallucination SKU Lock: NEVER emit XRP/AR/JA/XP code unless customer/admin already wrote that exact code in chat
_o3, _r3 = guard_bubbles([{"sender_role": "customer", "text": "[IMAGE:https://example.com/jeans.jpg]"}], ["XRP47 สวยมากค่ะพี่ ผ้ายืดนิ่มใส่แล้วเพรียว"])
assert _o3 and "XRP47" not in _o3[0] and "รุ่นนี้" in _o3[0] and "fix:strip_hallucinated_sku" in _r3, f"T15 EMPTY-SKU FAIL: {_o3} {_r3}"
_o4, _r4 = guard_bubbles([{"sender_role": "customer", "text": "สนใจรุ่น XRP70 ค่ะ"}], ["รุ่น XRP47 สวยมากค่ะพี่", "รุ่น XRP70 พร้อมส่งค่ะพี่"])
assert _o4 == ["รุ่น XRP70 พร้อมส่งค่ะพี่"] and "drop:unseen_sku_hallucination" in _r4, f"T15 WRONG-SKU FAIL: {_o4} {_r4}"
assert "ตรงกับรหัสร้าน {vis_sku}" not in _app_src, "T15 VISION SKU INJECTION STILL PRESENT"
# 16. Admin OOS Hard-Lock: If human admin already told customer size/item is out of stock, NEVER promise stock/hold & NEVER auto-followup!
_oos_msgs = [
    {"sender_role": "customer", "text": "เอาไซส์ XL ค่ะ", "created_at": _now},
    {"sender_role": "admin", "text": "ไซส์ XL หมดแล้วค่ะพี่", "created_at": _now},
]
_o5, _r5 = guard_bubbles(_oos_msgs, ["ไซส์ XL พร้อมส่งค่ะ เดี๋ยวหนูกั๊กไว้ให้เลยนะคะ", "ให้หนูล็อกไซส์ไว้ให้เลยไหมคะ", "ถ้าสนใจดูรุ่นอื่นแจ้งได้นะคะพี่"])
assert _o5 == ["ถ้าสนใจดูรุ่นอื่นแจ้งได้นะคะพี่"] and "drop:admin_already_said_oos" in _r5, f"T16 ADMIN-OOS GUARD FAIL: {_o5} {_r5}"
_g16 = grill_conversation(
    psid="test_oos_fup",
    customer_name="ลูกค้าทดสอบ",
    messages=_oos_msgs,
    conv_meta={"status": "WAITING_REPLY", "branch": "ONLINE"},
    is_followup=True,
)
assert _g16["decision"] == "BLOCK", f"T16 ADMIN-OOS FOLLOWUP FAIL: {_g16}"
# 17. Daily 07:00 Ads Whitelist Lock: exact 11 owner-approved campaigns (9 old + 2 new 29-12-69) wired in ads_monitor.py
from ads_monitor import DAILY_0700_WHITELIST_IDS
assert len(DAILY_0700_WHITELIST_IDS) == 11 and len(set(DAILY_0700_WHITELIST_IDS)) == 11, f"T17 WHITELIST FAIL: {DAILY_0700_WHITELIST_IDS}"
# 18. Return-Customer Red Flag Alert wired into INSTANT_REPLY handler
assert "find_returned_customer_history" in _app_src and "RED FLAG ลูกค้าเคยตีกลับ" in _app_src, "T18 RETURN RED FLAG NOT WIRED"
# 19. Finance OS <-> MyOrder Auto-Brain Link + Gift Urgent Auto-Alert wired
_be_src = open(os.path.join(ROOT, "backend", "app.py"), encoding="utf-8").read()
_mw_src = open(os.path.join(ROOT, "chatbot_module", "movement_watch.py"), encoding="utf-8").read()
assert "_enrich_orders_with_myorder" in _be_src and "mo_summary" in _be_src, "T19 FINANCE-MYORDER LINK MISSING"
assert "_send_gift_and_office" in _mw_src and "พัสดุค้างสาขาปลายทาง" in _mw_src, "T19 GIFT AUTO-ALERT MISSING"
# 20. XHigh Audit Guards: no set_setting NameError in midnight upgrade, valid Meta effective_status filter, Online+Live in myorder_audit
_am_src = open(os.path.join(ROOT, "chatbot_module", "ads_monitor.py"), encoding="utf-8").read()
_ma_src = open(os.path.join(ROOT, "chatbot_module", "myorder_audit.py"), encoding="utf-8").read()
assert "set_setting(" not in _app_src, "T20 MIDNIGHT NAMEERROR BUG: set_setting() does not exist!"
assert "campaign.configured_status" not in _am_src and '"effective_status"' in _am_src, "T20 META FILTER 400 BUG!"
assert "source_channel IN ('online', 'live'" in _ma_src, "T20 MYORDER AUDIT MISSING LIVE CHANNEL!"
# 21. Omni-Fraud & Ops Red-Flag Brain: weird 1-5฿ COD/WB, branch filter, legit split exemption, double-ship, bad phone, off-book MO
import sqlite3 as _sq, tempfile as _tf
from omni_red_flag_brain import scan_omni_red_flags
with _tf.NamedTemporaryFile(suffix=".db", delete=False) as _dbf:
    _tmp_db = _dbf.name
try:
    _c = _sq.connect(_tmp_db)
    _c.executescript("""
        CREATE TABLE myorder_sync (order_no TEXT PRIMARY KEY, order_date TEXT, customer_name TEXT, phone TEXT, tracking_no TEXT, parcel_status TEXT, amount INTEGER, payment_method TEXT, payment_status TEXT);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, order_date TEXT, source_channel TEXT, customer_name TEXT, phone TEXT, payment_method TEXT, total_sales REAL, raw_text TEXT, sender_name TEXT, status TEXT DEFAULT 'active');
        INSERT INTO orders VALUES (1,'2026-12-26','online','โสภา','0878913956','ปลายทาง',1290,'ปลายทาง:1290 เบอร์:0878913956','miw','active');
        INSERT INTO orders VALUES (2,'2026-12-26','online','สุริยาพร','0877112199','ปลายทาง',1390,'ปลายทาง:1390 เบอร์:0877112199','miw','active');
        INSERT INTO orders VALUES (3,'2026-12-26','online','สุธาทิพย์','0960864075','ปลายทาง',999,'ปลายทาง:999 เบอร์:0960864075','som','active');
        INSERT INTO orders VALUES (4,'2026-11-10','online','ลูกค้าเก่าเปลี่ยนไซส์','0811112222','โอน',1090,'โอน:1090 เบอร์:0811112222','miw','active');
        INSERT INTO myorder_sync VALUES ('t1','2026-12-26','โสภา','0878913956','WA000000001TH','จ่ายเงิน COD',1,'ปลายทาง','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t2a','2026-12-26','สุริยาพร','0877112199','WA000000002TH','จ่ายเงิน COD',1090,'ปลายทาง','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t2b','2026-12-26','สุริยาพร','0877112199','WA000000003TH','จ่ายเงิน COD',300,'ปลายทาง','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t3a','2026-12-26','สุธาทิพย์','0960864075','WA000000004TH','พัสดุถึงสาขาปลายทาง',999,'ปลายทาง','รอชำระเงิน');
        INSERT INTO myorder_sync VALUES ('t3b','2026-12-26','สุธาทิพย์','0960864075','WA000000005TH','พัสดุถึงสาขาปลายทาง',999,'ปลายทาง','รอชำระเงิน');
        INSERT INTO myorder_sync VALUES ('t4','2026-12-26','ลูกค้าเก่าเปลี่ยนไซส์','0811112222','WB000000006TH','รับพัสดุ',1,'โอน','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t5','2026-12-26','แพนด้า','0932315716','WB000000007TH','รับพัสดุ',3,'โอน','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t6','2026-12-26','คนแปลกหน้า','0899998888','WB000000008TH','รับพัสดุ',1,'โอน','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t7','2026-12-26','คนแปลกหน้า2','0899997777','WB000000009TH','รับพัสดุ',5,'โอน','ชำระเงินแล้ว');
        INSERT INTO myorder_sync VALUES ('t8','2026-12-26','-','','WB000000010TH','รับพัสดุ',1390,'โอน','ชำระเงินแล้ว');
    """)
    _c.commit()
    _c.close()
    _or = scan_omni_red_flags(_tmp_db, "2026-12-01", "2026-12-31")
    _oc = _or["counts"]
    assert _oc["weird_cod_low"] == 1, f"T21 WEIRD COD FAIL (legit 1090+300 split must pass, 1฿ COD must catch!): {_or['buckets']['weird_cod_low']}"
    assert _oc["weird_wb_suspicious"] == 2, f"T21 WEIRD WB FAIL (branch 3฿ & prior-customer 1฿ must pass, unknown 1฿ & 5฿ must catch!): {_or['buckets']['weird_wb_suspicious']}"
    assert _oc["double_ship_same_day"] == 1 and _or["buckets"]["double_ship_same_day"][0]["both_shipped"] is True, f"T21 DOUBLE-SHIP FAIL: {_or['buckets']['double_ship_same_day']}"
    assert _oc["bad_phone_or_blank"] == 1 and _oc["offbook_myorder_no_tg"] == 1, f"T21 BAD-PH/OFFBOOK FAIL: {_oc}"
finally:
    try:
        os.unlink(_tmp_db)
    except Exception:
        pass
assert "scan_omni_red_flags" in _mw_src and "scan_omni_red_flags" in _be_src, "T21 OMNI BRAIN NOT WIRED IN WATCHDOG & BACKEND"
# 22. Autonomous 24/7 CFO & Audit Agent + Ext v2.8.0 V3 lock + DB-backed /api/myorder-command
from autonomous_cfo_agent import get_autonomous_status, build_cfo_audit_brief
_ast = get_autonomous_status()
assert _ast.get("ok") and _ast.get("agent_mode") == "AUTONOMOUS_24_7", f"T22 AUTONOMOUS STATUS FAIL: {_ast}"
_brief_txt = build_cfo_audit_brief("TestSlot", "2026-12-27")
assert "AUTONOMOUS CFO & AUDIT BRIEF" in _brief_txt and "Omni-Red-Flag Scoreboard" in _brief_txt, "T22 BRIEF FORMAT FAIL"
assert "check_and_run_autonomous_schedules" in _app_src and "myorder_pending_command" in _app_src, "T22 SCHEDULER/CMD HOOK MISSING"
_ext_bg = open(os.path.join(ROOT, "myorder_auto_audit_ext", "background.js"), encoding="utf-8").read()
_ext_mf = open(os.path.join(ROOT, "myorder_auto_audit_ext", "manifest.json"), encoding="utf-8").read()
assert "jeans-finance-os-v3.onrender.com" in _ext_bg and ('"3.0.' in _ext_mf or '"3.1.' in _ext_mf), "T22 EXT V3 URL LOCK FAIL"
# 23. Strict Owner-Only Privacy Lock (ZERO profit/sales/ads/3way/self-upgrade sent to Office Lopburi -5519732256!) + Thailand Post Cloud Tracker
_cfo_src = open(os.path.join(ROOT, "chatbot_module", "autonomous_cfo_agent.py"), encoding="utf-8").read()
_s3_src = open(os.path.join(ROOT, "chatbot_module", "stock_3way_audit.py"), encoding="utf-8").read()
# CFO Brief function MUST NEVER mention Office Lopburi; Office Ops card at 09:30/16:30 MUST NEVER mention profit/P&L/sales!
_cfo_brief_part = _cfo_src.split("def check_and_run_autonomous_schedules")[0]
assert "5519732256" not in _cfo_brief_part and "OFFICE_LOPBURI" not in _cfo_brief_part, "T23 CFO PROFIT PRIVACY BREACH!"
assert "5519732256" not in _am_src and "OFFICE_LOPBURI" not in _am_src, "T23 ADS SPEND PRIVACY BREACH!"
assert "5519732256" not in _s3_src and "OFFICE_LOPBURI" not in _s3_src, "T23 STOCK 3WAY PRIVACY BREACH!"
from thaipost_cloud_tracker import map_thaipost_status
assert map_thaipost_status("501", "นำจ่ายสำเร็จ") == "รับพัสดุ"
assert map_thaipost_status("401", "นำจ่ายไม่สำเร็จ") == "นำจ่ายไม่สำเร็จ"
assert map_thaipost_status("203", "ส่งคืนผู้ฝาก") == "พัสดุตีกลับ"
assert map_thaipost_status("206", "ถึงที่ทำการไปรษณีย์") == "พัสดุถึงสาขาปลายทาง"
# 24. AI Solo-Closer Speed & Zero-Contradiction Guard: no dead 404 Gemini models, no stale shirt/10%-20%/50B prompts, COD-Fallback Rescue & Auto-Tracking wired
_b3_src = open(os.path.join(ROOT, "chatbot_module", "brain_3enter.py"), encoding="utf-8").read()
assert 'model_order = [\n                "gemini-2.5-flash",' in _b3_src, "T24 PRIMARY MODEL MUST BE gemini-2.5-flash!"
for _dead_m in ("gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash"):
    assert _dead_m not in _b3_src and _dead_m not in _app_src, f"T24 DEAD 404 GEMINI MODEL STILL PRESENT: {_dead_m}"
assert "gemini-3.8-flash" not in _app_src, "T24 DEAD 404 GEMINI MODEL IN APP.PY!"
for _stale_p in ("โปรหน้าร้าน 10%-20%", "เซตเสื้อ 1,590", "แถมฟรีเสื้อ 1 ตัว", "คิดค่าบริการ 50 บาท"):
    assert _stale_p not in _b3_src, f"T24 STALE CONTRADICTORY PROMPT STILL PRESENT: {_stale_p}"
assert "Transfer-First Varied Follow-up" in _b3_src and "ห้ามชวนเปลี่ยนเป็นเก็บปลายทาง (COD) เด็ดขาด" in _b3_src, "T24 TRANSFER-FIRST FOLLOWUP MISSING"
assert "COD-Fallback Rescue" not in _b3_src, "T24 OLD COD-FALLBACK MUST BE REMOVED"
assert "find_latest_parcel_for_customer" in _app_src and "find_latest_parcel_for_customer" in _ma_src, "T24 AUTO-TRACKING ASSIST MISSING"
# 25. Group 2 Next-Day Duplicate (+1..3d) + 09:30/16:30 Separated Owner-Only Red-Flag Cards wired
_om_src = open(os.path.join(ROOT, "chatbot_module", "omni_red_flag_brain.py"), encoding="utf-8").read()
assert "double_ship_next_day" in _om_src and "rf_cards_" in _cfo_src, "T25 GROUP-2 NEXT-DAY DUP OR SEPARATED RF CARDS MISSING"
# 26. 4x/day kkcaround_bot Red-Flag Cards (09:30/13:00/16:30/20:30) with Admin-Blame & 1B Suspect Watch
assert '"1300"' in _cfo_src and '"2030"' in _cfo_src and "โอน 1฿ ไร้ประวัติ" in _cfo_src, "T26 4X/DAY RED-FLAG CARDS MISSING"
# 27. Full-History Return Alert (count + dates + amounts + total ฿) + Rolling 4-Day Daily Board + Auto Cloud Backup on MyOrder Sync
assert "รวมยอดตีกลับ" in _app_src and "_LAST_MO_CLOUD_BKP_TS" in _app_src, "T27 RETURN-HISTORY TOTAL OR MO AUTO-BACKUP MISSING"
assert "เทียบส่งรายวัน 4 วันล่าสุด" in _cfo_src and "งานตามพัสดุ & แพ็กของด่วน" in _cfo_src, "T27 4-DAY BOARD OR OFFICE OPS CARD MISSING"
# 28. Synergy-Safe Ads Cut-Loss (>=10:30, Balance Guard >=2 Msg + >=2 Pur, CPR-only Msg) + Auto Step-Scale (10k->16k) + Emergency Brake (<2.2x)
_am_src28 = open(os.path.join(ROOT, "chatbot_module", "ads_monitor.py"), encoding="utf-8").read()
assert "after_1030" in _am_src28 and "online_msg_active > 2" in _am_src28 and "online_pur_active > 2" in _am_src28, "T28 BALANCE GUARD MISSING"
assert "cur_daily_cap < 16000" in _am_src28 and "real_roas >= 3.8" in _am_src28 and "real_roas < 2.2" in _am_src28, "T28 STEP-SCALE/BRAKE MISSING"

print("T13-T28 ALL GUARDS + SYNERGY-SAFE ADS CUT-LOSS & STEP-SCALE OK")
