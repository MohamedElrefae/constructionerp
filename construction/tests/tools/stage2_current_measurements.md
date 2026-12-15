# Stage-2 evidence contract — CURRENT measurement record (2026-10-20; reconciled 2026-10-22)

**This is a CURRENT measurement record, not a historical one.** It is kept
separate from the historical evidence set under
`docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2`, which
is bound to its own root, its own HEAD and the 2026-09-29 expectation. That
historical set is **not** rewritten by this record.

- Machine-readable twin: `construction/tests/tools/stage2_current_measurements.json`
- Raw artifacts: `construction/tests/tools/measurements/2026-10-20-current/`
  (the 2026-10-20 measurement set) and
  `construction/tests/tools/measurements/2026-10-22-je-current/`
  (the 2026-10-22 reconciliation artefact, M1B)
- Reviewer: F44 Qualified Successor <successor@f44.invalid>
- Reviewed: 2026-10-20 (reconciled and re-reviewed 2026-10-22 — see the last
  section of this document)

## Environment of the measurements

| item | value |
|---|---|
| working directory | `/tmp/opencode/f44-bench/apps/construction` |
| root (checker `--root`) | `/tmp/opencode/f44-bench/apps/construction` |
| site | `v16-protocol.localhost` (db `_9dc78eb5bb385977`, apps frappe/erpnext/construction) |
| app source | `/tmp/opencode/protocol-roundtrip`, branch `codex/f44-protocol-roundtrip-20261019`, rsync-synced into the owned bench app copy |
| app HEAD sha | `73b49077c0395d370752bb1591a6536584a76566` |
| app tree sha | `e9cc7ec8f68039c04ad45b39b6f156a3ea23a6a1` |
| vendor HEAD frappe | `2871914b69b6e14a4b023d9b7cc52dc3e269cc1b` |
| vendor HEAD erpnext | `7474d9e786277383de1242ab882f16856d17a9c9` |
| python | `/home/mohamed/frappe-bench/env/bin/python` (CPython 3.14.5) |

`PYTHONPATH=/tmp/opencode/f44-bench/apps/construction` was exported for every
`bench` invocation so that `import construction` resolves to the app copy under
measurement and not to the shared checkout.

## Commands and raw results

| id | command (run from the working directory above) | exit | result |
|---|---|---|---|
| M1 | `STAGE2_EVIDENCE_BOOTSTRAP=1 python scripts/check_localization_gates.py --root=/tmp/opencode/f44-bench/apps/construction --skip-evidence` | 0 | `catalog=1052 files=328 wrapped=861 json_labels=77 missing=0 csv_rows=4337 errors=0` |
| M2 | `python construction/tests/test_localization_gates.py -v` | 0 | `Ran 101 tests` / `OK` |
| M3 | `bench --site v16-protocol.localhost console` → `construction.translation_service.import_released_overrides(dry_run=True)` | 0 | `total=4337 created=0 updated=0 skipped=4337 drift=0` |
| M4 | `python construction/tests/tools/stage2_measure_extract_counts.py <root>` | 0 | independent AST extraction, aggregate 283 |
| M5 | `bench --site v16-protocol.localhost run-tests --app construction --module <module>` for **every** module of the required set | 0 (all 11) | 13, 6, 5, 3, 8, 101, 38, 53, 6, 14, 36 → aggregate 283, all `OK` |

Raw stdout/stderr of every command is stored verbatim under
`construction/tests/tools/measurements/2026-10-20-current/`; the sha256 of each
artifact is recorded in `stage2_current_measurements.json`.

## The frozen contract these measurements produced (as frozen on 2026-10-20)

`stage2-current-contract/2026-10-20` in `scripts/check_localization_gates.py`
— **superseded on 2026-10-22 for the extract file count only**; the contract
that is frozen today is `stage2-current-contract/2026-10-22` (see the last
section). The 2026-10-20 values below are kept verbatim as history and are
preserved machine-readably under `previous_frozen_contract_kept_as_history`:

- gate: `catalog=1052 files=328 wrapped=861 json_labels=77 missing=0`
- modules: `13, 6, 5, 3, 8, 101, 38, 53, 6, 14, 36` (aggregate 283)
- dry run: `total=4337 created=0 updated=0 skipped=4337 drift=0`
- source pins (content digests of the measured sources — a drifted pin is
  refused with `evidence-contract-source-drift`):
  - `construction/locale/ar.po` → `8b065ad4ae18b59421a24f230ce2069e94103a1b6f8249c87b06464fcb015c0b`
  - `construction/data/translations/approved_ar_overrides.csv` → `845ab43ea0bef6d7db9f3875b8ceadafa0c923934c69607e6d6ceda715262318`
  - `construction/data/localization/localization_manifest.json` → `816ccc57fb233a5ad95ea391c43bafba34809a5bc894cfe8a5cc3fe29d10b85e`
  - `construction/data/localization/vendor_catalog_baseline.json` → `8407099579b8f99a1ed04258ae2df70021d2c4205aad149c8d43dffec531fd69`
  - `construction/data/localization/stage2_inventory_manifest.json` → `7e639ec8182f14aaa7f1c23a71519100f789c6ec05d20d83cbe4d4335e051d60`

Follow-up (2026-10-21, P13-CI-003): the `vendor_catalog_baseline.json` pin followed the reviewed scoped one-field
`apps.frappe.commit` re-record (2871914b → af4409) in that same file. No measured count changed; the vendor
catalog bytes the counts were measured from are identical (only the recorded commit identity moved), so the
2026-10-20 measurements stand and only this content digest was re-recorded.

M4 is an **independent** cross-check: it counts the test methods the loader
would collect straight from the source, without reading the evidence and
without reading the contract constants, and it agrees with the executed M5
counts module by module.

## The historical expectation is kept separately

`stage2-legacy-contract/2026-09-29` keeps the recorded 2026-09-29 values
verbatim (`817/265/667/29`, modules `… 92 … 11 …`, aggregate 271). It is
reachable only through the explicit `--evidence-contract=legacy` invocation
choice and is never overwritten by the current contract. The active contract is
always an explicit invocation choice; it is never inferred from the evidence
under validation.

## Independent verification addendum (2026-10-20, second reviewer)

A second reviewer re-executed the site-independent parts of this record
against HEAD `eca546d0c6a4031225ce10fb6ab6f70753c4065e` and re-verified the
committed artefacts. This addendum **adds** to the record above; it does not
replace it and it does not rewrite any of the measurements it cites.

| check | command (from `/tmp/opencode/f44-bench/apps/construction`) | exit | result |
|---|---|---|---|
| V1 | `STAGE2_EVIDENCE_BOOTSTRAP=1 python3 scripts/check_localization_gates.py --root=/tmp/opencode/f44-bench/apps/construction --skip-evidence` | 0 | identical to M1: `catalog=1052 files=328 wrapped=861 json_labels=77 missing=0 csv_rows=4337 errors=0` |
| V2 | `python3 construction/tests/test_localization_gates.py -v` | 0 | identical to M2: `Ran 101 tests` / `OK` |
| V3 | `python3 construction/tests/tools/stage2_measure_extract_counts.py .` | 0 | identical to M4: aggregate 283, no per-module drift against the frozen contract |
| V4 | sha256 of every artefact the JSON record cites | — | 15 artefacts checked, **0 mismatches** |
| V5 | `python3 construction/tests/tools/test_stage2_evidence_roundtrip.py -v` | 0 | 8 tests, `OK` |
| V6 | `python3 construction/tests/tools/test_stage2_evidence_cli_matrix.py -v` | 0 | 10 tests, `OK` |
| V7 | `STAGE2_PROTOCOL_CI=1` + pinned `frappe/public/js/frappe/form/script_manager.js` removed from the pinned vendor tree | 1 | the required run **FAILS** (it does not skip and does not report green) |
| V8 | `pre-commit run --all-files` (the gate the Linters CI job runs) | 0 | all hooks pass |

Three facts that this addendum adds and that the record above does not state:

0. **The branch as delivered was not lint-clean.** `pre-commit run --all-files`
   failed at the delivered HEAD: `ruff-format` rejected three delivered files
   (`scripts/check_localization_gates.py`,
   `construction/tests/tools/stage2_evidence_assemble.py`,
   `construction/tests/tools/stage2_measure_extract_counts.py`) and the `ruff`
   linter rejected one (`UP038` in `stage2_measure_extract_counts.py`). The
   Linters CI job runs exactly that gate, so those findings would have failed
   a required job. They are corrected in this addendum; the corrections are
   formatting/lint only and change no measured value — the source-scan counts
   (V1), the standalone count (V2) and the aggregate (V3) are unchanged by
   them.

1. **The frozen contract can now be proven against the live source.** The
   independent extractor (M4) was previously only a manual cross-check. It is
   now a required guard,
   `construction/tests/tools/test_stage2_contract_source_agreement.py`, which
   fails closed and names the module and both numbers when the frozen counts
   drift from the source. It also proves that the dated record still matches
   the contract constants, that the recorded artefact digests are intact, and
   that the historical expectation is preserved verbatim and is never compared
   against the live source. It runs in the required `stage2-evidence-protocol`
   CI job.

2. **A bench measurement can silently measure the wrong tree.** In the owned
   bench, `apps/frappe` and `apps/erpnext` are symlinks into the shared
   checkout, so Frappe's `get_bench_path()` resolves to
   `/home/mohamed/frappe-bench` and an unpinned
   `bench --site <site> run-tests` imports `construction` from the **shared**
   checkout instead of the owned app copy. The reviewer observed exactly that:
   an unpinned run reported `Ran 92 tests … FAILED (failures=3)` with the
   traceback pointing at `/home/mohamed/frappe-bench/apps/construction/…` and
   the legacy `catalog=817`. That is **not** a measurement of this candidate.
   The M5 measurements above were therefore taken with
   `PYTHONPATH=/tmp/opencode/f44-bench/apps/construction` exported, and every
   future bench measurement of this contract must do the same and must record
   the resolved app path.

**Not re-verified by the second reviewer:** M3 (the released-override dry run)
and M5 (the eleven site-backed module runs) could not be re-executed, because
the owned site `v16-protocol.localhost` and its database `_9dc78eb5bb385977`
were dropped from the owned bench while the review was in progress. The
committed M3/M5 artefacts are unchanged and their digests still verify
(V4); they were executed by the first reviewer at HEAD `73b49077…`, which
differs from the current HEAD only by the measurement artefacts and this
record — no file in the required module set, and no file the source scan
reads, changed between them. A fresh site-backed run against the final
qualified HEAD is still owed before the contract joins a qualification
candidate.

## Current-contract reconciliation (2026-10-22) — measurement M1B

**What changed and why.** The frozen CURRENT contract said the source scan
counts `extract.files=328`, but the reviewed JE candidate's actual source scan
reports `extract.files=329`. This is a **measured contract drift**, not a new
implementation: the reviewed JE project-preservation production patch added
exactly **one NEW production module**,
`construction/services/boq_journal_project.py`, and the source scan counts
every localizable file under `construction/`, so that single new `.py` file
adds exactly `1` to `extract.files` and to nothing else.

**The executed measurement (M1B).**

| item | value |
|---|---|
| command | `cd /tmp/f44-je-private-ci-preparation-20261022/apps/construction && GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py --ci-source-only` |
| root | `/tmp/f44-je-private-ci-preparation-20261022/apps/construction` |
| source HEAD | `a7686c518ce7be7d91758a0cc8854199e1304e45` |
| source tree | `5ebd6ba9a5b22a50c51efa0aa91a43cfc98a4960` |
| branch | `codex/customer-release-ci-je-project-20261022` (parentless, 2381 tracked files, clean) |
| exit | `0` |
| result | `catalog=1052 files=329 wrapped=861 json_labels=77 missing=0 csv_rows=4337 raw_text=7/0/2 errors=0` |
| raw artefact | `construction/tests/tools/measurements/2026-10-22-je-current/m1_source_scan.txt` |
| raw artefact sha256 | `8d9109845421d44ef8d87d60877c25f8448870b743ed4f35b5428902fa3a6d36` |

The raw artefact is a **byte-for-byte copy of the primary's own actual run**
(`qualified62-je-private-ci-parent/source-only-corrected.log`, same sha256). It
was not reconstructed from a hash and it is not the 2026-10-20 log relabelled —
that artefact (`6c63f583…`) is preserved unchanged at its own path and differs
in exactly one number (`files` 328 vs 329). The six `SKIP` lines in the raw
stdout are the checker's own **static markup/print-format classification** (a
markup/code blob excluded from the string gate); they are **not** skipped tests
and **not** a skipped gate.

The measurement is bound to the source HEAD it was taken at
(`a7686c51…`), **before** this metadata amendment. No binding to a commit that
does not exist yet is claimed.

**Cause, proven by ablation.** Removing *only*
`construction/services/boq_journal_project.py` from the candidate tree
reproduces `files=328` with `catalog=1052`, `csv_rows=4337`, `wrapped=861`,
`json_labels=77`, `missing=0`, `raw_text 7/0/2`, `errors=0` and exit `0`;
restoring it reproduces `files=329` with a byte-identical stdout. No other
file was added, removed or changed, and all five `CURRENT_SOURCE_PINS` still
match the live files on the candidate.

**The frozen contract today** — `stage2-current-contract/2026-10-22`:

- gate: `catalog=1052 files=329 wrapped=861 json_labels=77 missing=0`
- modules: `13, 6, 5, 3, 8, 101, 38, 53, 6, 14, 36` (aggregate 283) — **unchanged**
- dry run: `total=4337 created=0 updated=0 skipped=4337 drift=0` — **unchanged**
- source pins: **unchanged** (all five re-verified against the candidate)

**Minimum coherent delta.** Only the fields that had to move moved:

| field | 2026-10-20 | 2026-10-22 |
|---|---|---|
| `CURRENT_EXPECTED_GATE.files` | 328 | **329** |
| `CURRENT_CONTRACT_ID` | `stage2-current-contract/2026-10-20` | **`stage2-current-contract/2026-10-22`** |
| `CURRENT_EXPECTED_GATE.catalog / wrapped / json_labels / missing` | 1052 / 861 / 77 / 0 | unchanged |
| `CURRENT_EXPECTED_MODULES` (11 modules, aggregate 283) | — | unchanged |
| `CURRENT_SOURCE_PINS` (5 digests) | — | unchanged |
| `LEGACY_EXPECTED_GATE` / `LEGACY_EXPECTED_MODULES` / `LEGACY_CONTRACT_ID` / `LEGACY_SOURCE_PINS` | — | **untouched** |

The contract id had to carry the new review date, so the three sites that
name it were updated: `scripts/check_localization_gates.py`
(`CURRENT_CONTRACT_ID`), the JSON twin (`review.contract_id`,
`review.review_history`, `frozen_contract_from_these_measurements.contract_id`)
and this document. Every other consumer reads it **dynamically**
(`stage2_evidence_assemble.py` uses `CHECKER.CURRENT_CONTRACT_ID`;
`test_stage2_contract_source_agreement.py` uses `checker.CURRENT_CONTRACT_ID`),
so no dependent test or fixture needed to change. The legacy contract keeps
its own id, its own values and its explicit `--evidence-contract=legacy` path.

**Preserved, not rewritten.** The 2026-10-20 measurement record (M1–M5), all
of its raw artefacts and all of their digests are preserved unchanged; the
2026-10-20 frozen contract is preserved verbatim under
`previous_frozen_contract_kept_as_history`; the 2026-09-29 historical
expectation and its evidence set are untouched.

**Not re-executed and still owed.** M3 (the site-backed released-override dry
run) and M5 (the eleven site-backed required-module runs) were **not**
re-executed for this reconciliation and no current M3/M5 number was invented;
their committed artefacts and digests are unchanged and still verify. They
remain a fresh site-backed run owed against the final qualified HEAD. The
reconciliation did not change the module set, any module count, the aggregate,
the dry-run arithmetic or the pins, so those recorded values stand as recorded.

**Consequence for the unexecuted full gate.** The full site-aware evidence
gate (the `--skip-evidence` bootstrap capture plus the ten recorded envelopes)
has **not** been re-executed against this candidate. A future capture of
`full-gate.txt` must carry `extract.files=329` (superseded on 2026-11-22: the
current requirement is `341` — see the last section); a capture that carries
`328` or `329` is **refused** by the current contract
(`evidence-schema: full-gate.txt file count differs from contract`). The
historical 2026-09-29 envelope set is unaffected because it is validated
through the explicit legacy path. The unexecuted full gate therefore still
owes a fresh site-backed capture against the final qualified HEAD; this
reconciliation cannot and does not supply it.

This is a technical, measured contract correction for technical review. It is
**not** a release approval, **not** a native (site/bench) acceptance, **not** a
business acceptance and **not** an F44 closure.

---

## 2026-11-22 — re-measurement after the P1 scope merge (M1C)

The P1 execution-tree and scope-context merge added localizable strings and one
production module, and the Arabic catalog moved with it. The contract was
re-measured on the merged source and the seven strings the extraction reported
missing were added to `construction/locale/ar.po`; three dynamic
`frappe.throw(error.message)` sites were wrapped at construction.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-22` |
| gate | `catalog=1121 files=341 wrapped=914 json_labels=79 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-22-p1-current/m1_source_scan.txt` |
| environment | develop `5e6fe93`, working tree with the 2026-11-22 fixes uncommitted at measurement time |

The local scan reports one `vendor-delta` error because this bench's frappe HEAD
is `2871914`, not the pinned private vendor `af440917`. CI checks out the pinned
vendor and does not report it; the vendor check is independent of the counts
recorded here.

The 2026-10-22 block is preserved under
`previous_frozen_contract_kept_as_history` (now a list of both superseded
blocks). The 2026-09-29 historical expectation and its evidence set are
untouched.

**Review status: PENDING.** This is a builder re-measurement. No owner or tester
review of the new contract has occurred, and this record does not claim one. The
site-backed M3/M5 runs remain owed against the final qualified HEAD exactly as
stated above.

---

## 2026-11-24 — re-measurement after WBS P2 Slice 1 (M1D)

WBS P2 Slice 1 (`98fd5a3`) added execution-location mapping modules and 27
localized strings, which were added to `construction/locale/ar.po`, and wrapped
the inheritance warning directly at `frappe.msgprint`. Freshness evidence was
re-collected on `wbs-p1-lab.localhost` (`packaged_rows=4337`, `runtime_digest`
unchanged).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-24` |
| gate | `catalog=1148 files=345 wrapped=941 json_labels=79 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-24-p2s1-current/m1_source_scan.txt` |
| environment | develop `98fd5a3`, working tree with the 2026-11-24 P2 Slice 1 localization fixes |

The 2026-11-22 block is preserved verbatim under
`previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-11-24 — re-measurement after WBS P2 Slice 2 (M1E)

WBS P2 Slice 2 (on `develop` `a865bc4`) added `set_stage_execution_node`, A1
execution-lock guards across all 8 required BOQ transaction child types, and 6
localized strings to `construction/locale/ar.po`. Freshness evidence was
re-collected on `wbs-p1-lab.localhost` (`packaged_rows=4337`, `runtime_digest`
unchanged).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-24-p2s2` |
| gate | `catalog=1154 files=345 wrapped=947 json_labels=79 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-24-p2s2-current/m1_source_scan.txt` |
| environment | develop `a865bc4`, working tree with the 2026-11-24 WBS P2 Slice 2 changes |

The `stage2-current-contract/2026-11-24` (M1D) block is preserved verbatim under
`previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-11-24 — re-measurement after WBS P2 Slice 3 (M1F)

WBS P2 Slice 3 (on `develop` `cf42516`) added bilingual EN/AR form UX on
`BOQ Item` (`boq_item.js`) and `BOQ Item Stage` (`boq_item_stage.js`) with
read-only location banners, visible product rule, disabled-ancestor alerts,
new-Stage inheritance preview, authorized picker/clear dialogs, and accessible
audit history modals, plus 50 localized strings in `construction/locale/ar.po`.
Freshness evidence was re-collected on `wbs-p1-lab.localhost`
(`packaged_rows=4337`, `runtime_digest` unchanged).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-24-p2s3` |
| gate | `catalog=1204 files=345 wrapped=997 json_labels=79 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-24-p2s3-current/m1_source_scan.txt` |
| environment | develop `cf42516`, working tree with the 2026-11-24 WBS P2 Slice 3 changes |

The `stage2-current-contract/2026-11-24-p2s2` (M1E) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**


---

## 2026-11-25 — re-measurement after WBS P3 Slice 1 (M1G)

WBS P3 Slice 1 (on `develop` `e5ba52e`) added the pure Execution Coverage rules
(`execution_coverage_rules.py`), authorized read-only coverage & streaming
CSV/XLSX export service (`execution_coverage.py`), and read-only GET API
(`execution_coverage_api.py`), plus 70 localized strings in
`construction/locale/ar.po`. Freshness evidence was re-collected on the
disposable non-production lab `p3-lab.localhost` (`/tmp/p3-isolated.pmpttI/sites`,
private MariaDB + separate Redis restored from the archived non-production
`wbs-p1-lab` backup; catalog sync +153 rows, packaged override import verified
`4337/0/0/4337/0` preserving the genuine `2026-11-20` packaged release import
timestamp; `runtime_digest` unchanged; `v16.localhost` untouched).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-25-p3s1` |
| gate | `catalog=1274 files=348 wrapped=1068 json_labels=79 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-25-p3s1-current/m1_source_scan.txt` |
| environment | develop `e5ba52e`, working tree with the 2026-11-25 WBS P3 Slice 1 changes |

The `stage2-current-contract/2026-11-24-p2s3` (M1F) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**


---

## 2026-11-25 — re-measurement after WBS P3 Slice 2 (M1H)

Added WBS P3 Slice 2 bilingual EN/AR `execution-coverage` Frappe Page (with
selectable `BOQ Structure` subtree filter) and P1 `execution_breakdown.js`
**View Coverage** navigation (on `develop` `b76abbf`), adding 3 localizable
files, 1 UI JSON title, and 24 Arabic strings in `construction/locale/ar.po`.
Freshness evidence was re-collected on disposable non-production lab
`p3-lab.localhost` (`/tmp/p3-isolated.pmpttI/sites`; packaged override import
verified `4337/0/0/4337/0` preserving the genuine `2026-11-20` packaged release
import timestamp; `runtime_digest` unchanged; `v16.localhost` untouched).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-25-p3s2` |
| gate | `catalog=1298 files=351 wrapped=1094 json_labels=80 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-25-p3s2-current/m1_source_scan.txt` |
| environment | develop `b76abbf`, working tree with the 2026-11-25 WBS P3 Slice 2 changes |

The `stage2-current-contract/2026-11-25-p3s1` (M1G) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**


---

## 2026-11-25 — re-measurement after D-A1 Option 3 Strict Exclusivity (M1I)

Added Owner Decision D-A1 Option 3 strict exclusivity between `BOQ Item` and
`BOQ Item Stage` locations (`execution_mapping.py`, `boq_item_stage.py`,
`boq_item.js`, `patches.txt` on `develop` `83b2ed4`), adding 4 Arabic strings
in `construction/locale/ar.po` (zero new scanned source files). Freshness
evidence was re-collected on disposable non-production lab `p3-lab.localhost`
(`/tmp/p3-isolated.pmpttI/sites`; packaged override import verified
`4337/0/0/4337/0` preserving the genuine `2026-11-20` packaged release import
timestamp; `runtime_digest` unchanged).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-11-25-da1` |
| gate | `catalog=1302 files=351 wrapped=1098 json_labels=80 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-11-25-da1-current/m1_source_scan.txt` |
| environment | develop `83b2ed4`, working tree with the 2026-11-25 D-A1 Option 3 changes |

The `stage2-current-contract/2026-11-25-p3s2` (M1H) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-12-07 — re-measurement after Phase 2 IPC (M1K)

Phase 2 IPC (`develop` `a9ff3fa`, `0a9a299`, `2b31fed`, `b6ee161`) added Arabic
catalog entries and new scanned source / JSON-label files, so `ar.po` and
`localization_manifest.json` drifted from the `2026-12-02-phase1` pins and the
frozen counts could no longer be trusted. Re-measured with
`GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py --ci-source-only`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-07-phase2` |
| gate | `catalog=2071 files=419 wrapped=1826 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-12-07-phase2/source_scan.txt` |
| environment | local `develop` working tree; unpatched vendor (frappe `2871914b`), so the raw artifact records the expected `vendor-delta` line |

The `stage2-current-contract/2026-12-02-phase1` block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-12-10 — re-measurement after Slice 3A IPC Settlement / Payment Reconciliation (M1L)

Slice 3A added the shared settlement guard, advance-settlement evidence and
financial-account-profile DocTypes, plus 162 localized Arabic source strings in
`construction/locale/ar.po`. The approved CSV payload, vendor catalog baseline and
inventory manifest are unchanged. Re-measured with
`GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py --ci-source-only`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-07-phase2` |
| gate | `catalog=2233 files=428 wrapped=1984 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-12-10-slice3a/source_scan.txt` |
| environment | shared checkout `develop` working tree; unpatched vendor (frappe `2871914b`), so the raw artifact records the expected `vendor-delta` line |

The `stage2-current-contract/2026-12-07-phase2` (M1K) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-12-10 — Slice 3B localization completion (M1M)

Slice 3B added the deduction-cutover and negative-supply-carry user-facing
messages. The appended catalog block contained 183 empty `msgstr` entries,
including truncated fragments of adjacent Python literals, four stale fragments
and malformed rows copied from gate output. The completion pass replaced them
with the full runtime strings and genuine Arabic translations (157 entries),
added six pre-existing concatenated-literal messages surfaced by parser-based
inventory, filled three pre-existing active empties used by the Slice 3B UI,
removed the stale/malformed rows, and translated the remaining UI labels. Python extraction now parses source with `ast`, so implicit string
concatenation is compared as the runtime key rather than as its first fragment.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-07-phase2` |
| gate | `catalog=2414 files=445 wrapped=2165 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po` only |
| source pins unchanged | manifest (file unchanged), approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-12-10-slice3b/source_scan.txt` |
| remaining local errors | `manifest-stale`, `freshness-stale` (no authorized site collection performed; both artifacts retain their last real collection) and `vendor-delta` (unpatched local frappe `2871914b`) |

The `stage2-current-contract/2026-12-07-phase2` (M1L) block is preserved verbatim
under `previous_frozen_contract_kept_as_history`. **Review status: PENDING.**

---

## 2026-12-10 — Slice 3B principal-limit binding (M1N)

The closure adds nine Arabic messages for the versioned principal-limit
verification (legacy frozen-schedule mismatch, missing snapshot, signed-cap
bridge and the generic verification failure), and records the current source
scan. No historical evidence, contract root, HEAD binding or vendor pin was
rewritten.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-07-phase2` |
| gate | `catalog=2424 files=446 wrapped=2175 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins | not re-recorded in this slice (current-contract pins retain the prior review) |
| raw artifact | `construction/tests/tools/measurements/2026-12-10-slice3b-principal/source_scan.txt` (sha256 `64961538ccb7cc1fd7c12633f916996a8f75c95f23f7f09a0fec1fe3ec06b2b1`) |
| remaining local errors | `manifest-stale`, `freshness-stale` (the source changed; both artifacts retain their last real authorized-site collection) and `vendor-delta` (unpatched local frappe `2871914b`) |

**Review status: PENDING** (builder measurement only; no owner/tester review and no
`--update-baselines`).

---

## 2026-12-11 — IPC 3A/3B/3C localization closure (M1O)

The uncommitted IPC 3A/3B/3C candidate added the settlement, deduction,
held-fund and bank-guarantee source messages. `ar.po` and the localization
manifest were re-recorded from live bytes; the approved CSV, vendor baseline
and inventory manifest are unchanged. Re-measured with:

`GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py --ci-source-only`

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-11-ipc3c` |
| gate | `catalog=2738 files=470 wrapped=2482 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, vendor catalog baseline, inventory manifest |
| raw artifact | `construction/tests/tools/measurements/2026-12-11-ipc3c/source_scan.txt` |
| environment | shared checkout `develop` HEAD `e83e3d5` with the uncommitted IPC 3A/3B/3C working tree; shared frappe `2871914b`, erpnext `7474d9e7` |
| remaining local error | the expected `vendor-delta` only (shared frappe `2871914b` != pinned `af440917`); the isolated reference reconstructs the pinned vendor and exits 0 |

The active `v16.localhost` app catalog was deployed with the authorized
`sync_translation_catalog(dry_run=False)` path: the first committed run created
3581 catalog rows and updated 6590 (site catalog 16432 -> 20013 rows; packaged
rows 4337 unchanged), and the idempotent re-run recorded `created=0 updated=0`.
The historical `stage2` evidence set is not rewritten; the current capture set is
stored separately under
`docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2-2026-12-11`
and is validated with `--evidence-dir`.

**Catalog and key validation.** M1R records the deployed catalog
(`deployed_catalog.json`: 2738 PO keys, 0 missing, 0 `ct_po_translation`
mismatches, site `.mo` keys equal to a fresh `msgfmt`); M1S records
`msgfmt -c` exit 0, 1704 unique Python runtime keys with zero missing from the
construction catalog plus `vendor_covered.txt`, and zero governed placeholder
mismatches. The 588 empty singular entries are pre-existing catalog rows outside
the 3A–3C delta; the gate contract does not require every historical entry to be
translated.

**Evidence-inclusive gate.** The current capture set was assembled into
`docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2-2026-12-11`
and validated with `--evidence-dir ... --expected-evidence-site v16.localhost`.
The isolated pinned-vendor reference exits `0` (measurement M1Q); the shared
checkout exits `1` with only the documented `vendor-delta`. The historical
`raw-logs/stage2` set is untouched.

---

## 2026-12-11 — active pillow13-aligned evidence gate after the candidate commit (M1T)

The current capture set was rerun after the shared bench vendor was aligned to
the reviewed Frappe pin `af440917` (the private Pillow 13 divergence), so the
active shared-checkout gate no longer reports the prior `vendor-delta`. The
owner-authorized local candidate commit is
`826d92ab56ee20cee9578c7da15b1556a30c1709`; the governed assembler rebinds the
existing real captures to that commit without changing any envelope's captured
content.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-11-ipc3c` |
| gate | `catalog=2738 files=470 wrapped=2482 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2); `errors=0`, exit `0` |
| evidence set | `docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2-2026-12-11-pillow13-aligned` |
| candidate binding | `CANDIDATE_HEAD: 826d92ab56ee20cee9578c7da15b1556a30c1709`, `CANDIDATE_ROOT: /home/mohamed/frappe-bench/apps/construction` |
| vendor | frappe `af44091716ed4e9be32720483a27d3f1937ad7fd`, erpnext `7474d9e786277383de1242ab882f16856d17a9c9` |
| raw artifact | `construction/tests/tools/measurements/2026-12-11-ipc3c/active_full_gate_pillow13.txt` |

The preceding `../stage2-2026-12-11` set and the historical `../stage2` set are
left untouched. **Review status: PENDING** (builder measurement only; no
owner/tester review).

The `stage2-current-contract/2026-12-07-phase2` frozen block is preserved
verbatim under `previous_frozen_contract_kept_as_history`. **Review status:
PENDING** (builder measurement only; no owner/tester review).

---

## 2026-12-14 — re-measurement after FD-21 F1/F2 and the installed vendor profile (M1U/M1V)

The uncommitted FD-21 F1/F2 working tree added 256 Arabic catalog entries
(`ar.po`), 23 scanned source files and 197 wrapped strings, and added the
additive reviewed installed-vendor profile with its inventories and reviewed
deltas. `localization_manifest.json` and `freshness_evidence.json` were
re-recorded from the genuine `v16.localhost` collection on 2026-12-14;
`vendor_covered.txt` dropped the stale `Company` entry because the installed
vendor catalogs do not contain a bare `Company` msgid (construction `ar.po`
now covers it). The approved CSV, primary `vendor_catalog_baseline.json` and
`stage2_inventory_manifest.json` are byte-identical to the older generation
and were not repinned away from their historical values.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-14-fd21f2` |
| gate | `catalog=2994 files=493 wrapped=2679 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins added for current fail-closed inputs | `construction/data/translations/vendor_covered.txt`, `vendor_catalog_additional_profiles.json`, installed inventory and reviewed delta artifacts |
| source pins unchanged | approved CSV, primary vendor catalog baseline, inventory manifest |
| raw artifacts | `construction/tests/tools/measurements/2026-12-14-fd21f2/{source_scan_installed,source_scan_legacy,vendor_audit_installed,vendor_audit_legacy}.txt` |
| environment | shared checkout `develop` HEAD `947e8010` with the uncommitted FD-21 F1/F2 + vendor-compat working tree; installed vendor frappe `314dec45`, erpnext `316a03a7`; simulated legacy vendor frappe `af440917`, erpnext `7474d9e7` |

Both the installed-profile source gate (`GITHUB_ACTIONS=true python3
scripts/check_localization_gates.py --ci-source-only`) and the simulated
legacy-profile source gate (`--root=/tmp/opencode/fd21f2-followup-legacy-bench/apps/construction`)
returned `errors=0`; both vendor coverage audits returned `errors=0`.
Standalone `test_localization_gates.py` passed **101/101**, contract-source
agreement **8/8**, and the CLI matrix **10/10** (the CLI matrix fixture clones
the committed HEAD `947e8010`, so it validates the prior committed contract,
not uncommitted working-tree bytes; recorded as a HEAD-only limitation).
Full evidence-envelope regeneration was not supported on this uncommitted
candidate: the index must bind `CANDIDATE_HEAD` to git HEAD, and a real
`sync_translation_catalog(dry_run=False)` capture cannot truthfully record
`created=0 updated=0` because the site catalog has not been synchronised for
the new F2 strings. Historical evidence sets were preserved; no fabricated
evidence or weakening occurred. **Review status: PENDING** (builder
measurement only; no owner/tester review).


---

## 2026-12-15 — re-measurement after FD-21 F4 location IPC evidence (M1W)

The uncommitted FD-21 F4 working tree added 72 Arabic catalog entries for
location-evidence IPC messages and IPC Measurement Snapshot field labels.
`ar.po` and the manifest `construction_po_sha` were re-recorded from live
working-tree bytes; `freshness_evidence.json` was deliberately left untouched
because no authorized-site freshness collection was performed. The approved
CSV, primary vendor baseline, inventory manifest, `vendor_covered.txt` and the
additive installed vendor profile/inventories/reviewed deltas are unchanged.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-fd21f4` |
| gate | `catalog=3191 files=502 wrapped=2843 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, primary vendor catalog baseline, inventory manifest, `vendor_covered.txt`, additive installed vendor profile/inventories/reviewed deltas |
| raw artifacts | `construction/tests/tools/measurements/2026-12-15-fd21f4/{source_scan,vendor_audit}.txt` |
| environment | shared checkout `develop` HEAD `947e8010` with the uncommitted FD-21 F4 + prior F1–F3/vendor-compat working tree; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The source gate (`GITHUB_ACTIONS=true python3 scripts/check_localization_gates.py
--ci-source-only`) is complete (`missing=0`) and exits 1 only for the expected
pre-existing/site `freshness-stale`; the vendor coverage audit returned
`errors=0`. The superseded `stage2-current-contract/2026-12-14-fd21f2` frozen
block is preserved verbatim under `previous_frozen_contract_kept_as_history`.
Historical evidence sets were preserved; no fabricated evidence or site
freshness rewrite occurred. **Review status: PENDING** (builder measurement
only; no owner/tester review).

---

## 2026-12-15 — follow-up re-measurement for FD-21 F4 governance/locking and durable retention presence (M1X)

The uncommitted follow-up added 33 Arabic catalog entries for guarded
locking/error messages, whole-IPC permission surfaces and the durable
Progress Measurement Line retention presence field. `ar.po` and the manifest
`construction_po_sha` were re-recorded from live working-tree bytes;
`freshness_evidence.json` was left untouched (expected `freshness-stale`).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-fd21f4-followup` |
| gate | `catalog=3224 files=502 wrapped=2873 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, primary vendor catalog baseline, inventory manifest, `vendor_covered.txt`, additive installed vendor profile/inventories/reviewed deltas |
| raw artifacts | `construction/tests/tools/measurements/2026-12-15-fd21f4-followup/{source_scan,vendor_audit}.txt` |
| environment | shared checkout `develop` HEAD `947e8010` with the uncommitted FD-21 F4 follow-up + prior F1–F3/vendor-compat working tree; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The source gate is complete (`missing=0`) and exits 1 only for the expected
`freshness-stale`; the vendor coverage audit returned `errors=0`. The
superseded `stage2-current-contract/2026-12-15-fd21f4` frozen block is preserved
verbatim under `previous_frozen_contract_kept_as_history`. Historical evidence
sets and artifacts were preserved; no fabricated evidence or site freshness
rewrite occurred. **Review status: PENDING** (builder measurement only; no
owner/tester review).


---

## 2026-12-15 — re-measurement for FD-21 F5 scoped reporting, exports, quantity audit and legacy cutover (M1Y)

The uncommitted F5 working tree added 212 Arabic catalog entries for the
scoped location reporting/export/audit and read-only cutover tooling messages
and Desk UI labels, plus one production JS asset and one new cutover service
module. `ar.po` and the manifest `construction_po_sha` were re-recorded from
live working-tree bytes; `freshness_evidence.json` was left untouched (expected
`freshness-stale`).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-fd21f5` |
| gate | `catalog=3436 files=504 wrapped=3085 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, primary vendor catalog baseline, inventory manifest, `vendor_covered.txt`, additive installed vendor profile/inventories/reviewed deltas |
| raw artifacts | `construction/tests/tools/measurements/2026-12-15-fd21f5/{source_scan,vendor_audit}.txt` |
| environment | shared checkout `develop` HEAD `947e8010` with the uncommitted FD-21 F5 changes + prior F1–F4/vendor-compat working tree; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The source gate is complete (`missing=0`) and exits 1 only for the expected
`freshness-stale`; the vendor coverage audit returned `errors=0`. The
superseded `stage2-current-contract/2026-12-15-fd21f4-followup` frozen block is
preserved verbatim under `previous_frozen_contract_kept_as_history`. Historical
evidence sets and artifacts were preserved; no fabricated evidence or site
freshness rewrite occurred. **Review status: PENDING** (builder measurement
only; no owner/tester review).

---

## 2026-12-15 — follow-up re-measurement for FD-21 F5 review closure (M1Z)

The F5 review follow-up added 64 Arabic catalog entries for stored-evidence
cutover validation and streaming authenticated export messages. `ar.po` and
the manifest `construction_po_sha` were re-recorded from live working-tree
bytes; `freshness_evidence.json` was left untouched (expected `freshness-stale`).

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-fd21f5-followup` |
| gate | `catalog=3500 files=504 wrapped=3133 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| source pins re-recorded | `construction/locale/ar.po`, `construction/data/localization/localization_manifest.json` |
| source pins unchanged | approved CSV, primary vendor catalog baseline, inventory manifest, `vendor_covered.txt`, additive installed vendor profile/inventories/reviewed deltas |
| raw artifacts | `construction/tests/tools/measurements/2026-12-15-fd21f5-followup/{source_scan,vendor_audit}.txt` |
| environment | shared checkout `develop` HEAD `947e8010` with the uncommitted FD-21 F5 follow-up changes + prior F1–F4/vendor-compat working tree; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The source gate is complete (`missing=0`) and exits 1 only for the expected
`freshness-stale`; the vendor coverage audit returned `errors=0`. The
superseded `stage2-current-contract/2026-12-15-fd21f5` frozen block is
preserved verbatim under `previous_frozen_contract_kept_as_history`. Historical
evidence sets and artifacts were preserved; no fabricated evidence or site
freshness rewrite occurred. **Review status: PENDING** (builder measurement
only; no owner/tester review).

---

## 2026-12-15 — release-readiness evidence refresh: genuine read-only `v16.localhost` freshness collection (M2A)

A genuine read-only `construction.localization_freshness.collect()` run on
`v16.localhost` refreshed `construction/data/localization/freshness_evidence.json`
and only the freshness bindings in `localization_manifest.json`
(`freshness_sha`, `freshness_utc`, `recorded_utc`, `runtime_digest`,
`packaged_rows`, `critical`, `site`). The manifest source pin was re-recorded;
`ar.po`, the approved CSV, gate counts, module counts, dry-run, vendor catalog
baseline/profile pins and inventory manifest are unchanged. `--update-baselines`
was not used; no deployment, sync, import, migration or business-data write was
performed. Temporary bench Redis 13000/11000 was started for the collection and
shut down `nosave`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-release-readiness` |
| gate | `catalog=3500 files=504 wrapped=3133 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| freshness collection | site `v16.localhost`, `collected_utc=2026-12-15T14:49:52Z`, `critical_pass=true`, `has_drift=false`, `runtime_digest=73c523938c92644ee301225c163046eeaacc48c675dd97ad058d2db05ea22646`, `packaged_rows=4337` |
| source pin re-recorded | `construction/data/localization/localization_manifest.json` only |
| raw artifact | `construction/tests/tools/measurements/2026-12-15-release-readiness/localization-freshness-collect.json` |
| environment | shared checkout `develop` HEAD `947e8010` with uncommitted FD-21 F1–F5 + release-readiness fixes; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The superseded `stage2-current-contract/2026-12-15-fd21f5-followup` frozen block is
preserved verbatim under `previous_frozen_contract_kept_as_history`. Historical
evidence sets and artifacts were preserved. **Review status: PENDING** (builder
evidence refresh only; no owner/tester review claimed).


### Measurement M2B — Phase 1 localization & freshness refresh (2026-12-15T18:19:52Z)

Added the 6 missing Phase 1 Arabic strings (`correlated_mandate.py`, `scope_context_api.py`)
to `construction/locale/ar.po` and ran a genuine read-only
`construction.localization_freshness.collect()` against `v16.localhost`.
Temporary bench Redis `13000`/`11000` was started for collection and shut down `nosave`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-phase1-localization` |
| gate | `catalog=3506 files=518 wrapped=3142 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| freshness collection | site `v16.localhost`, `collected_utc=2026-12-15T18:19:21Z`, `critical_pass=true`, `has_drift=false`, `runtime_digest=73c523938c92644ee301225c163046eeaacc48c675dd97ad058d2db05ea22646`, `packaged_rows=4337` |
| source pins re-recorded | `construction/locale/ar.po` (`47c6a8bf2c14…`), `construction/data/localization/localization_manifest.json` (`55fdb5d5b6f8…`) |
| raw artifact | `construction/tests/tools/measurements/2026-12-15-phase1-localization/localization-freshness-collect.json` |
| environment | `develop` HEAD `0513ea75` with Phase 1 WP01/WP03/WP05 changes; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The superseded `stage2-current-contract/2026-12-15-release-readiness` frozen block is
preserved verbatim under `previous_frozen_contract_kept_as_history`. **Review status: PENDING**
(builder measurement only; no owner/tester review claimed).


### Measurement M2C — WP06 localization & freshness refresh (2026-12-15T21:12:08Z)

Added the 2 missing WP06 Arabic strings (`boq_link_queries.py`), wrapped 6 backend
permission throws (`bank_guarantee_api.py`, `held_fund_api.py`, `location_plan_api.py`),
and ran a genuine read-only `construction.localization_freshness.collect()` against
`v16.localhost`. Temporary bench Redis `13000`/`11000` was started for collection
and shut down `nosave`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-wp06-localization` |
| gate | `catalog=3508 files=519 wrapped=3144 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| freshness collection | site `v16.localhost`, `collected_utc=2026-12-15T21:12:08Z`, `critical_pass=true`, `has_drift=false`, `runtime_digest=73c523938c92644ee301225c163046eeaacc48c675dd97ad058d2db05ea22646`, `packaged_rows=4337` |
| source pins re-recorded | `construction/locale/ar.po` (`eaa7db7c78f7…`), `construction/data/localization/localization_manifest.json` (`9c95d7cae8a6…`) |
| raw artifact | `construction/tests/tools/measurements/2026-12-15-wp06-localization/localization-freshness-collect.json` |
| environment | WP06 route/scope changes on top of merged PR #13 (`develop` `c9b50a16`); installed vendor frappe `314dec45`, erpnext `316a03a7` |

The superseded `stage2-current-contract/2026-12-15-phase1-localization` frozen block is
preserved verbatim under `previous_frozen_contract_kept_as_history`. **Review status: PENDING**
(builder measurement only; no owner/tester review claimed).


### Measurement M2D — FD-11 owner decisions localization & freshness refresh (2026-12-15T22:02:32Z)

Added 17 Arabic strings (`ipc_bank_guarantee_service.py`, `ipc_calculation.py`) to
`construction/locale/ar.po` and ran a genuine read-only
`construction.localization_freshness.collect()` against `v16.localhost`.

| item | value |
|---|---|
| contract | `stage2-current-contract/2026-12-15-fd11-decisions` |
| gate | `catalog=3525 files=519 wrapped=3161 json_labels=89 missing=0` (csv_rows 4337, raw_text 7/0/2) |
| module set, module counts, aggregate, dry-run | unchanged (283; 4337/0/0/4337/0) |
| freshness collection | site `v16.localhost`, `collected_utc=2026-12-15T22:02:32Z`, `critical_pass=true`, `has_drift=false`, `runtime_digest=73c523938c92644ee301225c163046eeaacc48c675dd97ad058d2db05ea22646`, `packaged_rows=4337` |
| source pins re-recorded | `construction/locale/ar.po` (`3fbff5b80a4c…`), `construction/data/localization/localization_manifest.json` (`de40d5b3bb3b…`) |
| raw artifact | `construction/tests/tools/measurements/2026-12-15-fd11-decisions/localization-freshness-collect.json` |
| environment | `feat/fd11-owner-decisions-closure` off `develop` `47b3ba33`; installed vendor frappe `314dec45`, erpnext `316a03a7` |

The superseded frozen block is preserved verbatim under `previous_frozen_contract_kept_as_history`.
**Review status: PENDING** (builder measurement only; no owner/tester review claimed).
