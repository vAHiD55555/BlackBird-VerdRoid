# Test Report and Evidence Log

Status at handover: no fresh test run has been verified against current GitHub HEAD.

Historical notes only — re-run:
- An earlier project status described ~15,000 lines / 97 Python files and 116 tests passing; these figures belong to an older snapshot.
- The operational archive was previously summarized as 24 reports with engine_status=error, RuleBook uses=0 in reviewed records and a missing blackbird.security.governance module error. Later review noted an open position.
- A previous assistant claimed 34 targeted tests and successful compile for a patch ZIP; this is not proof for current HEAD or an integrated build.

For every new test run record exact commit SHA, environment/runtime versions, command, pass/fail count, traceback, network availability, and whether live public data, fixtures or mocks were used.

Minimum matrix:
1. Compile/import changed modules.
2. Provider adapters, symbol normalization and candle validation.
3. Timeout, rate-limit, malformed JSON and stale-data handling.
4. Fallback order and total-provider-failure handling.
5. No synthetic fallback in operational paper mode.
6. Stale/offline data blocks new paper entries.
7. Strategy invoked in paper cycle and decision trace persisted.
8. Paper fills and fee/slippage accounting.
9. No live/private exchange calls.
10. Dashboard route/assets/auth/mobile smoke tests.
11. Full existing test suite.
12. Build ZIP and verify archive contents.

Never mark a test passed unless executed and recorded.
