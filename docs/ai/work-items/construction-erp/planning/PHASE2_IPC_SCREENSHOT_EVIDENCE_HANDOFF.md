# Phase 2 IPC — Screenshot Evidence Handoff & Revised Decision Register

**Status:** Owner-reviewed evidence handoff. Planning and solution design only — no production code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, pull requests, or site changes are authorized by this document.

**Prepared:** 6 December 2026  
**Relationship to controlling blueprint:** This document supplements — and does not silently modify — `PHASE2_IPC_PLAN.md`. It records owner-confirmed evidence from four attached screenshots and locks the pilot direction for `FD-07`, `FD-17`, and related financial decisions, pending the final Finance sign-off explicitly noted below.

**Primary inputs:**
- `PHASE2_IPC_PLAN.md` (controlling HoE blueprint)
- `IPC_CONTEXT_HANDOFF.md`
- `PHASE2_IPC_OWNER_FORMAT_DUAL_LAYER_PLAN.md`
- Four local source screenshots:
  - [deductions total after owner approval .png](</home/mohamed/Pictures/ipc/deductions total after owner approval .png>)
  - [other deductions .png](</home/mohamed/Pictures/ipc/other deductions .png>)
  - [totals .png](</home/mohamed/Pictures/ipc/totals .png>)
  - [vat deductions .png](</home/mohamed/Pictures/ipc/vat deductions .png>)

---

## Local verification note — 6 December 2026

The four local images were inspected. Filenames are the reliable evidence locators. The villa group totals and over-BOQ line appear in `totals .png`. The civil financial form in `vat deductions .png` refers to other deductions on its reverse. The separate handwritten detail sheet lacks a visible certificate number. Match its total to the front sheet before assigning its entries to a contract.

Section 3.1 includes the stockpile movement visible on certificate 3. It corrects the supplied gross transcription of approximately EGP 2,441,855 to EGP 2,421,855.00. The form shows equal VAT amounts added and withheld. The explanation of remittance is owner-supplied. Finance must verify the posting, remittance evidence and applicable tax treatment for the selected contract. Verify the transcribed party names against the signed contract covers. The printed works-based advance line on the villa form and the blank advance percentage on certificate 3 do not establish a common rate for both contracts.

**FD-11 remains open.** The four images support New Mansoura certificate 14 as a candidate. They do not establish a consecutive signed pair or its corresponding invoices. FD-12 (zero-net certificates) and FD-13 (unavailable opening detail) also remain open under the controlling blueprint.

## 0. Epistemic Legend

- `[FACT]` — verified directly from screenshot content or planning documents.
- `[OWNER-CONFIRMED]` — explicitly confirmed by the Owner in this conversation.
- `[APPROVED BUSINESS DECISION]` — formally approved rule (`DEC-01`–`DEC-11`, `AD-01`–`AD-07`).
- `[ARCHITECTURAL RECOMMENDATION]` — proposed engineering design resolving an identified gap.
- `[ASSUMPTION]` — provisional working assumption pending contract/pilot confirmation.
- `[OPEN DECISION]` — unresolved business, contractual, finance, legal, or tax rule that must not be guessed or hardcoded.

---

## 1. Executive Summary of What the Screenshots Prove

The four screenshots establish the following, replacing earlier assumptions:

1. **Two distinct contracts, not one pilot chain** — do not merge them.
2. **VAT add-then-withhold mechanics confirmed** for the ex-VAT contract type (`مستخلص ٣`).
3. **`DEC-03` must be rewritten per VAT pricing basis** — direct equality no longer holds for ex-VAT contracts.
4. **`FD-17` aggregation confirmed**: sum all BOQ Headers first, then apply contract deductions once on the summed total.
5. **New financial components identified**: تشوينات (stockpiled materials) and فروق أسعار (price differences) — register as FD-22 and FD-23.
6. **`تعلية` terminology corrected**: it is the QS-layer deduction ratio (`percent_retention`), not uncertified WIP and not a Commercial variance.

---

## 2. Two Contracts — Confirmed `[FACT]`

| Attribute | Image 1 (`مستخلص ٣`) | Images 3–4 (`مستخلص جاري ١٤`) |
|---|---|---|
| Certificate number | مستخلص رقم (٣) حتى ٢٥/٧/٢٠٢٢ | مستخلص جاري رقم (١٤) عن شهر يوليو ٢٠٢٢ |
| Contractor | شركة الحرية للمقاولات | شركة ... للمقاولات والاستثمار العقاري |
| Consultant | (small private/Government-direct works) | الكلية الفنية – كلية الهندسة – جامعة الزقازيق |
| Project | Low-millions works certificate | فيلات المنصورة الجديدة (91 فيلا), cumulative civil value EGP 425,671,278 |

**Rule for the local agent:** Treat these as **two separate owner-form examples** (`FD-08`), not one pilot chain. Do not chain `IPC-000` → `IPC-001` → `IPC-002` across them.

---

## 3. VAT Mechanics — Option A Locked `[OWNER-CONFIRMED]`

### 3.1 The mechanism (ex-VAT contract, Image 1)

```
period work (ex-VAT prices)            ≈ 2,335,028.57
  [cum. 8,338,695.24 − prior 6,003,666.67]
(+) VAT added                          =      116,751.43   [exactly 5% of period work]
(−) net stockpile reduction            =       29,925.00   [109,875 − 139,800]
(+) إشراف / other                      =             —
= الإجمالي (gross due before deductions) = 2,421,855.00
(−) الاستقطاعات incl. ض.ق.م            =        116,751.43   [same amount, withheld]
(−) ضمان أعمال                         =        116,751.43   [also 5% — see caveat]
(−) advance instalments, نقابات, تأمينات, etc.
= صافي المستحق (cash cheque amount)
```

**Key insight `[OWNER-CONFIRMED]`:** BOQ prices on this contract were estimated **excluding VAT**. The owner's accountant **adds VAT on the period work value, then deducts the same amount as ض.ق.م withholding**, creating the VAT invoice value that is remitted to ETA by the owner on the contractor's behalf. The contractor accounts for that withheld VAT against its own ETA liability (input/output reconciliation in the e-invoice system), rather than receiving it in cash.

### 3.2 The 5% rate — evidence and caveat

The printed rate on this form reads ٥٪, and `5% × 2,335,028.57 = 116,751.4285 → 116,751.43 exactly`. This exact match (to the قرش) on three lines (VAT added, ض.ق.م withheld, ضمان أعمال) is strong evidence the base is period work and the applied rate on *this* certificate is 5% — **not** the general 14% Egyptian VAT rate.

**Caveat:** ضمان أعمال showing the identical 116,751.43 suggests retention/guarantee is also 5% of the same base on this contract — plausible, but it means VAT %, ضمان %, and advance % are **three separate contract parameters that happen to coincide numerically here**. They must never be collapsed into one "5%" in the data model.

### 3.3 The critical design consequence — `prices_include_vat`

Some Egyptian contracts price the BOQ **including VAT**, others **excluding VAT** — both variants exist in tender BOQ and signed contracts. Therefore `FD-07` has no single global answer.

| Contract pricing basis | BOQ/Header value meaning | VAT treatment in IPC | Sales Invoice tie-out |
|---|---|---|---|
| **Ex-VAT prices** (`prices_include_vat = 0`) | gross value excludes VAT | add VAT line on period work, then deduct ض.ق.م withholding → cash net | `grand_total` includes VAT; cash net (`صافي المستحق`) = `grand_total − ض.ق.م withheld − advance − retention − statutory deductions` |
| **Incl-VAT prices** (`prices_include_vat = 1`) | gross value already contains VAT | no VAT add-back line; extract/report VAT component only; ض.ق.م withholding still applies if owner withholds | `grand_total` = gross incl. VAT; cash net deducts withheld VAT portion |

### 3.4 `DEC-03` rewrite — Option A locked `[OWNER-CONFIRMED]`

`approved_net_payable` = **cash-due net (`صافي المستحق`)** after all deductions including VAT withholding.

```text
grand_total (incl. VAT)
  − ض.ق.م (VAT withheld by owner, remitted to ETA)
  − advance recovery (الدفعة المقدمة)
  − retention (ضمان أعمال)
  − statutory deductions (نقابات، اتحاد، تأمينات، etc.)
  − other deductions (غرامة تأخير، رسم تنمية، إشراف)
  = approved_net_payable (صافي المستحق)
```

**Required `Contract Commercial Profile` additions** `[ARCHITECTURAL RECOMMENDATION]`:
- `prices_include_vat` (Check)
- `vat_rate_pct` (Percent)
- `vat_withholding_applies` (Check)

**`DEC-03` rewritten per pricing basis** `[ARCHITECTURAL RECOMMENDATION]`:
- For ex-VAT contracts: tie-out is a **bridge** (`grand_total` − ض.ق.م − advance − retention − statutory = `approved_net_payable`), not direct equality.
- For incl-VAT contracts: no VAT add-back line; withheld VAT portion extracted from gross.

**Status:** This is the Owner's recommendation, **not yet an approved decision** — it changes `DEC-03`. Finance must confirm before Slice 2B coding.

---

## 4. FD-17 Aggregation — Confirmed `[OWNER-CONFIRMED]`

**Rule:** Sum all BOQ Headers (civil + electrical + mechanical) into **one contract-level gross certified value first**, then apply contract deductions (advance, retention, VAT withholding, statutory) **once on that summed total** — never per-BOQ.

**Evidence:**
- Image 4 proves SA/TA/TB villa groups sum into one civil total on one certificate, with الكميات المتجاوزة للمقايسة shown as its own amount (≈ EGP 20.27M) before the civil total.
- Image 1 shows one deduction statement per certificate.
- Excel workbook final page sums civil + electrical + mechanical into `صافى قيمة المستخلص`.

**`DEC-01` amendment (proposed, pending management sign-off)** `[ARCHITECTURAL RECOMMENDATION]`:

> One ERPNext `Sales Invoice` equals one **owner certificate for a period**. An owner certificate aggregates the approved per-`BOQ Header` `IPC Calculation`(s) belonging to the same contract and period. Each `IPC Calculation` still links to at most one active non-cancelled `Sales Invoice` through the certificate.

**Pending Finance confirmation:** whether one `Sales Invoice` covering civil+electrical+mechanical is acceptable for ETA e-invoicing submission, or whether separate invoices per discipline are required for tax-document purposes.

---

## 5. Full FD Decision Register — Screenshot Mapping

| FD | Topic | Screenshot Evidence | Status | Recommended Pilot Rule |
|---|---|---|---|---|
| **FD-01** | Advance-recovery base | Both forms print `نظير الدفعة المقدمة (بواقع % من الأعمال)` with % blank | **Base confirmed** = period work value; % remains contract-specific | Recovery % applied to period work value; 15% remains pilot-example only |
| **FD-02** | Advance balance | Image 1 shows current recovery lines; no balance column on IPC page | **Open** | Track `remaining_advance_balance` at contract level; recovery stops at ceiling/original advance |
| **FD-03** | Retention base | Images show `ضمان أعمال` only — no initial/final split visible | **Partially confirmed** | Keep `DEC-06`/`DEC-07` as separate configurable policies; activate only if signed contract exhibits them |
| **FD-04** | Retention release evidence | No استبقاء أولي/نهائي labels visible | **Open** | Release only against completion/defects certificates |
| **FD-05** | Tax sequence | Image 1: VAT add (`+`) before الاستقطاعات; ض.ق.م deducted with other الاستقطاعات | **Confirmed for ex-VAT contracts** | VAT on period certified work value, added, then withheld as ض.ق.م; statutory deductions on their own bases |
| **FD-06** | Negative IPC accounting | Image 1 blank lines only (غرامة تأخير, رسم تنمية) | **Open** | Hard-block negative SI until Finance confirms Credit Note (`is_return`) + ETA e-invoice treatment |
| **FD-07** | GL and AR treatment | Image 1 full chain | **Partially resolved — bridge proposed, pending Finance** | `approved_net_payable` = cash-due net; invoice tie-out = bridge per §3.4 |
| **FD-08** | Owner IPC format | Two distinct formats confirmed (Image 1 vs Images 3-4) | **Confirmed** | Support both formats; do not assume one stable format |
| **FD-09** | Override authority | Not directly evidenced | **Open** | Commercial/Contracts approves item-level and IPC-level overrides per `AD-06` |
| **FD-10** | Quantity tolerance | Image 4 shows الكميات المتجاوزة للمقايسة as separate line | **Partially confirmed** | Keep `AD-04` tolerance policy; owner format displays over-BOQ separately, never merged |
| **FD-11** | Pilot contract selection | Two contracts identified, not one | **Revised** | Pick ONE contract (recommend `مستخلص ١٤` / فيلات المنصورة) with two consecutive signed certificates for the pilot replay |
| **FD-14** | Owner net-payable basis | Image 1 full chain | **Resolved under Option A** | `approved_net_payable` = cash-due net (`صافي المستحق`) |
| **FD-15** | Negative item rates (`علاوة بالخصم`) | Not directly evidenced | **Open** | Candidate for Release 2 unless pilot exhibits require it |
| **FD-16** | Canonical terminology | Not directly evidenced | **Open** | Do not rename code; add glossary to `AGENTS.md` |
| **FD-17** | Contract-level aggregation | Image 4 + Image 1 | **Confirmed** | Sum all BOQ Headers first, deductions once on summed total |
| **FD-18** | Retention authoring placement | Not directly evidenced | **Open** | `تعلية` = QS-layer `percent_retention` on `Progress Measurement Line`, not uncertified WIP |
| **FD-19** | Quantity cap vs tolerance | Image 4 fourth amount ≈ EGP 20.27M | **Partially confirmed** | Owner caps at committee qty (`MIN` in Excel); `AD-04` governs ERP certification; over-BOQ shown separately |
| **FD-20** | Average method weighting | Not directly evidenced | **Open** | Owner-faithful = executed-quantity weighting (Method A); value-weighted as secondary reference |
| **FD-21** | Location granularity | Not directly evidenced | **Open** | Flat list per `BOQ Header` recommended for pilot |
| **FD-22** | تشوينات (stockpiled materials) — **NEW** | Both forms show `صافي التشوينات (إضافة/خصم)` = current − previous, can be negative | **New component identified** | Manual-verified component (`Manual Verified Summary`), separate from gross work; automation deferred |
| **FD-23** | فروق أسعار مواد بناء مستحقة — **NEW** | Added after works+تشوينات, detail behind (Image 2 footnote) | **New component identified** | Manual-verified component with mandatory supporting detail attachment; automation deferred |

---

## 6. AD-07 Confirmed by Screenshots `[FACT]`

Image 1 itemizes الاستقطاعات separately:
- نقابات المهن الهندسية / التطبيقية / مصممي الفنون التطبيقية
- تحيا مصر
- اتحاد مقاولي التشييد والبناء
- جمعية رعاية العاملين
- تأمينات – محاجر – قوى عاملة
- ضمان أعمال
- ض.ق.م
- Plus blank رسم تنمية / غرامة تأخير / إشراف lines

"استقطاعات أخرى (موضح خلفه)" is only the summary rollup; **Image 2 is its 9-line detail**. This directly confirms `AD-07`'s mandate that each deduction type is a separate contract-configured financial component, never merged into one generic deduction  [controlling blueprint](PHASE2_IPC_PLAN.md).

**Open sub-question:** whether `رسم تنمية` and `غرامة تأخير` (currently blank) require their own component types in `AD-07`'s deduction model or remain zero-capacity optional lines.

---

## 7. Egyptian and MENA ERP Approach — Confirmed Direction `[OWNER-CONFIRMED]`

The Owner has approved the following as the Egyptian and MENA market approach:

- **Contract-level IPC aggregation** (one certificate per period per contract, summing disciplines/groups).
- **Contract-level deductions applied once** on the summed total.
- **QS measurement separated from consultant certification** (uncertified claims remain visible).
- **Dual-layer variance governance** (`system_calculated_value` vs. `owner_certified_value` vs. `approved_value`) per `AD-06`.
- **VAT on gross work before retention/advance** for e-invoicing compliance (ETA in Egypt; ZATCA in Saudi Arabia — do not conflate).
- **Advance recovery and retention as separate balance-sheet items**, not revenue discounts.
- **Credit notes for negative IPC** rather than silent offsetting.

---

## 8. Next Steps for the Local Agent

1. **Do not treat the two screenshot contracts as one pilot chain** — register them as two separate `FD-08` owner-format examples.
2. **Lock Option A** for `approved_net_payable` = cash-due net, pending only final Finance sign-off on the bridge formula.
3. **Rewrite `DEC-03`** per VAT pricing basis (ex-VAT bridge vs. incl-VAT extraction) in the next revision of `PHASE2_IPC_PLAN.md`.
4. **Amend `DEC-01` and `AD-03`** to reflect the contract-level Owner Certificate aggregation model (per `FD-17`).
5. **Register FD-22 (تشوينات) and FD-23 (فروق أسعار)** as new manual-verified components in the Deductions Plan.
6. **Correct `تعلية` terminology** in all planning docs: it is the QS-layer `percent_retention`, not uncertified WIP and not a Commercial variance.
7. **Request higher-resolution crops** of: Image 2 handwritten labels, VAT % and advance % fields, and the electrical/mechanical totals page for `مستخلص ١٤` before recommending any final pilot rule.
8. **Do not present FD-07 as confirmed** until Finance signs off on the bridge formula and the single-invoice-per-aggregated-IPC question.

---

## 9. Explicit Prohibitions (Unchanged)

- Do not create code, DocTypes, JSON schema files, migrations, fixtures, tests, branches, issues, or pull requests.
- Do not execute site changes or the slab demonstration.
- Do not automatically create Sales Invoices or Variation Orders.
- Do not build a generic deduction engine or automated tax/GL engine.
- Do not use privileged service identity for IPC handoff.
- Do not use binary floating-point for financial certification.
- Do not allow uploaded consultant PDF to bypass Commercial approval.
- Do not allow editing of approved IPC.
- Do not silently merge VAT, retention, and advance into one "5%" parameter.

---

*Prepared as owner-reviewed evidence handoff. No repository file other than this new document is modified by this handoff.*
