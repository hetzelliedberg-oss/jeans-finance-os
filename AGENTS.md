# Multi-Machine Sync & P0 Safety Rules (Windows + MacBook)

1. **MANDATORY BEFORE ANY EDIT:** Always run `git pull --rebase origin main` so you NEVER overwrite updates pushed from the other machine (Windows/MacBook).
2. **MANDATORY BEFORE ANY PUSH:** Always run `python tests/test_p0_guards.py` and verify `ALL 12/12 P0 GUARDS & AI_SOLO CATALOG TESTS PASSED 100%!`.
3. **NEVER REVERT THESE P0 LOCKS:**
   - Official single bank account: `กรุงไทย 752-0-608832 สุพัตรา จันทร์ดัด` (hard-enforced in `_enforce_1line_human_bubbles`).
   - Primary LLM model: `gemini-2.5-flash` (`temperature=0.35`) before flash-lite models.
   - `AI_SOLO_CONFIRMED` order confirmation card in `chatbot_module/app.py` (`HANDOFF_ORDER`) + Vision Product/Slip/Address closer (`HANDOFF_IMAGE`).
   - Verified 14-photo curated catalog + 13-SKU visual fingerprint catalog (`confidence >= 85%` lock).
   - Daily `07:30 BKK` Cloud Ads Spend Cap reset (`0/10,000 THB` + pause/re-open active campaigns) in `chatbot_module/ads_monitor.py`.
