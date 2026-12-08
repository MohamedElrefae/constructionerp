# Work Items Status Register

**Date:** 2026-12-07
**Scope:** every entry under `docs/ai/work-items/` (55 folders + 2 files)
**Method:** read-only review of each entry's `SCOPE.md` / `PLAN.md` / `REVIEW.md` / `IMPLEMENTATION.md` / `STATE.json` and its `evidence/` folder. No files were changed to build this register.

> **How to read this:** a status here is what the work-item records themselves say (or what their evidence supports when no status line exists, marked *inferred*). It is not a fresh release approval. Where records disagree with live source, live source wins.

---

## 1. Headline

| Status | Count |
|---|---|
| COMPLETE | 41 |
| RUNNING | 9 |
| REVIEW_PENDING | 2 |
| DEFERRED | 2 |
| BLOCKED | 1 |
| UNKNOWN (SCOPE only, no evidence) | 2 |
| **Total** | **57** |

**Almost finished (only verification, sign-off or commit left):** `vfc-gate-off-and-p0-fixes`, `production-cutover-runbook`, `production-migration-readiness`, `cutover-execution-rehearsal`, `owner-decision-scope-support`, `bilingual-company-phase1-population`.

---

## 2. Running / pending items and what remains

| Work item | Status | Remaining gate / next step | Evidence |
|---|---|---|---|
| `vfc-gate-off-and-p0-fixes` | RUNNING (almost finished) | Owner commit authorization only; `STATE.json` = `APPROVED_FOR_BUILD`, `FINAL_REVIEW.md` = `VERIFIED_FOR_RELEASE` | `STATE.json`, `FINAL_REVIEW.md`, `REVIEW.md`, `evidence/` |
| `production-cutover-runbook` | REVIEW_PENDING (almost finished) | Independent audit + local commit by Lead Verifier; production execution is **not** authorized | `SCOPE.md`, `PRODUCTION_CUTOVER_RUNBOOK.md`, `evidence/rehearsal-dry-run.log` |
| `production-migration-readiness` | REVIEW_PENDING (almost finished) | Fresh non-author review + owner approval; `production_mutation_authorized=false`; V1–V7/governance gates already pass | `SCOPE.md`, `evidence/READINESS_AUDIT.md`, `evidence/MANIFEST.json` |
| `cutover-execution-rehearsal` | RUNNING (almost finished) | Independent audit of staged evidence; working tree intentionally unstaged | `SCOPE.md`, `evidence/rehearsal-execution.log`, `evidence/smoke-tests.log` |
| `owner-decision-scope-support` | RUNNING (almost finished) | Owner PLAN approval + governed cycle (Architect → Reviewer → Builder → Verifier); Q4 finding_id enforcement deferred | `STATE.json`, `SPEC.md`, `evidence/schema-branch-validation.txt` |
| `bilingual-company-phase1-population` | RUNNING (almost finished) | `CLOSED_PENDING_COMMIT` — commit only | `SCOPE.md`, `evidence/owner-approval.md`, `evidence/MANIFEST.json` |
| `customer-release-gap-fixes` | RUNNING | Customer release **withheld**: G01–G09, G11, G13 open; G10/G12/G14/G15/G16 satisfied | `STATUS.md`, `VERIFICATION.md`, `PRIVATE_CI.md` |
| `dependency-security-remediation` | RUNNING | Partial; later PyJWT fixes still blocked by the pinned framework; pin set is not an upstream-supported release | `SCOPE.md`, `PRIVATE_VENDOR_PILLOW13_DIVERGENCE_2026-10-21.md` |
| `scope-context-portability` | RUNNING | Phase 3 checker pilot + ERP adoption; uncommitted amendment needs owner authorization | `IMPLEMENTATION.md`, `verification/phase2/README.md` |
| `next feature 07102026` | RUNNING | F28 in progress; install-behavior and deployment-export checks against the F02 target | work register in the folder |
| `wbs-execution-tree` | RUNNING | `PLAN.md` + scope only; next init → doctor → status → run in a worktree | `PLAN.md` |
| `WBS` | BLOCKED | Planning record only; gate G0 blocked, acceptance authority undesignated | `00_START_HERE.md`, `P00_G0_CLOSURE_DECISION_PACKET_2026-11-01.md` |
| `search-query-convention` | DEFERRED | Latent defect documented; kept dormant by owner decision | `SCOPE.md` |
| `construction-erp` | DEFERRED | Planning/design only; no code authorized | `planning/` |
| `bilingual-wave1-masters-phase1` | UNKNOWN | `SCOPE.md` only; no status or evidence recorded | — |
| `bilingual-wave1-masters-phase2` | UNKNOWN | `SCOPE.md` only; no status or evidence recorded | — |

---

## 3. Complete items (41)

`bilingual-adr-evidence-correction`* · `bilingual-adr-structural-findings` · `bilingual-asset-category-master` · `bilingual-asset-master` · `bilingual-boq-masters` · `bilingual-boq-p95-measurement` · `bilingual-boq-title-ar-wiring` · `bilingual-brand-master` · `bilingual-company-master` · `bilingual-department-master` · `bilingual-department-phase1-population` · `bilingual-desk-link-dispatch` · `bilingual-employee-master` · `bilingual-financial-reports` · `bilingual-financial-reports-expansion` · `bilingual-narrative-sanitizer` · `bilingual-payment-terms-template-master` · `bilingual-report-statements-allowlist` · `bilingual-task-master` · `bilingual-terms-conditions-master` · `bilingual-transaction-print-formats` (awaiting a named verification gate) · `bilingual-translation-catalog-sync` · `bilingual-uom-phase1-population` · `bilingual-uom-phase2c-catalog-closure` · `bilingual-uom-phase2-triage` · `bilingual-wave1-masters` · `bilingual-wave1-masters-population` · `bilingual-wave1-phase2-population` · `bilingual-wave2a-classification-masters` · `bilingual-wave2b-transactions` · `bilingual-wave2-group-masters-population` · `boq-commercial-integrity`* · `e2e-bilingual-commercial-uat`* · `engineering-startup-gates` · `erp-arabic-bilingual-data` · `multi-site-coordinated-cutover` · `narrative-unicode-policy` · `transactional-link-resolution`* · `workspace-desk-coverage-v2` · `bilingual-performance-sla.md` (file)

\* status inferred from evidence: no explicit status line, but the recorded verification (reconciler/matrix/manifest) supports completion.

---

## 4. Relationship to the IPC programme

The IPC programme is not one of the foldered work items; it is tracked in `docs/ai/work-items/construction-erp/planning/` (Phase 1 → Phase 2 plan) and the repo-level IPC documents.

**Current IPC position (from `PHASE2_IPC_PLAN.md` §26.2 and `SESSION_MEMORY.md`):** Slices 2A, 2B, 2C and 2D are accepted by the owner. The remaining gates are:

1. **`FD-11` real-data pilot replay** — needs two genuine consecutive signed certificates, measurement sheets and Finance records from one live contract. The New Mansoura villas certificate 14 is the preferred pilot.
2. **Closure Pack Q1–Q6** — **Owner-approved operationally (2026-12-07, `0f52ade`)** without waiting for external written signatures (Regime C 14% default + Regime B 5.04% on eligible pre-18-Jul-2025 contracts, Option-1 settlement-only bridge, `FD-06` locked `0` in Phase 2 with `is_return = 1` scheduled for Increment 4, current `FD-12` rule); final Regime B ETA XML tag choice is deferred until ETA integration.
3. **Step 2 global localization baseline closure** — **CI source gates verified green (2026-12-07)** (`ar.po=2071`, `files=419`, `wrapped=1826`, `missing=0`, `freshness-stale=0`, `manifest-stale=0`; local `vendor-delta` reflects private CI vendor pin `af440917`).

Everything else in the IPC lifecycle (opening baseline, certification, commercial approval, invoice bridge, register report, bilingual print, adjustments) has acceptance evidence, including 436 offline tests + 90 subtests (`tests_offline`), 29/29 live Slice 2D tests, `c8a2cf2` Desk Workflow buttons + Regime C default, and synthetic 6-surface browser acceptance on `v16.localhost`.

**Audit remediation & live pilot prep update (2026-12-08, `f9d05ef` / `8a3cbe9` / `bec86e1`):**
- Security & functional findings (`SEC-01`–`SEC-11`, `F-02`, `F-03`, `F-09`–`F-13`) from `docs/APP_AUDIT_AND_REVISION_REPORT_2026-12-07.md` were remediated at `f9d05ef` and live/CI-verified at `8a3cbe9` (CI run `47944771723` `success`; `v16.localhost` migrated cleanly with `enable_option_b_report_access_bypass = 0`, `11/11` live security/IPC modules = `166` tests OK). (`F-04` kept as-is by Owner decision; `F-01`/`F-15` already resolved at `0f52ade`/`968f261`.)
- BOQ/WBS S2 integrity & concurrency cluster (`BOQ-01`–`BOQ-06` in `docs/APP_AUDIT_AND_REVISION_REPORT_2026-12-07.md` §5.2) was remediated at `bec86e1` (`455 passed, 94 subtests passed` offline, `12/12` AI context checks + `232` JS tests, `19/19` SQL suppressions, `13/13` Semgrep ledger tests, CI source localization green `ar.po=2071`/`files=419`/`wrapped=1826`/`missing=0`, and `14/14` live `v16.localhost` BOQ/VO/Stage/IPC modules = `168` tests OK).
- Live `v16.localhost` `FD-11` pre-flight audit & preparation kit (`docs/ai/work-items/construction-erp/planning/FD11_PILOT_REPLAY_PREPARATION_KIT.md`) verified DB indexes, bilingual prints, and clean dormant settings, while flagging 5 live site master-data/SoD/tax gaps (`0` employer `Customer`s, `0` real pilot `Project`s, `0` `Original Lock` baselines, `0` enabled `QS Engineer`/`Contracts Manager` users, and placeholder `10% GST` `Egypt Tax - E`) plus the 14 missing external exhibits needed from Commercial/Finance.
- **Remaining open items:** BOQ S3 backlog (`BOQ-07`–`BOQ-20`), **`FD-11`** real-data pilot replay (awaiting genuine signed certificates & exhibits), and Increment 4 `FD-06` Credit Notes (`is_return = 1`) / final Regime B ETA XML tag choice.

---

## 5. Housekeeping observations

- `docs/wbs_stages_user_guide.md`, `docs/ai/work-items/wbs_stages_user_guide.md` and `docs/ai/work-items/WBS/wbs_stages_user_guide.md` are three byte-identical copies (SHA-256 prefix `5ff3056d173e`). Keep one canonical copy to avoid drift.
- `docs/PHASE2_IPC_USER_GUIDE.md` was added at `a0f96a2` and is now indexed in `docs/DOCUMENTATION_INDEX.md` (with `USER_GUIDE.md` v1.5 cross-linking it).
- `bilingual-wave1-masters-phase1` and `-phase2` contain only `SCOPE.md`; either close them with evidence or mark them superseded.
