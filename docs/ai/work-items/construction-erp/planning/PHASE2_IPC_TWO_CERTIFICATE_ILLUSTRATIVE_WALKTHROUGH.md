# Phase 2 IPC — Two-Certificate Illustrative Walkthrough
## IPC-001 → IPC-002 (illustrative certificate labels 13 and 14)

**Status:** Owner-confirmed, locked numeric reference for the illustrative two-certificate replay. Planning and solution design only — no production code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, pull requests, or site changes are authorized by this document.

**Prepared:** 6 December 2026  
**Controlling blueprint:** `PHASE2_IPC_PLAN.md`  
**Purpose:** Provide a complete, self-consistent numeric walkthrough of the full L2→L3→L4 flow across two consecutive certificates, covering staged and un-staged items, two BOQ Headers (SA, TA), cap behavior, deduction_mode transition (none → weighted), and the VAT add-then-withhold bridge — so the AI agent has an exact reference pattern to implement and validate.

These certificate numbers label a synthetic sequence starting from zero. FD-11 is **Deferred — awaiting real contract data** for the Slice 2D pilot replay. The available Waqf Bahri certificate 13 belongs to another project. An actual mid-contract replay would open with the signed preceding balances. All rates, caps, advances and policy dates below are illustrative.

**Owner-approved expected results (EGP)**

| Amount | IPC-001 | IPC-002 |
|---|---:|---:|
| Cumulative net certified work | 85,500.00 | 131,125.00 |
| Work certified this period | 85,500.00 | 45,625.00 |
| Cash due after deductions | 68,400.00 | 36,500.00 |
| Outstanding advance | 7,175.00 | 331.25 |

**Illustrative contract parameters** (to be replaced by real certificate 13/14 data during pilot replay):
- Contract: New Mansoura villas (illustrative)
- `prices_include_vat = 0` (ex-VAT scenario illustrated by the separate certificate 3 exhibit)
- VAT rate = 5%
- ض.ق.م (VAT withholding) enabled separately via `vat_withholding_applies = 1`, equal here to 5% of period work
- ضمان أعمال (retention) = 5% of period work
- Advance recovery = 15% of period work
- `deduction_mode`: `none` for IPC-001, `weighted` for IPC-002
- SA Header: 10 villas; TA Header: 5 villas (small illustrative counts for hand-verifiability)

---

## 1. BOQ Structure — Two Headers, Staged + Un-Staged

```text
Contract: New Mansoura Villas (illustrative)
├── BOQ Header: SA (10 villas)
│   ├── BOQ Structure: مدني (Civil)
│   │   ├── BOQ Item: Slab Concrete (STAGED)
│   │   │   ├── Stage: Ground Floor — 10 m³/villa, rate 1,000
│   │   │   ├── Stage: 1st Floor — 10 m³/villa, rate 1,000
│   │   │   └── Stage: Roof — 10 m³/villa, rate 1,000
│   │   └── BOQ Item: Excavation (UN-STAGED) — 20 m³/villa, rate 50
│   └── BOQ Structure: كهرباء (Electrical)
│       └── BOQ Item: Switch (UN-STAGED) — 2 units/villa, rate 200
└── BOQ Header: TA (5 villas)
    ├── BOQ Structure: مدني (Civil)
    │   └── BOQ Item: Foundation Concrete (STAGED)
    │       ├── Stage: Footing — 5 m³/villa, rate 800
    │       └── Stage: Column — 5 m³/villa, rate 800
    └── BOQ Structure: ميكانيكا (Mechanical)
        └── BOQ Item: Pipe (UN-STAGED) — 10 m/villa, rate 30
```

**Contract totals:**

| Header | Item | Unit Qty | Unit Count | Contract Qty | Rate | Contract Value |
|---|---|---|---|---|---|---|
| SA | Slab Concrete | 30 | 10 | 300 m³ | 1,000 | 300,000 |
| SA | Excavation | 20 | 10 | 200 m³ | 50 | 10,000 |
| SA | Switch | 2 | 10 | 20 units | 200 | 4,000 |
| TA | Foundation | 10 | 5 | 50 m³ | 800 | 40,000 |
| TA | Pipe | 10 | 5 | 50 m | 30 | 1,500 |

---

The signed BOQ example totals EGP 355,500. Each slab includes three 10 m³ stages per villa and each foundation includes two 5 m³ stages. Assume a separate committee ceiling of 25 m³ for the foundation across both periods. For the other items the committee ceiling equals the BOQ quantity. The example freezes the contract policy version for each certificate. The change to weighted deductions takes effect in IPC-002 and leaves IPC-001 intact.

## 2. IPC-000 — Opening Baseline (All Zeros)

| Component | IPC-000 (Locked, Not Invoiced) |
|---|---|
| Cumulative certified qty (all items) | 0.00 |
| Cumulative certified value | 0.00 |
| Advance received | 0.00 |
| Advance recovered | 0.00 |
| Initial retention held | 0.00 |
| Final retention held | 0.00 |
| `approved_net_payable` | Blocked (`IPC-000` never invoiced) |

---

## 3. IPC-001 — Certificate 13 (`deduction_mode = none`)

After the zero opening and before the first recovery, assume Finance records a separate EGP 20,000 advance receipt. It funds recoveries and is excluded from certified work.

### 3.1 L2 — Site / QS Execution Detail

**SA Header:**

| Item | Stage | Villa | Executed Qty | % Complete | تعلية % |
|---|---|---|---|---|---|
| Slab Concrete | Ground | V1–V6 | 10 each (60 total) | 60% | 0% |
| Slab Concrete | 1st Floor | — | 0 | 0% | — |
| Slab Concrete | Roof | — | 0 | 0% | — |
| Excavation | — | V1–V8 | 20 each (160 total) | 80% | 0% |
| Switch | — | V1–V10 | 2 each (20 total) | 100% | 0% |

**TA Header:**

| Item | Stage | Villa | Executed Qty | % Complete | تعلية % |
|---|---|---|---|---|---|
| Foundation | Footing | V1–V3 | 5 each (15 total) | 60% | 0% |
| Foundation | Column | — | 0 | 0% | — |
| Pipe | — | V1–V5 | 10 each (50 total) | 100% | 0% |

The completion percentages above use the total stage or direct-item scope across all villas. Each listed villa has completed its stated stage quantity. Approved item rates value the cumulative certified quantity once at item level. Assume Commercial independently accepts the illustrated owner values in both periods.

### 3.2 L3 — Owner IPC (Certificate 13)

**SA Header:**

| BOQ Item | Contract Qty | Prior Cum (I) | Period Qty (J) | Current Cum (K) | Rate (G) | L = K×G | M | N = M×L | P = L−N |
|---|---|---|---|---|---|---|---|---|---|
| Slab Concrete | 300 | 0 | 60 | 60 | 1,000 | 60,000 | 0% | 0 | 60,000 |
| Excavation | 200 | 0 | 160 | 160 | 50 | 8,000 | 0% | 0 | 8,000 |
| Switch | 20 | 0 | 20 | 20 | 200 | 4,000 | 0% | 0 | 4,000 |
| **SA Total P** | | | | | | | | | **72,000** |

**TA Header:**

| BOQ Item | Contract Qty | Prior Cum (I) | Period Qty (J) | Current Cum (K) | Rate (G) | L = K×G | M | N = M×L | P = L−N |
|---|---|---|---|---|---|---|---|---|---|
| Foundation | 50 | 0 | 15 | 15 | 800 | 12,000 | 0% | 0 | 12,000 |
| Pipe | 50 | 0 | 50 | 50 | 30 | 1,500 | 0% | 0 | 1,500 |
| **TA Total P** | | | | | | | | | **13,500** |

**Contract Gross Certified (IPC-001) = 72,000 + 13,500 = 85,500**

### 3.3 L4 — Contract / Finance (Certificate 13)

| Component | Amount (EGP) |
|---|---|
| Period work (ex-VAT) | 85,500.00 |
| (+) VAT added (5%) | 4,275.00 |
| = Gross due | 89,775.00 |
| (−) ض.ق.م VAT withheld (5%) | (4,275.00) |
| (−) ضمان أعمال (5% of period work) | (4,275.00) |
| (−) Advance recovery (15% of period work) | (12,825.00) |
| = **صافي المستحق (`approved_net_payable`)** | **68,400.00** |

**Bridge check:** `89,775.00 − 4,275.00 − 4,275.00 − 12,825.00 = 68,400.00` ✅

---

## 4. IPC-002 — Certificate 14 (`deduction_mode = weighted`)

### 4.1 L2 — Site / QS Execution Detail

**SA Header:**

| Item | Stage | Villa | Period Executed | Cumulative Executed | تعلية % |
|---|---|---|---|---|---|
| Slab Concrete | Ground | — | 0 | 60 | 0% |
| Slab Concrete | 1st Floor | V1–V4 | 10 each (40 total) | 40 | 10% |
| Slab Concrete | Roof | — | 0 | 0 | — |
| Excavation | — | V9–V10 | 20 each (40 total) | 200 | 0% |
| Switch | — | — | 0 | 20 | 0% |

**TA Header:**

| Item | Stage | Villa | Period Executed | Cumulative Executed | تعلية % |
|---|---|---|---|---|---|
| Foundation | Footing | V4–V5 | 5 each (10 total) | 25 | 0% |
| Foundation | Column | V1–V3 | 5 each (15 total) | 15 | 5% |
| Pipe | — | — | 0 | 50 | 0% |

### 4.2 L3 — Owner IPC (Certificate 14)

**Item-level M (quantity-weighted across stages/locations):**
- Slab Concrete: `(60×0 + 40×0.10) / 100 = 4%`
- Foundation: cumulative footing is 25 m³ and column is 15 m³. Apply §9.4 of the controlling blueprint: `M = (25×0 + 15×0.05) / 40 = 1.875%`. The committee ceiling sets `K = min(40,25) = 25`. The 15 m³ measured above that ceiling remains visible for reconciliation.

**SA Header:**

| BOQ Item | Contract Qty | Prior Cum (I) | Period Qty (J) | Current Cum (K) | Rate (G) | L = K×G | M | N = M×L | P = L−N |
|---|---|---|---|---|---|---|---|---|---|
| Slab Concrete | 300 | 60 | 40 | 100 | 1,000 | 100,000 | 4% | 4,000 | 96,000 |
| Excavation | 200 | 160 | 40 | 200 | 50 | 10,000 | 0% | 0 | 10,000 |
| Switch | 20 | 20 | 0 | 20 | 200 | 4,000 | 0% | 0 | 4,000 |
| **SA Total P** | | | | | | | | | **110,000** |

**TA Header:**

| BOQ Item | Contract Qty | Prior Cum (I) | Period Qty (J) | Current Cum (K) | Rate (G) | L = K×G | M | N = M×L | P = L−N |
|---|---|---|---|---|---|---|---|---|---|
| Foundation | 50 | 15 | 10 | 25 (capped) | 800 | 20,000 | 1.875% | 375 | 19,625 |
| Pipe | 50 | 50 | 0 | 50 | 30 | 1,500 | 0% | 0 | 1,500 |
| **TA Total P** | | | | | | | | | **21,125** |

**Cumulative net certified work after QS deductions (IPC-002) = 110,000 + 21,125 = 131,125**  
**Cumulative gross work before QS deductions = 135,500. Total QS deductions = 4,375.**

**Period movement = 131,125 − 85,500 = 45,625**

### 4.3 L4 — Contract / Finance (Certificate 14)

| Component | Amount (EGP) |
|---|---|
| Period work (ex-VAT) | 45,625.00 |
| (+) VAT added (5%) | 2,281.25 |
| = Gross due | 47,906.25 |
| (−) ض.ق.م VAT withheld (5%) | (2,281.25) |
| (−) ضمان أعمال (5% of period work) | (2,281.25) |
| (−) Advance recovery (15% of period work) | (6,843.75) |
| = **صافي المستحق (`approved_net_payable`)** | **36,500.00** |

**Bridge check:** `47,906.25 − 2,281.25 − 2,281.25 − 6,843.75 = 36,500.00` ✅

### 4.4 Engine B / C — Audit Notes (IPC-002)

- **Engine B, foundation.** Uncapped node net is `25×800 + 15×800×(1−0.05) = 31,400`. For this diagnostic only, allocate the committee cap proportionally to executed quantities. The retained fraction is `25/40`, giving capped B of 19,625. Under the signed convention in the consolidated handoff, cap contribution = 19,625 − 31,400 = **−11,775**, rate-mix contribution = 19,625 − 19,625 = **0**, and total A minus uncapped B = **−11,775**. The corresponding positive value excluded is 11,775. The owner confirmed proportional allocation for this illustrative reference.
- **Engine C (M_effective, Slab Concrete):** `N_true = 40×1,000×0.10 = 4,000`; `L = 100,000`; `M_effective = 4,000/100,000 = 4%` = Engine A's M exactly (uniform rate, no cap) ✅

---

## 5. Cumulative Chain Integrity

| Check | IPC-001 → IPC-002 |
|---|---|
| `IPC-001.K` == `IPC-002.I` (per item) | ✅ (60→60, 160→160, 20→20, 15→15, 50→50) |
| No sequence gap/reuse | ✅ |
| Cumulative net certified | 85,500 → 131,125 |
| Period net movement | 85,500 → 45,625 |
| `approved_net_payable` | 68,400 → 36,500 |

---

**Contract balances after IPC-001 → IPC-002.** Advance remaining is 7,175.00 → 331.25. Contractual retention held is 4,275.00 → 6,556.25. Total cash due over both periods is 104,900.00. The balances assume no releases, receipts against invoices or further advances.

## 6. Acceptance Criteria for AI Agent

| # | Criterion | Test |
|---|---|---|
| 1 | `P = L − N` holds on every row, both certificates | Zero variance |
| 2 | `K = MIN(cumulative executed, committee ceiling)` | Cap validation (Foundation item) |
| 3 | `M` = quantity-weighted average across stages/locations | Formula validation |
| 4 | `deduction_mode = none` → M=0, P=L | Config validation (IPC-001) |
| 5 | `deduction_mode = weighted` → M = weighted average | Config validation (IPC-002) |
| 6 | Add VAT for ex-VAT prices. Withhold only when the separate withholding flag applies, for either pricing basis | Bridge validation |
| 7 | Bridge check ties exactly (gross − withholdings = net) | Arithmetic validation |
| 8 | `IPC-001.K == IPC-002.I` exactly | Chain integrity |
| 9 | Staged item M computed at item level from stage detail | Rollup validation |
| 10 | Un-staged item M computed directly from location detail | Rollup validation |
| 11 | Cap artifact isolated when rates uniform | Variance decomposition |
| 12 | Engine B/C never override `approved_value` | SoD validation |

---

## 7. Explicit Prohibitions (Unchanged)

- Do not create code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, or pull requests.
- Do not execute site changes or the slab demonstration.
- Do not automatically create Sales Invoices or Variation Orders.
- Do not build a generic deduction engine or automated tax/GL engine.
- Do not use privileged service identity for IPC handoff.
- Do not use binary floating-point for financial certification.
- Do not allow Engine B or C to override `approved_value`.
- Do not couple deduction rollup with rate-band valuation — keep orthogonal.
- Do not assume `deduction_mode` is global — it is contract-configured.
- Do not silently merge VAT, retention, and advance into one "5%" parameter.
- Do not merge the two screenshot contracts into one pilot chain.
- Do not assume `تعلية` = uncertified WIP — it is QS-layer `percent_retention`.

---

*Prepared as Owner-confirmed, locked numeric reference for the illustrative two-certificate replay. Actual certificate 13/14 data replaces these figures during pilot replay. Slice 2A requires separate HoE authorization.*
