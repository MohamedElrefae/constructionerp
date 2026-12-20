# UI-13 — L3 prepare `IPC-001` via Desk, cutoff tie, snapshots, FD-20 weighted retention & Evidence-Only zero delta

**Status:** PASS

- **Acting user / role:** `cm_prep_e2e@example.com` (Contracts Manager, Projects User — Commercial preparer).
- **Pre-condition alignment:** seeded `Contract Commercial Profile CCP-BOQ-E2E-SA.deduction_mode` was `none`; set to `weighted` for FD-20 weighted progress retention verification (active profile unchanged otherwise).
- **Prepared via Desk:** BOQ Header `BOQ-E2E-SA` → `IPC → Prepare IPC Calculation` (period 2026-12-01 → 2026-12-20, cutoff 2026-12-20) → Draft `IPC` (sequence_no 1, `IPC-BOQ-E2E-SA-00140`).
- **Cutoff:** `cutoff_date = 2026-12-20`, `cutoff_end_timestamp = 2026-12-20 23:59:59.999999`, `site_timezone = Asia/Kolkata`, `observed_at = 2026-12-20 19:38:01.626123`; all snapshot PM IDs subset of accepted PMs on/before cutoff (`7` PM IDs).
- **Snapshots:** `measurement_snapshots` rows = `10`; includes Stage nodes (`Stage`), direct (`BOQ Item`) and location rows (`project_location` populated). Workbench API returned KPIs & 4 items.
- **FD-20 weighted retention (observed IPC item `progress_retention_pct`):**
  - Item 1: `5.0%` (expected 5.0)
  - Item 2: `10.0%` (expected 10.0)
  - Item 3: `13.045454545%` vs independent accepted-line weighted `13.0454545455%` (Σ 1435.0 / 110.0)
  - Item 4: `13.333333333%` vs independent `13.3333333333%` (Σ 200.0 / 15.0)
- **Evidence-Only 0 delta:** Item 1 accepted measured cumulative = `35.0` (only Stage 1 35.00); Evidence Only Stage 2 snapshot rows = `1` with cum accepted qty `0.00` and net value `0.00`.
- **Financial totals (Draft):** gross before deductions `177500.0`, progress deductions `19600.0`, cumulative net `157900.0`, period net certified `157900.0`, system net payable `157900.0`.
- **Workbench dialogs opened:** `Evidence` drill-down (`Measurement & PDF Evidence Drill-Down Close  BOQI-BOQ-E2E-SA-0002 — STG-1: 35 / STG-2: 0  STAGE / NODE	LOCATION / WBS	CUM ACCEPTED	PROGRESS `) and `Rate Bands` (`Rate Bands Valuation Breakdown Close  Whole Quantity (Retroactive)  FROM QTY	TO QTY	UNIT RATE 0	140	`).
- **Expected vs observed:** all expected checks true (`evidence.json`).
- **Console:** app errors = 0; raw entries = 33 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui13_prepare_dialog_en.png` — Desk Prepare IPC Calculation dialog
- `ui13_ipc001_workbench_en.png` — Draft IPC-001 Workbench
- `ui13_evidence_dialog_en.png` — Workbench Evidence drill-down
- `ui13_rate_bands_dialog_en.png` — Workbench Rate Bands dialog
- `evidence.json`, `console.log`, `record.md`
