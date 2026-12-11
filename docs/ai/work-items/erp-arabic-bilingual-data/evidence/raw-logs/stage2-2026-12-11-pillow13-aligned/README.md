# Stage-2 current capture set — 2026-12-11 Pillow 13 / vendor-alignment rerun

This directory is a **new current** ten-envelope + `index.txt` capture set taken
after the shared bench vendor was aligned to the reviewed exact commit
`af44091716ed4e9be32720483a27d3f1937ad7fd` (Frappe `16.51.1` + the private
Pillow 13 pin).

It is separate from, and does not overwrite:

- `../stage2-2026-12-11/` — the immediately preceding real capture set, which
  recorded the shared vendor as `2871914b` and therefore validated only in the
  isolated pinned-vendor reference.
- `../stage2/` — the preserved historical 2026-09-29 evidence set.

## Why a rerun was needed

The preceding set's envelopes were real, but its environment notes and
`vendor-delta` state recorded the old shared vendor HEAD `2871914b`. After the
reviewed fast-forward to `af44091`, the same site checks were re-executed from
the active shared checkout so the current evidence is not merely a re-reading
of prior evidence. The rerun is also what proves the gate's vendor pin is now
satisfied by the shared tree.

## Provenance

- Vendor: `/home/mohamed/frappe-bench/apps/frappe`
  - `HEAD af44091716ed4e9be32720483a27d3f1937ad7fd`
  - tree `231f1d8b87171dfc6fcedb1ae320195953539c34`
  - parent / pre-alignment HEAD `2871914b69b6e14a4b023d9b7cc52dc3e269cc1b`
  - exact diff: `pyproject.toml`, `Pillow~=12.3.0` → `Pillow~=13.0.0`
  - `pyproject.toml` SHA-256 `f6e1150561bb927de87d0581a88623c160802ac61e1b8026c291885f93ef188b`
- Candidate: `/home/mohamed/frappe-bench/apps/construction`, branch `develop`,
  candidate commit `826d92ab56ee20cee9578c7da15b1556a30c1709` (the reviewed
  IPC 3A/3B/3C candidate). The original capture ran on the same working-tree
  bytes at parent `e83e3d5fd460c35611932eb9b7d75a5aeec67b3c`; the index was
  re-assembled with the governed assembler over the same real captures after
  the owner-authorized local commit, so its `CANDIDATE_HEAD` binds the
  committed candidate without changing any envelope's real capture content.
- Contract: `stage2-current-contract/2026-12-11-ipc3c`
  (`catalog=2738 files=470 wrapped=2482 json_labels=89 missing=0`).
- Authorized site: `v16.localhost` (non-production test only).
- Runtime: Python 3.14.5, Pillow **13.0.0**, Frappe 16.51.1, ERPNext 16.50.0,
  Construction 0.0.5.

## Commands executed for this capture set

All commands below ran in `/home/mohamed/frappe-bench/apps/construction` unless a
different directory is shown.

```bash
# Vendor audit (also proves the compiled vendor pin now matches the shared tree)
python3 scripts/check_localization_gates.py --audit-vendor-coverage

# Full source scan (bootstrap capture; the verification run below never passes this flag)
STAGE2_EVIDENCE_BOOTSTRAP=1 python3 scripts/check_localization_gates.py --skip-evidence

# Scoped gate
python3 scripts/check_localization_gates.py --files \
  construction/www/login.html \
  construction/workspace/construction/construction.json \
  construction/config/workspace_sidebar_items.json \
  construction/templates/generic_export_list_pdf.html

# Lints + diff check
python3 scripts/lint_scope_metadata.py && \
python3 scripts/lint_translation_writes.py && git diff --check

# Standalone localization suite
python3 construction/tests/test_localization_gates.py

# Required site module set (11 modules, 283 tests)
bench --site v16.localhost run-tests --module <each module in
  construction/tests/tools/stage2_current_measurements.json module set>

# Dry-run release import
bench --site v16.localhost console
#   from construction.translation_service import import_released_overrides
#   r = import_released_overrides(dry_run=True)

# Freshness re-evaluation (read-only; see note below)
bench --site v16.localhost console
#   from construction.localization_freshness import collect
#   print(collect())

# Committed inventory manifest binding + live comparison
bench --site v16.localhost console < merkle_console.py

# Deployment check (idempotent catalog sync)
bench --site v16.localhost console
#   from construction.api.translation_tools import sync_translation_catalog
#   print(sync_translation_catalog(dry_run=False))

# Evidence assembly
STAGE2_EVIDENCE_CAPTURE_DIR=/tmp/opencode/ipc3c-vendor-align-20261211/captures \
  python3 construction/tests/tools/stage2_evidence_assemble.py \
    --site v16.localhost \
    --captures /tmp/opencode/ipc3c-vendor-align-20261211/captures \
    --out docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2-2026-12-11-pillow13-aligned

# Evidence-inclusive verification (the real gate; no weakened flag)
python3 scripts/check_localization_gates.py \
  --evidence-dir docs/ai/work-items/erp-arabic-bilingual-data/evidence/raw-logs/stage2-2026-12-11-pillow13-aligned \
  --expected-evidence-site v16.localhost
# -> checked={...} errors=0, exit 0
```

## Results

| Check | Result |
|---|---|
| Evidence-inclusive gate | `errors=0`, exit `0` |
| Vendor audit | `errors=0`, exit `0` |
| Standalone localization suite | `Ran 101 tests ... OK` |
| 11 required site modules | `283/283 OK`, exit `0` |
| Contract/source agreement | `8/8 OK` |
| Stage-2 CLI matrix | `10/10 OK` |
| Shallow-vendor regression | `6/6 OK` |
| Schema drift checker | exit `0` |
| Context checker (incl. 233 JS tests) | `ALL PASS`, exit `0` |
| Catalog coverage on `v16.localhost` | 2,738 PO keys, 0 missing, 0 `ct_po_translation` mismatches |
| Deployed construction catalog | 2,761 construction catalog rows; site Arabic catalog 20,013 rows |
| Deployment sync | `created=0 updated=0` (idempotent) |
| Health | `/` 200, `/login` 200, `/api/method/ping` 200 |
| Pillow imports | `frappe.utils.image`, WeasyPrint 68.0, pdfplumber 0.11.10 all import; PNG round-trip pixel exact |

## Freshness and inventory notes (important)

- **Freshness was re-evaluated, not re-recorded.** `collect()` returned
  `packaged_rows=4337`, `runtime_digest=73c52393…`, `critical_pass=true`,
  `has_drift=false`, and the same PO/CSV input hashes as the committed
  `freshness_evidence.json`. Because the substantive values are identical,
  re-persisting it would only change timestamps and would force an unrelated
  reviewed source-pin change. The committed artifact and its digest
  (`e303840cf174efb5f749e76ce9295255c82b762ea3bb850fe315af093b99e261`) are
  therefore preserved.
- **Inventory manifest binding vs. live DB.** `merkle.txt` binds the committed
  manifest (`MERKLE_ROOT 19e8307b…`, `MERKLE_ROWS 23460`), which is what the
  gate validates. The rerun also truthfully records `LIVE_MATCH: False`:
  the live Arabic catalog now has 27,041 rows with live root `66900a79…`.
  This is the expected pre-existing consequence of the preceding run's first
  authorized deployment: 23,460 manifest rows + 3,581 rows created by the
  committed `sync_translation_catalog(dry_run=False)` = 27,041. No manifest,
  pin or database baseline was rewritten by this rerun.

## Residual gaps (not claimed as closed)

1. **HEAD-based evidence round trip is now closed at the candidate commit.**
   The owner-authorized local candidate commit
   `826d92ab56ee20cee9578c7da15b1556a30c1709` contains the checker/manifest
   pins (`96f141a1…`) that the round-trip fixture clones. The governed
   assembler was rerun over these same real captures to bind this index to that
   commit, and the evidence-inclusive gate then passed with `errors=0` at the
   candidate HEAD (recorded as M1T). The round-trip test is run again against
   the committed HEAD in the tracking commit that records this set.
2. **`pip check` metadata lag.** The venv's editable `frappe-16.51.1.dist-info`
   and `construction-0.0.5.dist-info` still advertise the pre-alignment
   `Pillow~=12.3.0` even though the live source pins and the installed runtime
   are Pillow 13.0.0. Refreshing those editable metadata installs was not
   required for the reviewed vendor pin and was deliberately not performed.
   `pip check` also retains the pre-existing `virtualenv` / `filelock` warning.
   Separately, the pre-existing editable `direct_url.json` for Frappe points at
   `/tmp/opencode/c1-bench/apps/frappe`; runtime imports correctly resolve to the
   shared tree via `c1_bench.pth` / `frappe.pth`, and
   `frappe.__file__` was verified as
   `/home/mohamed/frappe-bench/apps/frappe/frappe/__init__.py`.
3. **Live inventory vs. committed manifest** is described above and is a
   pre-existing deployment-order artifact, not a new data edit.

## Rollback path

```bash
# 1. Vendor: return to the recorded pre-alignment commit (tag still points there).
git -C /home/mohamed/frappe-bench/apps/frappe checkout --detach \
  2871914b69b6e14a4b023d9b7cc52dc3e269cc1b

# 2. Dependency: reinstall the saved pre-change wheel.
/home/mohamed/frappe-bench/env/bin/pip install --no-deps \
  /tmp/opencode/ipc3c-vendor-align-20261211/rollback/pillow-12.3.0-cp314-cp314-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl
# sha256 251bf95b67017e27b13d82f5b326234ca62d70f9cf4c2b9032de2358a3b12c7b

# 3. Restart the shared dev server and re-check health.
#    (stop the two recorded bench serve PIDs, then from /home/mohamed/frappe-bench:)
nohup setsid bench serve --port 8000 > /tmp/opencode/ipc3c-vendor-align-20261211/post/bench_serve.log 2>&1 &
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/
```

The pre-change backup ref is
`refs/backup/pre-pillow13-align-20261211` →
`2871914b69b6e14a4b023d9b7cc52dc3e269cc1b`; it is not needed for rollback
because tag `v16.51.1` already fixes that commit, but it records intent.

## Boundaries observed

- Owner-authorized local Construction candidate commit
  `826d92ab56ee20cee9578c7da15b1556a30c1709`; no push, PR or publication.
- No remote fetch/push of the private vendor commit; it was taken from the
  verified local reference at `/tmp/opencode/ipc3c-ref-bench/apps/frappe`.
- No edits to `apps/erpnext`; no edits to vendor source beyond the single
  reviewed `pyproject.toml` pin already present in `af44091`.
- No `bench migrate`, no schema change, no business-data edit, no IPC setting
  write, no site other than `v16.localhost`.
- Historical `../stage2/` and preceding `../stage2-2026-12-11/` sets are
  untouched.
