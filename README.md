# Lotus Intelligence — research, working memory and pursuit intelligence

Designed and built in 2026 to deliver personalised procurement intelligence at scale. The architecture separates deterministic evidence handling from the work language models are good at: discovering, interpreting and connecting information.

Instead of passing growing piles of research documents to a model, Lotus compiles operation-specific views over canonical research state. Model proposals are validated against the evidence visible to the worker before they can become shared knowledge or influence a pursuit decision.

## Inspect the architecture

| Component | Engineering problem |
|---|---|
| [Working-memory compiler](orgs/tender/scripts/active_board_compiler_v2.py) | Compile distinct views for different reasoning tasks, with validated representation plans and receipts. |
| [Context compiler](orgs/tender/scripts/active_board_stage_c_context_compiler.py) | Preserve explicit context coverage, expandable handles, exclusions and overflow. |
| [Thesis admission](orgs/tender/scripts/active_board_stage_c_thesis_admission.py) and [thesis compiler](orgs/tender/scripts/active_board_stage_c_thesis_compiler.py) | Turn questions into reproducible evidence tests and controlled state transitions. |
| [Bounded reasoning runtime](orgs/tender/scripts/active_board_reasoning_runtime.py) | Ask a specific operation-level question and validate references against what was visible. |
| [Evidence ledger](orgs/tender/scripts/active_board_fit_evidence_ledger.py) | Build immutable facts separately from fit judgements. |
| [Pursuit case](orgs/tender/scripts/active_board_pursuit.py) | Combine accepted buyer and supplier knowledge into a personalised route to compete, without rewriting the underlying findings. |

## Verify offline

Use Python 3.13. The included seven suites test evidence, operation contracts, reasoning proposals, pursuit cases and state transitions. No API credentials, database or research records are required for these tests.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python verify_offline.py
```

**Verification:** 89 tests passed on 18 December 2026 in a fresh Python 3.13 environment installed using the included requirements. The test runner blocks ordinary Python socket connections.

This is a **selected engineering source release**, not the complete deployed system. The original source includes ingestion and operational orchestration that is not reproduced here. Two additional historical suites depend on research fixtures excluded from this export. The source is not a turnkey commercial product.

Original project: May–August 2026; source revision 1055acd8d66ede640c9033a83018935d4e98f8ce. Exported 18 December 2026. Source paths retained; address-shaped examples redacted and portable test instructions added. Research data, logs, contact records, production configuration and live credentials are excluded. The code is available for inspection; no new software license is asserted.
