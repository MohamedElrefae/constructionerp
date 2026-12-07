# Phase 2 IPC — Session Consolidated Handoff
## All Decisions, Evidence, and Open Items from This Working Session

**Status:** Owner-reviewed session consolidation. Planning and solution design only — no production code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, pull requests, or site changes are authorized by this document.

**Prepared:** 6 December 2026  
**Controlling blueprint:** `PHASE2_IPC_PLAN.md` (this document supplements, does not silently modify)  
**Supplementary evidence files:**

The standalone rollup specification named below was unavailable locally at review. Section 4 records the owner-supplied specification. The three named workbooks were located in the local [pilot exhibits folder](</home/mohamed/Desktop/Final Payment /OneDrive_1_12-6-2026>). The available certificate 13 names nine residential buildings at Waqf Bahri. Its numbering alone cannot establish a consecutive New Mansoura villa certificate. For screenshot filenames and provenance, see the [screenshot evidence handoff](PHASE2_IPC_SCREENSHOT_EVIDENCE_HANDOFF.md).

- `PHASE2_IPC_SCREENSHOT_EVIDENCE_HANDOFF.md`
- `PHASE2_IPC_ROLLUP_SPECIFICATION_HANDOFF.md`
- `PHASE2_IPC_OWNER_FORMAT_DUAL_LAYER_PLAN.md`
- `موقف تنفيذي 7.xlsm`, `مستخلص جاري رقم 14 تعديل 2.xlsm`, `مستخلص جاري رقم 13 انشاء (9) عمارة سكنية وقف بحري.xlsx`
- Four screenshots: `deductions total after owner approval .png`, `other deductions .png`, `totals .png`, `vat deductions .png`

---

## 0. Purpose

This document consolidates **every decision, correction, and evidence finding** from this working session into one self-contained handoff for the local agent. It resolves several previously-open decisions, identifies new components, and clarifies the remaining open items — all traceable to the original `PHASE2_IPC_PLAN.md`.

**Session outcome summary:**
- **Resolved:** FD-07 (partially — Option A bridge), FD-11 (revised — two contracts, not one chain), FD-14 (resolved — cash-due net), FD-17 (confirmed — BOQ Header aggregation), FD-18 (terminology corrected), FD-19 (partially confirmed)
- **Newly identified:** FD-22 (تشوينات), FD-23 (فروق أسعار)
- **Newly locked:** Three-engine rollup (A/B/C), variance decomposition, deduction_mode config, orthogonality rule
- **Still open:** FD-01–FD-06, FD-08–FD-10, FD-12–FD-13, FD-15–FD-16, FD-21 (with updated context); FD-20 weighting is owner-confirmed

---

## 1. Epistemic Legend

- `[FACT]` — verified directly from screenshot content, Excel files, or planning documents.
- `[OWNER-CONFIRMED]` — explicitly confirmed by the Owner in this session.
- `[APPROVED BUSINESS DECISION]` — formally approved rule (`DEC-01`–`DEC-11`, `AD-01`–`AD-07`).
- `[ARCHITECTURAL RECOMMENDATION]` — proposed engineering design resolving a gap.
- `[ASSUMPTION]` — provisional working assumption pending confirmation.
- `[OPEN DECISION]` — unresolved rule requiring sign-off.
- `[RESOLVED THIS SESSION]` — previously open, now resolved with owner confirmation.
- `[NEW]` — newly identified in this session, not in the original plan.

---

## 2. Screenshot Evidence — Major Findings `[FACT]`

### 2.1 Two Contracts, Not One Chain `[RESOLVED THIS SESSION]`

The four screenshots prove **two distinct contracts**, not one pilot chain:

| Attribute | Image 1 (`مستخلص ٣`) | Images 3–4 (`مستخلص جاري ١٤`) |
|---|---|---|
| Certificate | مستخلص رقم (٣) حتى ٢٥/٧/٢٠٢٢ | مستخلص جاري رقم (١٤) يوليو ٢٠٢٢ |
| Contractor | شركة الحرية للمقاولات | شركة ... للمقاولات والاستثمار العقاري |
| Consultant | (small private/Government-direct) | الكلية الفنية – جامعة الزقازيق |
| Project | Low-millions works | فيلات المنصورة الجديدة (91 فيلا) |

**Rule:** Treat as **two separate `FD-08` owner-format examples**, not one pilot chain. Do not chain `IPC-000 → IPC-001 → IPC-002` across them.

### 2.2 VAT Add-Then-Withhold Mechanics `[OWNER-CONFIRMED]`

**Certificate 3 (ex-VAT contract, `prices_include_vat = 0`):**
```text
period work (ex-VAT)     ≈ 2,335,028.57
(+) VAT added (5%)       =      116,751.43
(+) net stockpile        =      −29,925.00  [109,875 − 139,800]
= gross due              =    2,421,855.00
(−) ض.ق.م (VAT withheld) =      116,751.43   [same as added]
(−) ضمان أعمال (5%)      =      116,751.43
(−) advance, statutory, etc.
= صافي المستحق
```

**Key insight:** BOQ prices exclude VAT → owner adds VAT on period work, then withholds the same amount as ض.ق.م, remitting it to ETA on the contractor's behalf. The contractor accounts for withheld VAT against its own ETA liability.

**Critical correction:** VAT add-then-withhold is **conditional on `prices_include_vat`**:
- `prices_include_vat = 0` (ex-VAT): add VAT and apply withholding when the employer withholds — certificate 3 case
- `prices_include_vat = 1` (incl-VAT): no VAT add-back line; VAT component extracted/reported only; ض.ق.م still applies if owner withholds — likely certificate 14 case (pending confirmation)

### 2.3 Corrected Aggregation Hierarchy `[RESOLVED THIS SESSION]`

**Correction:** The aggregation unit is **`BOQ Header` (SA/TA/TB villa groups)**, not discipline (مدني/كهرباء/ميكانيكا). Discipline (`BOQ Structure`) is a **sub-breakdown within each header**.

```text
BOQ Header (SA) ← aggregation unit for IPC Calculation
├── BOQ Structure: مدني
│   └── BOQ Item: slab concrete
│       ├── Stage: ground floor
│       ├── Stage: 1st floor
│       └── Stage: roof floor
├── BOQ Structure: كهرباء
│   └── BOQ Item: electrical switch (no stages)
└── BOQ Structure: ميكانيكا
    └── BOQ Item: plumbing (no stages)

BOQ Header (TA) ← second header, same pattern
```

**Correct FD-17 rule:** `Contract gross certified value = Σ(SA header total + TA header total + TB header total)` — each header total already includes its own civil+electrical+mechanical subtotals. Deductions apply **once** on this contract total, never per-header or per-discipline.

---

## 3. Option A Locked — `approved_net_payable` = Cash-Due Net `[OWNER-CONFIRMED]`

```text
grand_total (incl. VAT)
  − ض.ق.م (VAT withheld)
  − advance recovery
  − retention (ضمان أعمال)
  − statutory deductions
  − other deductions
  = approved_net_payable (صافي المستحق)
```

**`DEC-03` rewritten per pricing basis** `[ARCHITECTURAL RECOMMENDATION]`:
- Ex-VAT (`prices_include_vat = 0`): tie-out is a **bridge**, not direct equality
- Incl-VAT (`prices_include_vat = 1`): no VAT add-back; withheld portion extracted from gross

**Status:** Owner's recommendation, **not yet an approved decision** — Finance must confirm before Slice 2B coding.

**Required `Contract Commercial Profile` additions:**
```text
prices_include_vat (Check)
vat_rate_pct (Percent)
vat_withholding_applies (Check)
deduction_mode (Select) = "none" | "weighted"
```

---

## 4. Three-Engine Rollup — Locked `[OWNER-CONFIRMED]`

| Engine | Purpose | Owner-Facing? | Financial Effect |
|---|---|---|---|
| **A: Quantity-Weighted Average** | Primary — reproduces signed certificate (K/L/M/N/P) | ✅ Yes | Supplies the owner-facing calculation for Commercial reconciliation and independent approval under AD-06 |
| **B: Bottom-Up Node-Cumulative** | Audit — preserves node-level rate/deduction truth | ❌ No | ❌ No — report-only |
| **C: M_effective (Back-Solved)** | Diagnostic — "what single M gives financially-correct net?" | ❌ No | ❌ No — report-only |

### 4.1 Orthogonality Rule — Deduction Rollup ≠ Rate-Band Valuation `[RESOLVED THIS SESSION]`

**Confirmed by certificate 13** (rate bands with prospective formula, no deductions):

> **Deduction rollup (Engines A/B/C) and rate-band valuation are orthogonal concerns.** The rollup engine consumes the already-valued `L` from `boq_valuation.py` v2 as a frozen input; it never re-derives rates.

| Concern | Engine | Input | Output |
|---|---|---|---|
| Rate-band valuation | `boq_valuation.py` v2 | Qty, rate bands, effective dates | `L` (cumulative value) |
| Deduction rollup | Engines A/B/C | `L`, executed qty, `percent_retention` | `M`, `N`, `P` |

**Certificate 13 evidence:** `R = (ف × ك × ن) + (ف × س) × (ن − ن سابق)` is visible on the print sheet (W3 and R72). It values period quantity and the change in the execution/payment percentage on previous quantity. The formula supports keeping work valuation separate from the note-deduction calculation. A rate-band or effective-date change requires separate evidence.

### 4.2 Variance Decomposition — Cap Artifact + Rate-Mix `[RESOLVED THIS SESSION]`

**RESOLVED RULE (not Option 1 or 2 — hybrid decomposition):**

Engine B remains **uncapped** (bottom-up truth). Variance `P(A) − uncapped_net_B` is **decomposed into two named components**:

| Component | Formula | Meaning | Feeds Into |
|---|---|---|---|
| **Cap artifact** | `capped_net_B − uncapped_net_B` | Value capped out by `K = MIN` | `AD-04` beyond-tolerance / `VO Attention Required` |
| **Rate-mix signal** | `P(A) − capped_net_B` (residual) | Rate-mix distortion hidden by Engine A's blend | Commercial Workbench diagnostic (Slice 2C) |
| **Total variance** | `P(A) − uncapped_net_B` | Full A-vs-B difference | Report-only |

**Invariant:** `Total variance = Cap artifact + Rate-mix signal` (exact, no residual).

**Sign convention and interpretation.** The supplied draft defined total variance as A minus uncapped B but listed the two components in the opposite direction. The formulas above retain the total convention. For example, if uncapped B is 4,400 and both capped B and A are 4,000, the cap contributes −400, rate mix contributes zero, and total variance is −400. A positive display of value excluded by the cap can be reported separately. Only the contract tolerance test under AD-04 determines VO attention.

**Validation cases.** With comparable note, rate and rounding bases, uniform rates and no cap give zero for both components. A binding cap can produce a cap component. Unequal rates can produce a rate-mix component, although the effect can cancel. When both apply, test their signed sum against total variance. Before interpreting the residual as rate mix, document the method for allocating the committee cap across heterogeneous nodes and reconcile differences in note source or rounding. Freeze each comparison basis. For Engine C, the implied deduction fraction for a selected reference net is `(L − reference_net) / L`. Label which reference net was used and mark the ratio undefined when L is zero.

### 4.3 Deduction Mode — Contract-Configured `[RESOLVED THIS SESSION]`

| Mode | When Used | M Behavior | Evidence |
|---|---|---|---|
| `none` | موقف تنفيذي 7, certificate 13 (no retention existed) | `M` exists in schema but always 0; `N = 0`; `P = L` | Both files show no deduction column or zero |
| `weighted` | تعديل 2 (owner added % deductions) | `M = quantity-weighted average` | تعديل 2 added % deductions per owner instruction |

**`deduction_mode` is contract-level configuration**, not hardcoded.

---

## 5. Full FD Decision Register — Session Status

| FD | Topic | Original Status | Session Outcome | Evidence |
|---|---|---|---|---|
| FD-01 | Advance-recovery base | Open | **Base confirmed** = period work value; % still contract-specific | Both forms print `بواقع % من الأعمال` |
| FD-02 | Advance balance | Open | **Still open** — opening balance, ceiling, stop condition needed | Image 1 shows recovery lines, no balance column |
| FD-03 | Retention base | Open | **Partially confirmed** — ضمان أعمال only, no initial/final split visible | Images show ضمان أعمال only |
| FD-04 | Retention release evidence | Open | **Still open** | No استبقاء أولي/نهائي labels |
| FD-05 | Tax sequence | Open | **Confirmed for ex-VAT** — VAT on period work, added then withheld | Image 1 full chain |
| FD-06 | Negative IPC accounting | Open | **Still open** — blank lines only | Image 1 غرامة/رسم تنمية blank |
| FD-07 | GL and AR treatment | Open | **Partially resolved** — Option A bridge proposed, pending Finance | Image 1 full chain |
| FD-08 | Owner IPC format | Open | **Confirmed** — two distinct formats | Image 1 vs Images 3-4 |
| FD-09 | Override authority | Open | **Still open** | Not directly evidenced |
| FD-10 | Quantity tolerance | Open | **Partially confirmed** — over-BOQ shown separately | Image 4 الكميات المتجاوزة |
| FD-11 | Pilot contract selection | Open | **Revised** — two contracts, recommend cert 14/فيلات المنصورة | Two contracts identified |
| FD-12 | Zero-net certificates | Open | **Still open** | Not evidenced |
| FD-13 | Unavailable opening detail | Open | **Still open** | Cert 12 availability unknown |
| FD-14 | Owner net-payable basis | Open | **RESOLVED** — cash-due net (Option A) | Image 1 full chain |
| FD-15 | Negative item rates | Open | **Still open** | Not evidenced |
| FD-16 | Canonical terminology | Open | **Still open** | Not evidenced |
| FD-17 | Contract-level aggregation | Open | **CONFIRMED** — BOQ Header (SA/TA/TB) aggregation, deductions once | Image 4 + Image 1 |
| FD-18 | Retention authoring placement | Open | **Terminology corrected** — تعلية = QS-layer percent_retention, not uncertified WIP | Owner correction |
| FD-19 | Quantity cap vs tolerance | Open | **Partially confirmed** — owner caps at committee qty | Image 4, Excel MIN |
| FD-20 | Average method weighting | Open | **RESOLVED** — quantity-weighted (Method A) primary, value-weighted secondary | Owner Excel verified |
| FD-21 | Location granularity | Open | **Still open** | Not evidenced |
| **FD-22** | تشوينات (stockpiled materials) | **NEW** | **Identified** — manual-verified component, can be negative | Both forms show صافي التشوينات |
| **FD-23** | فروق أسعار مواد بناء مستحقة | **NEW** | **Identified** — manual-verified component with detail attachment | Image 2 footnote |

---

## 6. Traceability — Session Outcomes to Original Plan

| Session Outcome | Traces To | Status Change |
|---|---|---|
| Option A (cash-due net bridge) | `DEC-03`, `FD-07`, `FD-14` | `DEC-03` needs rewrite per pricing basis |
| BOQ Header aggregation (SA/TA/TB) | `FD-17`, `DEC-01` amendment, `AD-03` two-level profile | `DEC-01`/`AD-03` need amendment |
| VAT conditional on `prices_include_vat` | `FD-05`, `FD-07` | New field needed in `Contract Commercial Profile` |
| Three-engine rollup (A/B/C) | `FD-18`, `FD-20`, `AD-06` | New engines, new report-only fields |
| Variance decomposition (cap + rate-mix) | `AD-04`, `AD-06` | New decomposition logic, feeds `VO Attention Required` |
| `deduction_mode` config | `FD-18`, `FD-20` | New contract-level field |
| Orthogonality rule | `AD-01`, certificate 13 evidence | Architectural clarification |
| FD-22 (تشوينات) | `AD-07` extension | New component type |
| FD-23 (فروق أسعار) | `AD-07` extension | New component type |
| Two contracts, not one chain | `FD-08`, `FD-11` | Pilot scope revised |

---

## 7. Next Steps for the Local Agent

1. **Update `PHASE2_IPC_PLAN.md` §26** with this session's resolutions:
   - `FD-07`: Option A bridge (pending Finance)
   - `FD-11`: Two contracts, recommend cert 14/فيلات المنصورة for pilot
   - `FD-14`: Resolved — cash-due net
   - `FD-17`: Confirmed — BOQ Header aggregation
   - `FD-18`: Terminology corrected
   - `FD-20`: Resolved — quantity-weighted primary
   - Add `FD-22`, `FD-23` as new open decisions
2. **Amend `DEC-01` and `AD-03`** for contract-level Owner Certificate aggregation.
3. **Rewrite `DEC-03`** per VAT pricing basis (bridge for ex-VAT, extraction for incl-VAT).
4. **Add `deduction_mode`, `prices_include_vat`, `vat_rate_pct`, `vat_withholding_applies`** to `Contract Commercial Profile`.
5. **Add report-only fields** (`m_effective`, `uncapped_net_B`, `capped_net_B`, `cap_artifact`, `rate_mix_signal`, `total_variance`) to `IPC Calculation Item`.
6. **Implement three-engine rollup** (A primary, B audit, C diagnostic) with variance decomposition.
7. **Enforce orthogonality** — rollup consumes `L` from rate-band engine as frozen input.
8. **Register FD-22/FD-23** as manual-verified components in the Deductions Plan.
9. **Correct تعلية terminology** across all planning docs.
10. **Request Finance sign-off** on FD-07 bridge and single-invoice-per-aggregated-IPC before Slice 2B.
11. **Request higher-resolution crops** of Image 2 handwritten labels, VAT % and advance % fields, electrical/mechanical totals page for مستخلص ١٤.

---

## 8. Explicit Prohibitions (Unchanged)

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

*Prepared as owner-reviewed session consolidation handoff. Section 26 of the controlling blueprint records the session statuses. Slice 2A requires separate HoE authorization.*
