# Current State
Updated: 2026-12-14.

## Repository and deployment
- Repository: https://github.com/vAHiD55555/BlackBird-VerdRoid
- Branch discussed: master. Fetch current HEAD before edits; an earlier inspection referenced commit prefix 27d5a67, which must not be assumed to remain HEAD.
- User says deployed app is https://bb3-19341.wasmer.app/dashboard.
- Do not assume Wasmer is running current GitHub HEAD.

## User requirements
- Replace the app's current dashboard with the dashboard design supplied in BlackBird.zip.
- Preserve the stone background, effects, WebM animation, poster and logo assets.
- Correct intro: logo starts at viewport center, shrinks and moves to upper-left; brand text appears to its right; other scene elements reveal during movement. Approx. 6 seconds total.
- Enable real public market-data ingestion for paper trading.
- Strictly paper-only; no live orders.
- Diagnose stalled/no-trade behavior using evidence, not by indiscriminately loosening risk filters.
- Deliver one integrated, tested ZIP suitable for deployment.

## Supplied files in previous conversation
1. BlackBird-VerdRoid-master.zip: source snapshot, previously considered older than GitHub.
2. BlackBird.zip: dashboard package. Previously identified: BlackBird_Mobile_Dashboard.html, blackbird_stone_bg.jpg, blackbird_anim.webm, blackbird_anim_poster.jpg, blackbird_mark.png, blackbird_logo.jpg, NEWS_API_CONTRACT.md.
3. archive-2026-12-14T000109Z.tar.gz: operational archive previously summarized as 24 JSON reports.
These uploads may not be available in a new chat/runtime. If absent, ask user to re-upload. Do not claim access based on filenames or this note.

## Historical observations — re-verify against current source/raw reports
- Previous review described Google Identity Services popup sign-in; current flow appeared to require GOOGLE_CLIENT_ID, not a Client Secret.
- Reports were previously described as showing engine_status=error, zero RuleBook uses in reviewed reports, and a missing blackbird.security.governance module error.
- A later review noted at least one open position in the report set. Do not claim zero trading activity.
- A prior review suggested feed infrastructure existed but synthetic data remained in or near a dashboard/default path. Verify actual wiring.

## Cautions
Do not assume feed reachability, current deployment version, strategy activation, or test results without running checks. Never commit secrets.
