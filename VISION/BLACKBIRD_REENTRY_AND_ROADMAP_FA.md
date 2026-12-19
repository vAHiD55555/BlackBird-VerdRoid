# BlackBird — Re-entry Rationale, Vision & Execution Plan
Date: 2026-12-19
Working branch: `GPT-Advanced`
Repository: `vAHiD55555/BlackBird-VerdRoid`

## 1. Why this work is being resumed

This is not a restart and not a cosmetic dashboard pass. The repository has accumulated several parallel implementations, and the next risk is losing continuity or combining them without preserving their useful work. The immediate reason for re-entry is to establish one auditable engineering path that can safely consolidate the strongest work from the continuation and live-paper/dashboard branches while keeping the production deployment untouched.

The first deliverable is this durable decision record. It records the current assessment, boundaries, destination architecture, and order of work so a later session can resume without reconstructing tonight's reasoning.

## 2. Current assessment (evidence status)

The assessment below is based on the branch review recorded on 2026-12-19 and GitHub source/metadata inspection. It is not a claim that runtime tests, exchange connectivity, BotKeep state, or profitability have been independently verified.

### Branches
- `master` is the protected-by-process baseline for this work; it must not be changed directly.
- `gpt-6/blackbird-continuation` is the best current code foundation: it is 33 commits ahead of master and contains Constitution integration, a paper-intent API, idempotency/freshness/kill-switch controls, and performance views. PR #5 is Draft. GitHub previously reported it clean/mergeable, but this is not equivalent to passing CI or a safety review.
- `integration/live-paper-dashboard` contains valuable mobile/dashboard, public-feed fallback, single-provider market snapshot, Paper setup and deployment documentation. It is 11 commits ahead and 4 behind master, and PR #4 has conflicts. It is also reported by the user to be the currently deployed production branch; do not modify or deploy it during this work.
- `GPT-Advanced` was originally based on an older master snapshot. It contains the initial architecture audit and branch review, but must be advanced to the gpt-6 code foundation before it can serve as the consolidated working branch.

### Blocking engineering findings
1. The repository still exposes a live runner/broker construction path. Paper-only must be enforced at the execution and broker boundary, not inferred from one launcher.
2. The AI trader-intent API has not yet been proven to enforce the same complete Constitution/RuleBook checks as the main Core pipeline.
3. A dual-feed witness must never count one provider's response twice as independent corroboration. Missing independent evidence must fail closed for order approval.
4. Per-trade fee records and aggregate accounting need reconciliation; a hard-coded zero fee in a close record makes the trade ledger incomplete.
5. AI-on-duty time overlap is not proof that AI caused or influenced a trade. Attribution needs a decision/correlation ID, or the UI must label the metric as temporal overlap only.
6. Dashboard values must come from authoritative APIs/ledger events. Unknown data must remain unknown, not be replaced with demo/manual numbers or zero.
7. Existing test-count claims in branch notes are not a substitute for fresh CI runs on the exact candidate commit.
8. The repository's branch protection/ruleset state was reported disabled, and the available GitHub connection does not provide a verified way to change those policies. Exclusive edit permission for this branch is not configured.

## 3. Product and operating vision

BlackBird's target is a robust, independently auditable perpetual-USDT paper-trading system whose net performance is measured after all costs. The immediate objective is not to maximize trade frequency or claim returns; it is to prove that market data, decisions, execution simulation, risk controls, and accounting agree.

The core should be autonomous in its safe Paper domain: it must continue to observe public market data, evaluate deterministic rules, manage simulated positions, persist state, and recover without requiring an AI service. AI is an optional constrained co-pilot, never the source of truth for risk limits or broker authority.

### Four-server architecture
1. **BlackBird Core / BotKeep Cloud:** canonical constitution, deterministic strategy/rule engine, public market-data adapters, local state, PaperBroker, journal and recovery. No live trading in this phase.
2. **AI Harness:** analysis and typed, expiring proposals only. It may recommend or steer within hard constitutional limits in Paper mode; it has no exchange credentials and no direct broker access.
3. **Independent Inspector:** read-only, separately maintained audit ledger. Independently recomputes fills, fees, funding, slippage, realized/unrealized PnL, equity, exposure and drawdown from raw events; reports discrepancies without silently rewriting source data.
4. **Independent Risk Firewall / Order Gate:** separate pre-trade veto. Validates constitution version/hash, symbol, side, quantity/notional, stop/target, fee-adjusted edge, exposure, loss limits, data freshness, idempotency and kill-switch state. Missing, stale, inconsistent or unverifiable inputs mean reject. If the gate is unavailable, no new order is accepted.

### User control and safety
- STOP/kill switch remains immediate and always accessible.
- Increases to risk, leverage, trade frequency or loss limits; rule/mode/credential changes; and resume after a halt require a proposal, impact preview, cooling-off period, independent validation and explicit user confirmation.
- No one-step override of hard limits. No AI, dashboard or admin endpoint may bypass the constitution or order gate.
- Explain every block with a stable reason code and a safe next action.
- Live trading, live credentials, real orders and production deployment are out of scope unless the user later gives separate, explicit authorization.

## 4. Chosen starting point and why

Start by making `GPT-Advanced` the consolidated engineering branch, using `gpt-6/blackbird-continuation` as its code base. This avoids building further on the stale master-derived snapshot and preserves the strongest current Core/Constitution work.

Then selectively port reviewed components from `integration/live-paper-dashboard`. Do not merge that branch wholesale: it diverges, conflicts in shared files, and contains unresolved feed/accounting/attribution concerns. Preserve its production state and treat it as a read-only source for this integration.

## 5. Execution plan (ordered; do not skip gates)

### Phase 0 — Preserve continuity
- Keep this document and the branch audit in `GPT-Advanced`.
- Move the working branch onto the gpt-6 continuation tree while preserving the audit/roadmap documents and CI configuration.
- Record exact source and resulting commit SHAs.

### Phase 1 — Establish a trustworthy Paper boundary (P0)
- Trace every route from API intent to broker acceptance and position mutation.
- Enforce Paper-only at the broker/execution constructor and all entry points; reject live mode regardless of environment flags or UI.
- Ensure trader API and main Core both call the same Constitution/RuleBook validation path.
- Require stable cycle/intent IDs, idempotency and structured rejection codes.
- Ensure stale, mixed-source, unavailable or invalid market data blocks new entries; operational Paper mode must not fall back to synthetic prices.
- Make the independent price witness genuinely independent and fail closed when unavailable.

### Phase 2 — Make accounting independently reconcilable (P1)
- Define canonical raw events for intents, accepted/rejected orders, fills, fees, funding, position changes and balance/equity snapshots.
- Preserve actual per-trade fees and all execution costs; never write a zero placeholder when the cost is unknown.
- Build the Inspector as a read-only independent calculation path.
- Reconcile trade-level and account-level net PnL, equity, exposure and drawdown. Any unexplained discrepancy blocks performance claims.

### Phase 3 — Trustworthy observability and dashboard (P1/P2)
- Replace hand-entered/sample values with authoritative API-backed values.
- Render unavailable fields as unknown, with source and last-updated time.
- Use causal AI decision IDs for AI attribution; until implemented, label overlap metrics explicitly as temporal correlation, not AI-caused results.
- Retain and selectively port the mobile dashboard and useful presentation work after API contracts are stable.

### Phase 4 — Constitutional and operational hardening (P2)
- Make the constitution the runtime source of truth; detect hash/version/config drift and fail closed.
- Resolve or explicitly disable every clause currently marked unproven/not enforced.
- Add the independent Risk Firewall as a mandatory gate before PaperBroker acceptance.
- Add recovery, restart, duplicate-intent, stale-feed, provider-failure, kill-switch and accounting-discrepancy tests.

### Phase 5 — AI Harness and release evidence (P3)
- Accept typed, scoped, expiring proposals; Core validates them deterministically.
- AI may abstain or reduce risk, never increase hard limits or directly submit broker orders.
- Core must remain functional if AI Harness or Inspector is offline; new orders still require the Risk Firewall.
- Run tests and CI on the exact candidate SHA; attach test evidence, limitations and a reviewable diff.
- Prepare a Draft PR to master only after gates pass. Do not merge without the user's explicit approval.

## 6. Definition of done for this engineering stage

- All reachable execution paths are demonstrably Paper-only.
- No order can bypass Constitution/RuleBook or the independent Risk Firewall.
- Data freshness/source failures stop new entries.
- Dual-source confirmation is truly independent or explicitly unavailable.
- Per-trade and aggregate accounting reconcile, including every known fee/funding/slippage component.
- Dashboard numbers are API/ledger-derived and unknowns remain unknown.
- Tests and CI pass on the exact candidate commit; no unverified test-count claims.
- The production branch/deployment has not been changed.
- No live order, credential, or deployment action has occurred.
- A Draft PR and evidence report are ready for user review; merge remains a user decision.

## 7. Explicit non-claims and constraints

- No claim that BlackBird is profitable, production-ready, or independently validated until evidence supports it.
- No claim that BotKeep is currently healthy or running a specific commit without a fresh read-only check.
- No assumption that the reported historical test totals still pass.
- No dependency on a single external AI provider for Core safety or basic operation.
- No direct change to `master`, no force-push, no production deployment and no live trading as part of this plan.

## 8. Session handoff checklist

At the start of the next session:
1. Read this file and `GPT_ADVANCED_AUDIT.md`.
2. Verify the current `GPT-Advanced` HEAD and compare it with `gpt-6/blackbird-continuation`.
3. Confirm that the gpt-6 tree is the code base and that audit/vision files remain present.
4. Continue Phase 1 from the execution boundary outward; do not start with cosmetic dashboard changes.
5. Record every change, test command, result, commit SHA and unresolved risk here or in a linked dated report.

---
This document is a decision record and work plan, not proof that any implementation or runtime verification has already been completed.


## 9. Progress log — 2026-12-19 (re-entry session)

### Completed in this session
- Created this `VISION` decision record before further source changes.
- Rebased the working branch's tree onto the exact `gpt-6/blackbird-continuation` code snapshot (`6129ec7323a55961ddf07795a38d0e20d40fa493`) while preserving the audit, branch review and CI workflow documents.
- Current implementation branch: `GPT-Advanced`; the initial consolidation commit was `691c858103e3a8dcbe44dc59b9a196e92a9ee491`.
- Fixed the independent-witness fail-open path:
  - `AutoFeed.dual()` now raises when fewer than two providers return quotes instead of duplicating one quote.
  - `CoreGamma.review()` now marks witness errors as a veto, not an approval.
  - Added `tests/test_independent_witness_safety.py` for one-provider rejection, two-provider success, and Gamma veto behavior.
- Relevant source commits: `957f5d3b6db9d29a833a799f9abcacf2ad0c8699`, `07132f37f338a925b1308f610f40b7921178128d`, `eb14909ea0084abc2d67b265d433969d45afb8d6`.

### Verification evidence
- GitHub Actions workflow `GPT-Advanced Baseline`, run #7, tested exact HEAD `eb14909ea0084abc2d67b265d433969d45afb8d6`.
- Compile step: success.
- Full `python -m unittest discover -s tests -v` step: success.
- Run URL: https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50535651325
- This is CI evidence for that exact commit only. It does not establish BotKeep runtime health, external feed reachability, production behavior or profitability.

### Still open — do not mark complete
- Enforce Constitution/RuleBook equivalently on the trader-intent API path.
- Enforce the paper-only boundary at every reachable broker/execution constructor; `run_live.py` and `make_broker()` still expose a live configuration path in the inspected source.
- Correct the trader API's `ClosedTrade.fee=0.0` and reconcile entry fee, exit fee and net realized PnL without silently treating unknown historical fees as zero.
- Review all close paths and the canonical ledger so fees/funding/slippage are consistent across trader API, Core and Inspector.
- Replace time-overlap AI attribution with causal decision IDs (or relabel it as temporal overlap).
- Inspect and selectively port integration-branch code only after checking source independence, accounting and shared-file conflicts.
- Run a fresh full CI after each subsequent code change; do not infer test status from this earlier run.

### Next action
Continue Phase 1 with the highest-risk execution boundaries: trace the trader API and Core broker construction paths, design shared Constitution validation, and add tests proving that invalid constitution state or a non-paper broker configuration cannot reach order acceptance. Do not start dashboard polish until these gates are addressed.


### Additional P0 hardening — execution boundary
- `LiveConfig.validate()` now rejects any mode other than `paper` and rejects `bybit`/`binance` broker selections.
- `make_broker()` now rejects non-paper mode and explicit live exchange brokers before selecting any implementation.
- Direct construction of `BybitBroker` and `BinanceBroker` is blocked in their shared REST broker base constructor; this prevents bypassing the factory.
- `run_live.py` accepts only `--mode paper` and only Paper broker choices.
- Added `tests/test_paper_only_boundary.py` for live-mode rejection, live-broker rejection even when mode says Paper, direct-constructor blocking, and valid Paper/auto broker behavior.
- Latest code/test commit: `b80e27c2e0fae006b3cbf276380286a60e6b9646`.
- GitHub Actions run #14 on that exact SHA: compile step and full unit-test step succeeded; job conclusion: success.
- Run URL: https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50535863963

### Remaining P0/P1 work
- Trader API still has not been shown to pass the same ConstitutionEngine/RuleBook checks as CoreAlpha. Do not treat its existing per-field/risk checks as equivalent constitutional validation.
- Trader API close records still write `fee=0.0`; entry and exit fee attribution and net realized PnL require a coordinated ledger fix.
- Do not infer the repository is universally safe solely from the current gates: inspect any alternative execution adapters, direct broker references, plugins, and runtime entry points before considering the Paper-only invariant complete.


---

## اجرای ادامه‌دار — وضعیت تا 2026-12-20

این به‌روزرسانی، وضعیت موارد باز قبلی را در مواردی که صریحاً حل‌شده‌اند جایگزین می‌کند. تمام تغییرات فقط روی شاخه `GPT-Advanced` انجام شده‌اند.

### تکمیل‌شده

- Trader API اکنون باید همان Proposal صادرشده از Core را با Constitution version/fingerprint، strategy، risk overlay، تازگی داده و تأییدهای تازهٔ Beta/Gamma تطبیق دهد.
- CoreAlpha و Trader API از قفل اجرایی مشترک استفاده می‌کنند؛ قبل از سفارش، Broker و Tracker را از دیسک تازه‌خوانی و تطبیق می‌کنند.
- هر Proposal ID فقط یک بار قابل اجراست. اختلاف بین وضعیت پوزیشن Broker و Tracker موجب توقف می‌شود.
- کارمزد ورود و خروج در PnL خالص لحاظ می‌شود؛ Maker/Taker خروج متناسب با نوع خروج انتخاب می‌شود.
- Funding نامعلوم صفر فرض نمی‌شود. عبور از مرز تسویهٔ ۸ساعته بدون نرخ معتبر، حسابداری معامله را ناقص و ورود جدید را متوقف می‌کند.
- خرابی فایل‌های Broker، Store، Idempotency یا Journal دیگر موجب reset خاموش یا نادیده‌گرفتن داده نمی‌شود.
- دفتر معاملات JSONL با Journal زنجیره‌هش‌شده تطبیق داده می‌شود و تغییر ناسازگار، ورود جدید را مسدود می‌کند.
- IndependentInspector فقط‌خواندنی برای تطبیق مستقل PnL، Fee، Funding، موجودی، شمارنده‌ها و وضعیت پوزیشن اضافه شده و پیش از ورود جدید اجرا می‌شود.
- فرمان بررسی دستی در Termux:
  `python -m blackbird.live.inspector`
  در صورت بازبودن پوزیشن، قیمت تازه را نیز بده:
  `python -m blackbird.live.inspector --mark PRICE`

### شواهد تست

- commit کد تأییدشده: `3d362f9bbe8f95201b3efde65607b28c6cd7aaec`
- GitHub Actions: https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50543787523
- نتیجه روی همان SHA: کامپایل موفق و **۲۵۱ تست موفق**.
- این نتیجه فقط CI مخزن را ثابت می‌کند؛ نه سلامت BotKeep، دسترسی واقعی به بازار، دقت Funding، کیفیت Fill یا سوددهی را.

### اولویت‌های باقی‌مانده

1. اتصال Funding واقعی از منبع معتبر صرافی؛ تا آن زمان پوزیشن عبورکننده از تسویه، ناقص و متوقف می‌ماند.
2. تبدیل Inspector از گیت داخل فرایند به سرویس مستقل و فقط‌خواندنی.
3. ساخت Risk Firewall / Order Gate مستقل با اختیار veto و fail-closed.
4. طراحی حسابداری پرتفوی چندنمادی؛ PaperBroker فعلی برای فعال‌سازی هم‌زمان شش نماد اثبات نشده است.
5. ساخت AI Harness رویدادمحور بدون دسترسی مستقیم به Broker؛ ابتدا باید در برابر baseline بدون AI آزموده شود.
6. آزمون استراتژی‌ها با Spread، Slippage، Funding و Fee واقعی؛ هنوز هیچ ادعای سوددهی مستند نیست.
7. Branch protection هنوز فعال نیست. `master` و شاخهٔ production دست‌نخورده بمانند و هیچ merge بدون اجازهٔ صریح انجام نشود.


### Signal diagnostics — اضافه‌شده در 2026-12-20

برای جلوگیری از حدس‌زدن دربارهٔ علت کمبود معاملات، CoreAlpha اکنون شمارنده‌های واقعی رد سیگنال در ConstitutionEngine را در Journal زنجیره‌هش‌شده ثبت می‌کند. این تغییر هیچ پارامتر یا رفتار معاملاتی را تغییر نمی‌دهد.

فرمان گزارش ۴۸ساعته:

`python -m blackbird.live.signal_diagnostics --hours 48`

خروجی شامل تعداد ارزیابی‌ها، Proposalهای پذیرفته‌شده، نرخ تبدیل، علت‌های رد، تفکیک نماد/استراتژی و ساعت UTC است. اگر داده‌ای ثبت نشده باشد، `NO_DATA` گزارش می‌شود.

CI روی commit `405db7ef66a51b0ee2226dcd58a968061838c68c` موفق است: **۲۵۴ تست** و کامپایل کامل.  
https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50544469698

**گام بعدی اندازه‌گیری است، نه تغییر پارامترها:** موتور باید در Paper اجرا شود تا گزارش ۴۸ساعته مشخص کند کدام فیلتر واقعاً بیشترین سیگنال را حذف می‌کند.
