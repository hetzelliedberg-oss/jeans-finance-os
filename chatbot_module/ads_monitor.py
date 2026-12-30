"""24/7 Meta Ads Spend & Cost-Per-Chat Watchdog (checks every 5 minutes, today's spend only)."""

import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests
from typing import Any, Dict, List

from db import get_settings, update_setting
from meta_client import meta_client
from telegram_notifier import _send_tg, get_admin_dm_ids

BRANCH_KEYWORDS = ("โคราช", "อุดร", "ขอนแก่น", "korat", "udn", "kkc")
OPS_ALERT_COOLDOWN_SEC = 4 * 3600


def _notify_ads_paused(text: str) -> None:
    """OWNER-ONLY privacy lock: Ads spend, budget, ROAS & cap alerts NEVER go to staff/Office Lopburi group!"""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        return
    owner_id = (get_settings().get("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_OWNER_ID", "") or "2146749969").strip()
    if owner_id:
        _send_tg(bot_token, owner_id, text)


def _extract_roas(ins: Dict[str, Any], spend: float) -> float:
    for pr in ins.get("purchase_roas", []) or []:
        try:
            val = float(pr.get("value") or 0)
            if val > 0:
                return round(val, 2)
        except Exception:
            pass
    if spend > 0:
        for av in ins.get("action_values", []) or []:
            if av.get("action_type") in ("omni_purchase", "offsite_conversion.fb_pixel_purchase", "purchase"):
                try:
                    return round(float(av.get("value") or 0) / spend, 2)
                except Exception:
                    pass
    return 0.0


def _fb_ok(resp) -> bool:
    try:
        j = resp.json() if resp.content else {}
    except Exception:
        return False
    return resp.status_code == 200 and j.get("success") is not False and "error" not in j


def _fb_err(resp) -> str:
    try:
        j = resp.json() if resp.content else {}
        return str((j.get("error") or {}).get("message") or j)[:200]
    except Exception:
        return f"HTTP {getattr(resp, 'status_code', '?')}"


# Owner-approved exact 11 campaigns to run at 07:00 BKK daily (9 existing + 2 new 29-12-69; ALL other campaigns MUST stay PAUSED)
DAILY_0700_WHITELIST_IDS = [
    "120252634779800040",  # ยอดขาย ซื้อ หมุน โพส 18-12-2026 A
    "120252738946670040",  # ยอดขาย ซื้อ หมุน โพส 25-12-69 A
    "120252613670470040",  # ยอดขาย ซื้อ หมุน โพส 17-12-69 B
    "120252650123150040",  # ยอดขาย ซื้อ หมุน โพส 19-12-2026 A
    "120252739009350040",  # ยอดขาย ทัก หมุน โพส 25-12-69 A
    "120252650168850040",  # ยอดขาย ซื้อ หมุน โพส 19-12-2026 B
    "120252650128640040",  # ยอดขาย ทัก หมุน โพส 19-12-2026 A
    "120252100997300040",  # ยอดขาย ทัก หมุน โพส (ปัง)
    "120252613629370040",  # ยอดขาย ทัก หมุน โพส 17-12-69 B
    "120252792279250040",  # ยอดขาย ทัก หมุน โพส 29-12-69 (NEW)
    "120252792226530040",  # ยอดขาย ซื้อ หมุน โพส 29-12-69 (NEW)
]


def check_and_reset_spend_cap_0800() -> Dict[str, Any]:
    """DAILY 07:00 BKK ads kick-start (retries every monitor cycle until it FULLY succeeds; window 07:00-09:00):
    1) Reset Ad Account spent counter to 0 (spend_cap_action=reset) and VERIFY the counter really dropped
    2) Set spend_cap = 10,000 THB and VERIFY it
    3) Pause -> re-open every campaign that ran yesterday / is ACTIVE (never touches campaigns the owner or the
       ROAS monitor left PAUSED) with retries, and persists the pending ids so a half-done toggle can NEVER leave
       campaigns paused (even outside the window).
    The two 'done today' flags are saved ONLY after each part is verified (the old version saved the flag even when the
    reset failed, so the cap stayed consumed and ads stopped at ~2,000 THB without any retry)."""
    bkk_now = datetime.now(timezone(timedelta(hours=7)))
    today_str = bkk_now.strftime("%Y-%m-%d")
    settings = get_settings()

    meta_client.reload_env()
    tok = meta_client.get_user_token()
    ad_acct = meta_client.ad_account_id
    if not tok or not ad_acct:
        return {"ok": False, "error": "Missing token or ad_account_id"}

    # SAFETY NET (any time of day): re-open campaigns left paused by an interrupted pause->reopen toggle
    try:
        pending_ids = json.loads(settings.get("campaign_kick_pending") or "[]")
    except Exception:
        pending_ids = []
    if pending_ids:
        left = []
        for cid in pending_ids:
            try:
                ar = requests.post(f"https://graph.facebook.com/v21.0/{cid}", data={"status": "ACTIVE", "access_token": tok}, timeout=15)
                if not _fb_ok(ar):
                    left.append(cid)
            except Exception:
                left.append(cid)
        update_setting("campaign_kick_pending", json.dumps(left))
        if not left:
            _notify_ads_paused(f"✅ <b>[Ads Safety Net]</b> เปิดแคมเปญที่ค้างสถานะ PAUSED กลับมาครบ {len(pending_ids)} แคมเปญแล้ว")
        else:
            _notify_ads_paused(f"🚨 <b>[Ads Safety Net]</b> เปิดแคมเปญกลับไม่สำเร็จ {len(left)}/{len(pending_ids)} (จะลองใหม่ทุก 5 นาที): {', '.join(left[:6])}")
        settings = get_settings()

    in_window = 7 <= bkk_now.hour < 9  # 07:00 - 08:59 BKK
    if not in_window:
        return {"ok": True, "skipped": "outside_0700_window"}

    money_done = settings.get("last_spend_cap_money_date") == today_str
    kick_done = settings.get("last_campaign_kick_date") == today_str
    if money_done and kick_done:
        return {"ok": True, "skipped": "already_ran_today"}

    # attempt counter (for alert throttling)
    att_raw = str(settings.get("spend_cap_reset_attempts") or "")
    attempts = int(att_raw.split(":")[1]) if att_raw.startswith(today_str + ":") and att_raw.split(":")[1].isdigit() else 0
    attempts += 1
    update_setting("spend_cap_reset_attempts", f"{today_str}:{attempts}")

    try:
        r_pre = requests.get(
            f"https://graph.facebook.com/v21.0/{ad_acct}",
            params={"fields": "name,account_status,amount_spent,spend_cap", "access_token": tok},
            timeout=15,
        ).json()
        pre_spent = int(r_pre.get("amount_spent") or 0)
        pre_cap = int(r_pre.get("spend_cap") or 0)
        acc_name = r_pre.get("name") or ad_acct

        reset_ok, cap_ok, errs = money_done, money_done, []
        post_spent_c, post_cap_c = pre_spent, pre_cap
        if not money_done:
            # Step 1: reset spent counter, then VERIFY it really dropped
            if pre_spent > 30000:  # > 300 THB counted -> must reset
                r_rst = requests.post(f"https://graph.facebook.com/v21.0/{ad_acct}", data={"spend_cap_action": "reset", "access_token": tok}, timeout=20)
                if not _fb_ok(r_rst):
                    errs.append("reset:" + _fb_err(r_rst))
            # Step 2: set cap 10,000 THB
            r_cap = requests.post(f"https://graph.facebook.com/v21.0/{ad_acct}", data={"spend_cap": "10000", "access_token": tok}, timeout=20)
            if not _fb_ok(r_cap):
                errs.append("cap:" + _fb_err(r_cap))
            # Verify both from Meta (source of truth)
            r_post = requests.get(
                f"https://graph.facebook.com/v21.0/{ad_acct}",
                params={"fields": "account_status,amount_spent,spend_cap", "access_token": tok},
                timeout=15,
            ).json()
            post_spent_c = int(r_post.get("amount_spent") or 0)
            post_cap_c = int(r_post.get("spend_cap") or 0)
            reset_ok = post_spent_c <= 30000          # counter back to ~0 (<= 300 THB spent since reset)
            cap_ok = post_cap_c == 1000000            # exactly 10,000.00 THB (Meta returns minor units)
            if reset_ok and cap_ok:
                update_setting("last_spend_cap_money_date", today_str)
                money_done = True

        # Step 3: Strict 07:00 Whitelist Kick-Start (ONLY after money reset + 10,000 THB cap verified OK)
        # Turns ON ONLY the owner-approved whitelist campaigns (even if currently PAUSED) and keeps ALL others PAUSED!
        kicked, total_target, failed_ids, target_names = 0, 0, [], []
        if money_done and not kick_done:
            try:
                wl_raw = settings.get("ads_0700_whitelist_ids")
                wl_ids = json.loads(wl_raw) if wl_raw else list(DAILY_0700_WHITELIST_IDS)
            except Exception:
                wl_ids = list(DAILY_0700_WHITELIST_IDS)
            wl_set = {str(x) for x in wl_ids}

            # Ensure ANY non-whitelisted ACTIVE campaign across ALL pages is PAUSED (Meta requires field='effective_status')
            _act_url = f"https://graph.facebook.com/v21.0/{ad_acct}/campaigns"
            _act_params = {
                "fields": "id,name,status",
                "filtering": json.dumps([{"field": "effective_status", "operator": "IN", "value": ["ACTIVE"]}]),
                "limit": 100,
                "access_token": tok,
            }
            for _pg in range(5):
                r_act = requests.get(_act_url, params=_act_params, timeout=25).json()
                for c in (r_act.get("data") or []):
                    cid = str(c["id"])
                    if cid not in wl_set:
                        try:
                            requests.post(f"https://graph.facebook.com/v21.0/{cid}", data={"status": "PAUSED", "access_token": tok}, timeout=15)
                        except Exception:
                            pass
                _nxt = (r_act.get("paging") or {}).get("next")
                if not _nxt:
                    break
                _act_url, _act_params = _nxt, None

            # Fetch exact status of ONLY our whitelisted campaign IDs + their child adsets (100% immune to pagination!)
            r_wl = requests.get(
                "https://graph.facebook.com/v21.0/",
                params={"ids": ",".join(wl_ids), "fields": "id,name,status,adsets{id,status}", "access_token": tok},
                timeout=25,
            ).json()
            camp_by_id = {str(k): v for k, v in (r_wl or {}).items() if isinstance(v, dict) and v.get("id")}

            # If a whitelisted campaign is already ACTIVE, pause briefly to force Meta delivery kick-start; if PAUSED, directly activate
            to_reopen = [cid for cid in wl_ids if cid in camp_by_id]
            paused_adset_ids = []
            total_target = len(to_reopen)
            for cid in to_reopen:
                target_names.append(camp_by_id[cid].get("name") or cid)
                for _as in ((camp_by_id[cid].get("adsets") or {}).get("data") or []):
                    if _as.get("id") and _as.get("status") != "ACTIVE":
                        paused_adset_ids.append(str(_as["id"]))
                if camp_by_id[cid].get("status") == "ACTIVE":
                    try:
                        requests.post(f"https://graph.facebook.com/v21.0/{cid}", data={"status": "PAUSED", "access_token": tok}, timeout=15)
                    except Exception:
                        pass
            update_setting("campaign_kick_pending", json.dumps(to_reopen))
            if to_reopen:
                time.sleep(3)
            # Re-activate any PAUSED child adsets inside the 11 whitelisted campaigns (prevents zombie ACTIVE campaigns with 0 spend!)
            for asid in paused_adset_ids:
                try:
                    requests.post(f"https://graph.facebook.com/v21.0/{asid}", data={"status": "ACTIVE", "access_token": tok}, timeout=15)
                except Exception:
                    pass
            pending = list(to_reopen)
            for _ in range(3):
                nxt = []
                for cid in pending:
                    try:
                        if not _fb_ok(requests.post(f"https://graph.facebook.com/v21.0/{cid}", data={"status": "ACTIVE", "access_token": tok}, timeout=15)):
                            nxt.append(cid)
                    except Exception:
                        nxt.append(cid)
                pending = nxt
                if not pending:
                    break
                time.sleep(4)
            update_setting("campaign_kick_pending", json.dumps(pending))
            failed_ids = pending
            kicked = total_target - len(pending)
            if total_target > 0 and not pending:
                update_setting("last_campaign_kick_date", today_str)
                kick_done = True

        all_ok = money_done and kick_done
        if all_ok:
            update_setting("last_spend_cap_reset_date", today_str)  # legacy flag, saved ONLY on full success
            msg = (
                f"✅ <b>[07:00 Auto Reset + รีสตาร์ตแคมเปญสำเร็จ — ตรวจกับ Meta แล้ว]</b>\n"
                f"บัญชี: {acc_name}\n"
                f"• ยอดใช้ไปในลิมิต: ฿{pre_spent/100:,.2f} ➡️ <b>฿{post_spent_c/100:,.2f}</b>\n"
                f"• วงเงินบัญชี: ฿{pre_cap/100:,.2f} ➡️ <b>฿{post_cap_c/100:,.0f}</b>\n"
                f"• ปิด→เปิดแคมเปญที่วิ่งเมื่อวาน: <b>{kicked}/{total_target}</b>\n"
                f"• (รอบที่ {attempts} ของเช้านี้)"
            )
            _notify_ads_paused(msg)
        elif attempts in (1, 3, 6, 12, 24):
            msg = (
                f"⚠️ <b>[07:00 Auto Reset ยังไม่สมบูรณ์ — กำลังลองใหม่อัตโนมัติทุก 5 นาที]</b>\n"
                f"รอบที่ {attempts}: ยอดใช้ไป ฿{post_spent_c/100:,.2f} / วงเงิน ฿{post_cap_c/100:,.0f}\n"
                f"• reset_ok={reset_ok} cap_ok={cap_ok} kick_done={kick_done} เปิดไม่สำเร็จ={len(failed_ids)}\n"
                f"• error: {'; '.join(errs)[:300] or '-'}\n"
                f"• หมดเวลาลองใหม่ 09:00 — ถ้ายังไม่ผ่านให้ปลดลิมิตด้วยมือใน Ads Manager!"
            )
            _notify_ads_paused(msg)
        return {
            "ok": all_ok,
            "attempt": attempts,
            "pre_spent": pre_spent / 100.0,
            "post_spent": post_spent_c / 100.0,
            "post_cap": post_cap_c / 100.0,
            "reopened": kicked,
            "total_target": total_target,
            "money_done": money_done,
            "kick_done": kick_done,
            "errors": errs,
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "attempt": attempts}



def run_ads_monitor_cycle(dry_run: bool = False) -> Dict[str, Any]:
    """Audit active/today-paused ad sets: pause underperformers (ROAS < 2.5), protect/re-open ROAS > 3.0."""
    meta_client.reload_env()
    tok = meta_client.get_user_token()
    ad_acct = meta_client.ad_account_id
    if not tok or not ad_acct:
        return {"ok": False, "error": "Missing FB_ACCESS_TOKEN or AD_ACCOUNT_ID"}

    fields_str = "id,name,status,effective_status,campaign{id,name,status},insights.date_preset(today){spend,cpm,cpc,actions,action_values,purchase_roas}"
    url = f"https://graph.facebook.com/v21.0/{ad_acct}/adsets"
    params = {
        "fields": fields_str,
        "filtering": json.dumps([{"field": "effective_status", "operator": "IN", "value": ["ACTIVE"]}]),
        "limit": 100,
        "access_token": tok,
    }
    r = requests.get(url, params=params, timeout=20)
    data = r.json()
    if "error" in data:
        return {"ok": False, "error": data["error"]}

    checked: List[Dict[str, Any]] = []
    paused: List[Dict[str, Any]] = []
    reactivated: List[Dict[str, Any]] = []

    bkk_now = datetime.now(timezone(timedelta(hours=7)))
    bkk_today = bkk_now.strftime("%Y-%m-%d")
    bkk_hour = bkk_now.hour
    try:
        peak_state = json.loads(get_settings().get("ads_peak_roas_today") or "{}")
    except Exception:
        peak_state = {}
    if peak_state.get("date") != bkk_today:
        peak_state = {"date": bkk_today, "peaks": {}, "cpr_floors": {}, "bot_paused_ids": []}
    peaks: Dict[str, float] = dict(peak_state.get("peaks") or {})
    cpr_floors: Dict[str, float] = dict(peak_state.get("cpr_floors") or {})
    bot_paused_ids: List[str] = list(peak_state.get("bot_paused_ids") or [])
    peaks_changed = False

    adsets_list: List[Dict[str, Any]] = list(data.get("data", []))
    if bot_paused_ids:
        try:
            pr_res = requests.get(
                "https://graph.facebook.com/v21.0/",
                params={"ids": ",".join(bot_paused_ids[:50]), "fields": fields_str, "access_token": tok},
                timeout=15,
            ).json()
            seen_ids = {a.get("id") for a in adsets_list}
            for aid, aobj in pr_res.items():
                if isinstance(aobj, dict) and aobj.get("id") and aid not in seen_ids:
                    adsets_list.append(aobj)
        except Exception:
            pass

    tot_onl_sp = 0.0
    tot_onl_ch = 0
    online_msg_active = 0
    online_pur_active = 0
    for _a in adsets_list:
        _cn = ((_a.get("campaign") or {}).get("name") or "") + " " + (_a.get("name") or "")
        if any(k in _cn.lower() for k in BRANCH_KEYWORDS):
            continue
        if _a.get("effective_status") == "ACTIVE":
            if "ทัก" in _cn.lower():
                online_msg_active += 1
            elif "ซื้อ" in _cn.lower():
                online_pur_active += 1
        _ins_l = (_a.get("insights") or {}).get("data", [])
        _ins = _ins_l[0] if _ins_l else {}
        _sp = float(_ins.get("spend") or 0.0)
        if _sp <= 0:
            continue
        _acts = {x["action_type"]: int(float(x.get("value") or 0)) for x in _ins.get("actions", [])}
        _ch = max(_acts.get("onsite_conversion.total_messaging_connection", 0), _acts.get("onsite_conversion.messaging_conversation_started_7d", 0))
        tot_onl_sp += _sp
        tot_onl_ch += _ch
    avg_cpr_online = round(tot_onl_sp / tot_onl_ch, 2) if tot_onl_ch > 0 else 95.0
    after_1030 = (bkk_now.hour > 10) or (bkk_now.hour == 10 and bkk_now.minute >= 30)
    today_ddmm = bkk_now.strftime("%d-%m")

    for adset in adsets_list:
        adset_id = adset.get("id", "")
        adset_name = adset.get("name", "")
        eff_status = adset.get("effective_status", "")
        camp_name = (adset.get("campaign") or {}).get("name", "")
        ins_list = (adset.get("insights") or {}).get("data", [])
        ins = ins_list[0] if ins_list else {}
        spend = float(ins.get("spend") or 0.0)
        if eff_status == "PAUSED" and spend <= 0:
            continue

        actions = {a["action_type"]: int(float(a.get("value") or 0)) for a in ins.get("actions", [])}
        # Count both new + returning chats (total_messaging_connection fallback to messaging_conversation_started_7d)
        chats = max(
            actions.get("onsite_conversion.total_messaging_connection", 0),
            actions.get("onsite_conversion.messaging_conversation_started_7d", 0),
        )
        cpr = round(spend / chats, 2) if chats > 0 else None
        cpm = round(float(ins.get("cpm") or 0.0), 2)
        cpc = round(float(ins.get("cpc") or 0.0), 2)
        roas = _extract_roas(ins, spend)

        combined = f"{camp_name} {adset_name}".lower()
        is_branch = any(k in combined for k in BRANCH_KEYWORDS)
        is_purchase_obj = "ซื้อ" in combined

        purchases = max(
            actions.get("purchase", 0),
            actions.get("omni_purchase", 0),
            actions.get("offsite_conversion.fb_pixel_purchase", 0),
        )
        # Never auto-reopen paused ads (closed stays closed)
        should_reactivate = False

        should_pause = False
        rule_reason = ""
        if eff_status == "ACTIVE":
            if is_branch:
                # Branch (Korat/UDN/KKC) Cut-Loss (never auto-reopen):
                # 1) spend > 50 THB, 0 chats, and (CPM > 130 or CPC > 3.0) -> PAUSE
                # 2) spend >= 80 THB and 0 chats -> PAUSE
                # 3) spend >= 120 THB and (chats < 2 or CPM > 140) -> PAUSE
                # 4) spend >= 180 THB and CPR > 80 THB/chat -> PAUSE
                cpr_txt = f"{cpr:.0f}฿/ทัก" if cpr is not None else "0 ทัก"
                if spend > 50.0 and chats < 1 and (cpm > 130.0 or cpc > 3.0):
                    should_pause = True
                    rule_reason = f"แอดสาขาใช้งบวันนี้ {spend:.0f}฿ (>50฿) ยัง 0 ทัก และ CPM {cpm:.0f}฿ / CPC {cpc:.2f}฿"
                elif spend >= 80.0 and chats < 1:
                    should_pause = True
                    rule_reason = f"แอดสาขาใช้งบวันนี้ {spend:.0f}฿ (>=80฿) ยัง 0 ทัก (CPM {cpm:.0f}฿)"
                elif spend >= 120.0 and (chats < 2 or cpm > 140.0):
                    should_pause = True
                    rule_reason = f"แอดสาขาใช้งบวันนี้ {spend:.0f}฿ (>=120฿) ได้ {chats} ทัก ({cpr_txt}), CPM {cpm:.0f}฿"
                elif spend >= 180.0 and (cpr is None or cpr > 80.0):
                    should_pause = True
                    rule_reason = f"แอดสาขาใช้งบวันนี้ {spend:.0f}฿ (>=180฿) ค่าทักแพงเกิน {cpr_txt} (>80฿/ทัก)"
            else:
                # Synergy-Safe Online Cut-Loss (backtested on 30-day shop data):
                # 1) Time gate: NEVER cut online adsets before 10:30 BKK (avoid morning warm-up false kills)
                # 2) Balance Guard: ALWAYS keep >=2 Messaging + >=2 Purchase adsets active (synergy = 2x profit!)
                # 3) Messaging ('ทัก') is judged strictly by CPR (NEVER killed by Pixel ROAS!)
                # 4) Purchase ('ซื้อ') is judged by Purchases & Pixel ROAS
                is_msg_obj = "ทัก" in combined
                is_purchase_obj = ("ซื้อ" in combined) and not is_msg_obj
                is_new_today = today_ddmm in combined
                cpr_txt = f"{cpr:.0f}฿/ทัก" if cpr is not None else "0 ทัก"
                if after_1030:
                    if is_msg_obj:
                        if online_msg_active > 2:
                            if spend >= 450.0 and (cpr is None or cpr > 140.0):
                                should_pause = True
                                rule_reason = f"A2-ทักแพง ({bkk_now.strftime('%H:%M')}): งบ {spend:.0f}฿ (>=450฿) ค่าทัก {cpr_txt} (>140฿) | เหลือทัก {online_msg_active-1} ตัว"
                            elif spend >= 850.0 and (cpr is None or cpr > 115.0) and purchases < 1:
                                should_pause = True
                                rule_reason = f"A2-ทัก0ซื้อ ({bkk_now.strftime('%H:%M')}): งบ {spend:.0f}฿ (>=850฿) ค่าทัก {cpr_txt} (>115฿) และ 0 ซื้อ"
                    else:
                        if online_pur_active > 2:
                            zero_pur_lim = 650.0 if is_new_today else 500.0
                            if spend >= zero_pur_lim and purchases < 1 and chats <= 2:
                                should_pause = True
                                rule_reason = f"A1-ซื้อ0บิล ({bkk_now.strftime('%H:%M')}): งบ {spend:.0f}฿ (>={zero_pur_lim:.0f}฿) ยัง 0 ซื้อ / {chats} ทัก | เหลือซื้อ {online_pur_active-1} ตัว"
                            elif spend >= 900.0 and roas < 2.0:
                                should_pause = True
                                rule_reason = f"A1-ROASต่ำ ({bkk_now.strftime('%H:%M')}): งบ {spend:.0f}฿ (>=900฿) ROAS {roas:.2f}x (<2.0x)"

        row = {
            "adset_id": adset_id,
            "campaign_name": camp_name,
            "adset_name": adset_name,
            "type": "BRANCH" if is_branch else "ONLINE",
            "effective_status": eff_status,
            "spend_today": round(spend, 2),
            "chats_today": chats,
            "cost_per_chat": cpr,
            "cpm_today": cpm,
            "roas_today": roas,
            "should_pause": should_pause,
            "should_reactivate": should_reactivate,
            "paused": False,
            "reactivated": False,
        }

        if should_reactivate and not dry_run:
            ar = requests.post(
                f"https://graph.facebook.com/v21.0/{adset_id}",
                data={"status": "ACTIVE", "access_token": tok},
                timeout=15,
            ).json()
            if ar.get("success"):
                row["reactivated"] = True
                reactivated.append(row)
                if adset_id in bot_paused_ids:
                    bot_paused_ids.remove(adset_id)
                    peaks_changed = True
                _notify_ads_paused(f"🟢 เปิดแอดคืนอัตโนมัติ (มียอดซื้อกลับมา {purchases} ซื้อ / ROAS {roas:.2f}): {camp_name} | {adset_name}")

        if should_pause and not dry_run:
            pr = requests.post(
                f"https://graph.facebook.com/v21.0/{adset_id}",
                data={"status": "PAUSED", "access_token": tok},
                timeout=15,
            ).json()
            if pr.get("success"):
                row["paused"] = True
                paused.append(row)
                if adset_id not in bot_paused_ids:
                    bot_paused_ids.append(adset_id)
                    peaks_changed = True
                if not is_branch:
                    if "ทัก" in combined:
                        online_msg_active = max(0, online_msg_active - 1)
                    elif "ซื้อ" in combined:
                        online_pur_active = max(0, online_pur_active - 1)
                _notify_ads_paused(f"🛑 ปิดแอดอัตโนมัติ: {camp_name} | {adset_name}\nเหตุผล: {rule_reason}")
            else:
                row["pause_error"] = pr

        checked.append(row)

    if peaks_changed:
        update_setting("ads_peak_roas_today", json.dumps({"date": bkk_today, "peaks": peaks, "cpr_floors": cpr_floors, "bot_paused_ids": bot_paused_ids}))

    # Flag broken/zombie setups: Active adsets spending 0 and Active campaigns with all child adsets paused
    zombie_active = [
        {"campaign_name": r["campaign_name"], "adset_name": r["adset_name"], "adset_id": r["adset_id"]}
        for r in checked
        if r["effective_status"] == "ACTIVE" and r["spend_today"] <= 0
    ]

    all_adsets_paused_camps: List[Dict[str, Any]] = []
    try:
        camp_res = requests.get(
            f"https://graph.facebook.com/v21.0/{ad_acct}/campaigns",
            params={
                "fields": "id,name,status,effective_status,adsets{id,name,status,effective_status}",
                "filtering": json.dumps([{"field": "effective_status", "operator": "IN", "value": ["ACTIVE"]}]),
                "limit": 100,
                "access_token": tok,
            },
            timeout=15,
        ).json()
        for c in camp_res.get("data", []):
            childs = (c.get("adsets") or {}).get("data", []) or []
            active_childs = [a for a in childs if a.get("effective_status") == "ACTIVE"]
            if not active_childs:
                all_adsets_paused_camps.append(
                    {
                        "campaign_id": c.get("id", ""),
                        "campaign_name": c.get("name", ""),
                        "adset_count": len(childs),
                        "adset_statuses": [a.get("effective_status") for a in childs],
                    }
                )
    except Exception:
        pass

    # Ops Telegram spam ("⚠️ แจ้งเตือนแอดเปิดอยู่แต่ไม่วิ่ง / ลูกแอดถูกปิดอยู่") disabled per owner request;
    # keep counts & lists in the JSON response below for dashboard inspection only.

    # Rule C (Auto Step-Scale +2,000 THB: 10k -> 12k -> 14k -> max 16k) + Rule D (Emergency ROAS Brake <2.2x)
    # + Rule E (Owner-Only NPM & Ads Drift Early Warning) + Rule F (Owner-Only 15-Min Auto-Report 08:00-22:00 BKK!)
    scale_info: Dict[str, Any] = {}
    if not dry_run and 8 <= bkk_hour < 22:
        try:
            import sqlite3 as _sq
            from myorder_audit import _get_fin_hub_path

            # Always fetch TRUE account-wide today spend, messages & Meta purchase value (includes paused campaigns!)
            acct_today_spend = tot_onl_sp
            acct_today_msgs = tot_onl_ch
            meta_today_val = 0.0
            try:
                _ai = requests.get(
                    f"https://graph.facebook.com/v21.0/{ad_acct}/insights",
                    params={"date_preset": "today", "fields": "spend,actions,action_values", "access_token": tok},
                    timeout=15,
                ).json().get("data", [])
                if _ai:
                    acct_today_spend = max(tot_onl_sp, float(_ai[0].get("spend") or 0.0))
                    for _ac in (_ai[0].get("actions") or []):
                        if _ac.get("action_type") == "onsite_conversion.messaging_conversation_started_7d":
                            acct_today_msgs = int(float(_ac.get("value") or 0))
                    for _av in (_ai[0].get("action_values") or []):
                        if _av.get("action_type") in ("omni_purchase", "purchase", "onsite_conversion.purchase"):
                            if _av.get("action_type") == "omni_purchase" or meta_today_val == 0:
                                meta_today_val = float(_av.get("value") or 0.0)
            except Exception:
                pass

            # Exact 100% match with Finance OS Web P&L: call calculate_pnl() directly (COGS + commission + labor + packing + COD 2.14% + ads)
            real_online_sales = 0.0
            real_online_orders = 0
            est_net_profit = 0.0
            npm_pct = 0.0
            eff_spend = acct_today_spend
            try:
                import sys as _sys_fe
                _root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if _root_dir not in _sys_fe.path:
                    _sys_fe.path.insert(0, _root_dir)
                from backend.fb_ads_client import sync_fb_ads_to_db
                sync_fb_ads_to_db(bkk_today, bkk_today)
                from backend.finance_engine import calculate_pnl
                _pkpi = (calculate_pnl(bkk_today, bkk_today, "online") or {}).get("kpi") or {}
                real_online_orders = int(_pkpi.get("orders_count") or 0)
                real_online_sales = float(_pkpi.get("sales") or 0.0)
                est_net_profit = round(float(_pkpi.get("net_profit") or 0.0), 2)
                npm_pct = round(float(_pkpi.get("net_margin") or 0.0), 2)
            except Exception:
                _fp = _get_fin_hub_path()
                if _fp and os.path.exists(_fp):
                    _c = _sq.connect(_fp, timeout=5.0)
                    _r = _c.execute(
                        "SELECT COUNT(*), COALESCE(SUM(total_sales),0), COALESCE(SUM(cogs_total),0), COALESCE(SUM(cod_amount),0), COALESCE(SUM(commission_amount),0) "
                        "FROM orders WHERE order_date = ? AND status != 'cancelled' AND source_channel = 'online'",
                        (bkk_today,),
                    ).fetchone()
                    real_online_orders = int(_r[0] or 0) if _r else 0
                    real_online_sales = float(_r[1] or 0.0) if _r else 0.0
                    _cogs = float(_r[2] or 0.0) if _r else 0.0
                    _cod = float(_r[3] or 0.0) if _r else 0.0
                    _comm = float(_r[4] or 0.0) if _r else 0.0
                    _c.close()
                    _exp = eff_spend + 1132.0 + _comm + (real_online_orders * 15.0) + (_cod * 0.0214)
                    est_net_profit = round(real_online_sales - _cogs - _exp, 2)
                    npm_pct = round((est_net_profit / real_online_sales) * 100.0, 2) if real_online_sales > 0 else 0.0

            real_roas = round(real_online_sales / eff_spend, 2) if eff_spend > 0 else 0.0
            meta_roas_all = round(meta_today_val / eff_spend, 2) if eff_spend > 0 else 0.0
            ads_pct = round((eff_spend / real_online_sales) * 100.0, 2) if real_online_sales > 0 else 0.0

            st_cap = get_settings()
            cap_state = json.loads(st_cap.get("ads_step_scale_state") or "{}")
            if cap_state.get("date") != bkk_today:
                cap_state = {"date": bkk_today, "daily_cap": 10000, "brake_triggered": False}
            cur_daily_cap = int(cap_state.get("daily_cap") or 10000)
            scale_info = {
                "today_online_spend": round(eff_spend, 2),
                "real_online_sales": round(real_online_sales, 2),
                "real_online_orders": real_online_orders,
                "real_roas": real_roas,
                "ads_pct": ads_pct,
                "est_npm_pct": npm_pct,
                "daily_cap": cur_daily_cap,
            }

            # Rule F: Owner-Only 15-Minute Auto-Report (08:00-22:00 BKK whenever ads are spending!)
            if eff_spend >= 200.0:
                try:
                    rep15 = json.loads(st_cap.get("ads_15m_report_state") or "{}")
                except Exception:
                    rep15 = {}
                now_ts_15 = int(time.time())
                if rep15.get("date") != bkk_today:
                    rep15 = {
                        "date": bkk_today,
                        "last_ts": 0,
                        "prev_spend": eff_spend,
                        "prev_msgs": acct_today_msgs,
                        "prev_orders": real_online_orders,
                        "prev_sales": real_online_sales,
                        "prev_npm": npm_pct,
                    }
                if now_ts_15 - int(rep15.get("last_ts") or 0) >= 870:  # every ~15 min (5m loop -> fires cleanly at 15m)
                    d15_sp = max(0.0, eff_spend - float(rep15.get("prev_spend") or eff_spend))
                    d15_msg = max(0, acct_today_msgs - int(rep15.get("prev_msgs") or acct_today_msgs))
                    d15_ord = max(0, real_online_orders - int(rep15.get("prev_orders") or real_online_orders))
                    d15_sl = max(0.0, real_online_sales - float(rep15.get("prev_sales") or real_online_sales))
                    d15_cpr = f"฿{d15_sp / d15_msg:.0f}/ทัก" if d15_msg > 0 else ("0 ทัก" if d15_sp > 0 else "-")
                    d15_npm = round(npm_pct - float(rep15.get("prev_npm") or npm_pct), 2)
                    if d15_sp >= 300 and d15_sl == 0 and d15_msg <= 1:
                        badge = "🔴 เริ่มเงียบ/เลือดซิบ!"
                    elif real_roas >= 3.8 and ads_pct <= 25.0:
                        badge = "🟢 ปังมาก/ขาขึ้น"
                    elif real_roas >= 3.0:
                        badge = "🟡 ทรงตัวดี"
                    else:
                        badge = "🟠 เฝ้าระวังใกล้ชิด!"
                    _notify_ads_paused(
                        f"⏱️ <b>[Auto-Audit 15 นาที — {bkk_now.strftime('%H:%M')} น.]</b> {badge}\n"
                        f"• <b>รอบ 15 นาทีล่าสุด:</b> แอด +฿{d15_sp:,.0f} | ทัก +{d15_msg} ({d15_cpr}) | TG +{d15_ord} บิล (+฿{d15_sl:,.0f})\n"
                        f"• <b>รวมทั้งบัญชี (เปิด+ปิด):</b> แอด ฿{eff_spend:,.0f} | TG <b>฿{real_online_sales:,.0f}</b> ({real_online_orders} บิล)\n"
                        f"• <b>True ROAS:</b> <b>{real_roas:.2f}x</b> (Meta {meta_roas_all:.2f}x) | <b>% Ads:</b> <b>{ads_pct:.1f}%</b>\n"
                        f"• <b>กำไรออนไลน์จริง (ตรง Finance OS 100%):</b> <b>฿{est_net_profit:+,.2f} ({npm_pct:.2f}% | {d15_npm:+.1f}%)</b> | วิ่งอยู่: ซื้อ {online_pur_active} + ทัก {online_msg_active}"
                    )
                    rep15 = {
                        "date": bkk_today,
                        "last_ts": now_ts_15,
                        "prev_spend": eff_spend,
                        "prev_msgs": acct_today_msgs,
                        "prev_orders": real_online_orders,
                        "prev_sales": real_online_sales,
                        "prev_npm": npm_pct,
                    }
                    update_setting("ads_15m_report_state", json.dumps(rep15))

            # Rule E: Owner-Only NPM & % Ads Early-Warning Guard (triggers on >=1.5% NPM drop, Meta illusion, or marginal bleed!)
            if after_1030 and eff_spend >= 3000.0 and real_online_sales >= 10000.0:
                try:
                    drift = json.loads(st_cap.get("ads_npm_drift_state") or "{}")
                except Exception:
                    drift = {}
                now_ts = int(time.time())
                if drift.get("date") != bkk_today:
                    drift = {
                        "date": bkk_today,
                        "peak_npm": npm_pct,
                        "min_ads_pct": ads_pct,
                        "last_npm_alert_ts": 0,
                        "last_npm_alert_val": npm_pct,
                        "last_illusion_ts": 0,
                        "snap_spend": eff_spend,
                        "snap_sales": real_online_sales,
                    }
                if npm_pct > float(drift.get("peak_npm") or -999):
                    drift["peak_npm"] = npm_pct
                    drift["min_ads_pct"] = ads_pct

                alerts_e: List[str] = []
                # E1: % NPM dropped >= 1.5% from today's peak (or another >= 1.5% drop since last alert)
                peak_npm = float(drift.get("peak_npm") or npm_pct)
                drop_from_peak = round(peak_npm - npm_pct, 2)
                if drop_from_peak >= 1.5 and (
                    (now_ts - int(drift.get("last_npm_alert_ts") or 0) >= 2700)
                    or (float(drift.get("last_npm_alert_val") or npm_pct) - npm_pct >= 1.5)
                ):
                    alerts_e.append(
                        f"📉 <b>% NPM ลดลง -{drop_from_peak:.1f}%</b> (Peak {peak_npm:.1f}% → ตอนนี้ <b>{npm_pct:.1f}%</b> | % Ads พุ่ง {drift.get('min_ads_pct', ads_pct):.1f}% → <b>{ads_pct:.1f}%</b>)"
                    )
                    drift["last_npm_alert_ts"] = now_ts
                    drift["last_npm_alert_val"] = npm_pct

                # E2: Meta "หลอกตา" (Meta over-reporting >= 5,000 THB and >= 0.6x ROAS above real TG sales)
                if (meta_today_val - real_online_sales) >= 5000.0 and (meta_roas_all - real_roas) >= 0.6 and (now_ts - int(drift.get("last_illusion_ts") or 0) >= 3600):
                    alerts_e.append(
                        f"🎭 <b>ระวัง Meta หลอกตา!</b> Meta โชว์ ฿{meta_today_val:,.0f} ({meta_roas_all:.2f}x) แต่ยอดจริง TG แค่ ฿{real_online_sales:,.0f} (<b>True ROAS {real_roas:.2f}x</b>)"
                    )
                    drift["last_illusion_ts"] = now_ts

                # E3: Marginal Bleed (last +1,000 THB spent produced < 2,000 THB real TG sales -> Marginal ROAS < 2.0x!)
                d_sp = eff_spend - float(drift.get("snap_spend") or eff_spend)
                d_sl = real_online_sales - float(drift.get("snap_sales") or real_online_sales)
                if d_sp >= 1000.0:
                    marg_roas = round(d_sl / d_sp, 2) if d_sp > 0 else 0.0
                    if marg_roas < 2.0:
                        alerts_e.append(
                            f"🩸 <b>เลือดซิบรอบล่าสุด!</b> ยิงเพิ่ม +฿{d_sp:,.0f} แต่ยอดจริง TG เข้าแค่ +฿{d_sl:,.0f} (<b>Marginal ROAS {marg_roas:.2f}x &lt; 2.0x</b>)"
                        )
                    drift["snap_spend"] = eff_spend
                    drift["snap_sales"] = real_online_sales

                update_setting("ads_npm_drift_state", json.dumps(drift))
                if alerts_e:
                    _notify_ads_paused(
                        f"⚠️ <b>[OWNER ALERT — แจ้งเตือนพิรุธ Ads &amp; NPM ({bkk_now.strftime('%H:%M')})]</b>\n"
                        + "\n".join(alerts_e)
                        + f"\n• รวมวันนี้: แอด ฿{eff_spend:,.0f} | ยอดจริง TG ฿{real_online_sales:,.0f} (<b>True ROAS {real_roas:.2f}x</b> | กำไรสุทธิ ~฿{est_net_profit:+,.0f})"
                    )

            # Rule C: Bulletproof Auto Step-Scale (+2,000 THB: 10k -> 12k -> 14k -> HARD MAX 16k)
            # ALWAYS uses Meta's REAL spend_cap & amount_spent as source of truth (100% immune to Render restarts!)
            if (
                after_1030
                and eff_spend >= 8000.0
                and bkk_hour < 18
                and real_roas >= 3.5
                and ads_pct <= 26.0
                and online_msg_active >= 2
                and online_pur_active >= 3
            ):
                acct_meta = requests.get(
                    f"https://graph.facebook.com/v21.0/{ad_acct}",
                    params={"fields": "spend_cap,amount_spent", "access_token": tok},
                    timeout=15,
                ).json()
                old_sc = int(acct_meta.get("spend_cap") or 0)
                meta_cap_thb = old_sc // 100
                meta_spent_thb = int(acct_meta.get("amount_spent") or 0) / 100.0
                # Check if any active online campaign is bleeding (spend >= 1200 & ROAS < 2.0) — never scale while bleeding!
                has_active_bleeder = any(
                    r_chk["type"] == "ONLINE"
                    and r_chk["effective_status"] == "ACTIVE"
                    and not r_chk["paused"]
                    and r_chk["spend_today"] >= 1200.0
                    and r_chk["roas_today"] < 2.0
                    for r_chk in checked
                )
                scale_info["meta_cap_thb"] = meta_cap_thb
                scale_info["meta_spent_thb"] = round(meta_spent_thb, 2)
                if (
                    meta_cap_thb > 0
                    and meta_cap_thb < 16000
                    and meta_spent_thb >= (meta_cap_thb * 0.90)
                    and not has_active_bleeder
                ):
                    new_sc_thb = min(16000, meta_cap_thb + 2000)
                    up = requests.post(
                        f"https://graph.facebook.com/v21.0/{ad_acct}",
                        data={"spend_cap": str(new_sc_thb), "access_token": tok},
                        timeout=15,
                    ).json()
                    if up.get("success"):
                        cap_state["daily_cap"] = new_sc_thb
                        update_setting("ads_step_scale_state", json.dumps(cap_state))
                        scale_info["scaled_to"] = new_sc_thb
                        _notify_ads_paused(
                            f"🚀 <b>Auto Step-Scale Cap สำเร็จ!</b> ฿{meta_cap_thb:,} → <b>฿{new_sc_thb:,}</b> (เพดานสูงสุด 16,000฿)\n"
                            f"• ยอดใช้ใน Cap: ฿{meta_spent_thb:,.0f} ({meta_spent_thb/max(meta_cap_thb,1)*100:.0f}%)\n"
                            f"• ยอดขายจริง TG: ฿{real_online_sales:,.0f} (<b>Real ROAS {real_roas:.2f}x | %Ads {ads_pct:.1f}% | NPM {npm_pct:.1f}%</b>)\n"
                            f"• แคมที่วิ่งอยู่: ทัก {online_msg_active} + ซื้อ {online_pur_active} (ไม่มีตัวสูบเลือด ✅)"
                        )
            # Rule D: Emergency Brake if spend >= 9,000 and Real ROAS < 2.2x
            elif after_1030 and eff_spend >= 9000.0 and real_roas < 2.2 and not cap_state.get("brake_triggered"):
                cap_state["brake_triggered"] = True
                update_setting("ads_step_scale_state", json.dumps(cap_state))
                killed = 0
                for row_chk in checked:
                    if row_chk["type"] == "ONLINE" and row_chk["effective_status"] == "ACTIVE" and not row_chk["paused"] and row_chk["roas_today"] < 2.2:
                        pr_e = requests.post(
                            f"https://graph.facebook.com/v21.0/{row_chk['adset_id']}",
                            data={"status": "PAUSED", "access_token": tok},
                            timeout=15,
                        ).json()
                        if pr_e.get("success"):
                            row_chk["paused"] = True
                            paused.append(row_chk)
                            killed += 1
                _notify_ads_paused(
                    f"🛑 <b>Emergency Brake ทำงาน!</b> แอดออนไลน์วันนี้ ฿{eff_spend:,.0f} แต่ยอดขายจริง TG ฿{real_online_sales:,.0f} (<b>Real ROAS {real_roas:.2f}x &lt; 2.2x</b>)\n"
                    f"• สั่ง PAUSE แคมเปญที่ ROAS &lt; 2.2x ทันที {killed} ตัว เพื่อกันขาดทุน!"
                )
        except Exception as _se:
            scale_info["error"] = str(_se)

    return {
        "ok": True,
        "active_count": len([x for x in checked if x["effective_status"] == "ACTIVE"]),
        "paused_count": len(paused),
        "reactivated_count": len(reactivated),
        "zero_spend_active_count": len(zombie_active),
        "zero_spend_active": zombie_active,
        "active_campaigns_all_adsets_paused_count": len(all_adsets_paused_camps),
        "active_campaigns_all_adsets_paused": all_adsets_paused_camps,
        "scale_info": scale_info,
        "paused": paused,
        "reactivated": reactivated,
        "adsets": checked,
    }
