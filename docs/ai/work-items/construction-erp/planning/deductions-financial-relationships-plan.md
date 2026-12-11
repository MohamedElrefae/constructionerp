# Phase 3 engineering review — IPC deductions, held funds and bank guarantees

**v2.1 · 9 December 2026 · Head of Engineering review of v2.0**

**Policy sign-off complete for Slices 3A–3C.** On 9 December 2026, the Owner approved D-01 through D-07 as recommended in v2.1. Commercial approved D-01 and Finance approved D-04 on the same date, completing policy sign-off for Slice 3A. Commercial and Finance also approved D-02 and D-03, completing Slice 3B policy sign-off. Finance, Commercial and Treasury approved D-05. Finance Controller and Treasury approved D-06 and D-07 on 9 December 2026, completing Slice 3C policy sign-off. Implementation and live pilot activation require separate authorization. The review baseline is Construction `develop` at `e83e3d5`. The last pilot report recorded both measurement and certification disabled. This review used local source and offline calculations.

The two sample certificates reconcile to the cent. The principal delivery risk is recording the same money twice as it moves from an approved certificate to a voucher. A deduction can be certified before it is booked to a receivable. A bank can reduce a guarantee before it returns the margin. The design below identifies the document that establishes each balance and the evidence required to move it.

**Engineering recommendation.** Take the FD-11 approval and payment controls through Slice 3A first, using the existing manual summary. Adopt contract-specific calculation rules in 3B after replaying two consecutive certificates. Introduce releases and bank events in 3C after Finance can reconcile each movement to a submitted voucher. Company-wide Egyptian Tax Authority (ETA) integration has its own future review.

## 1. Scope and existing decisions

This plan covers a contractor's interim payment certificate (IPC) from site measurement through commercial approval, invoice, collection and later release of security. It retains the v2.0 proposal for bilingual deduction types, project templates, cumulative and period rules, advances, letters of guarantee (LGs) and multiple held-fund pools. Sections 3–9 describe the proposed implementation of the policies recorded in §10. The Phase 2 decisions below govern the existing system.

- **DEC-01–04, DEC-10.** Finance creates and submits one active summary Sales Invoice per approved standalone IPC or contract certificate. Use the active invoice lock and disable rounded total. Attribute revenue by Project and Cost Center. Sales Invoice Item construction-detail fields stay empty and progress billing is off. Finance controls voucher submission.
- **DEC-05–08, AD-06–07.** Reconcile system, Owner and finally approved values separately. Show work, taxes, advance recovery, retentions and other contractual movements by component. Use Decimal and the frozen contract precision and rounding mode for IPC arithmetic.
- **FD-17.** A contract certificate freezes its BOQ Header membership, including zero-movement members. Calculate contract deductions once using its lead commercial profile. A standalone IPC owns its own deductions. Apply whole-certificate scope checks on reads and writes.
- **Approval history.** A commercial approval freezes the snapshot. Later corrections, supersessions and settlement reversals have their own dated records. Segregation of duties applies to administrators as well as operational users.

Decision history and pilot evidence are in the [Phase 2 master plan](PHASE2_IPC_PLAN.md), [Finance closure pack](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md), [FD-11 verification report](FD11_OWNER_CERTIFICATION_REVISION_VERIFICATION_2026-12-08.md), [pilot replay kit](FD11_PILOT_REPLAY_PREPARATION_KIT.md) and [synthetic rehearsal brief](FD11_SYNTHETIC_REHEARSAL_BRIEF_FOR_ONLINE_AGENT_2026-12-08.md).

## 2. Source baseline and compatibility contract

| Existing record | What the current checkout supports | Proposed change |
|---|---|---|
| [Contract Commercial Profile](../../../../../construction/construction/doctype/contract_commercial_profile/contract_commercial_profile.json) | One header-level profile with company, customer, contract reference, currency, VAT settings, rounding, policy links and effective dates. The only Layer 3 calculation mode is `Manual Verified Summary`. | Add effective-dated rule revisions and a template reference. The existing `deduction_mode` (`none` / `weighted`) governs item valuation separately. |
| [Advance Recovery Policy](../../../../../construction/construction/doctype/advance_recovery_policy/advance_recovery_policy.json) and [Retention Policy](../../../../../construction/construction/doctype/retention_policy/retention_policy.json) | Advance principal, opening recovery and ceiling. Separate initial and final retention policies with balances and release terms. | Seed new rules and pools from reconciled opening balances on an explicit cutover date. Keep the historical policy links. |
| [IPC Calculation](../../../../../construction/construction/doctype/ipc_calculation/ipc_calculation.json) and [IPC Contract Certificate](../../../../../construction/construction/doctype/ipc_contract_certificate/ipc_contract_certificate.json) | Separate approval paths, financial summaries, Finance stamps and approved hashes. Contract certificates own their member set and consolidated financial summary. | Extend both approval paths, Workbench actions and snapshot versions. Add rule lines to the financially authoritative parent. |
| [IPC Financial Summary](../../../../../construction/construction/doctype/ipc_financial_summary/ipc_financial_summary.json) and [IPC engine](../../../../../construction/services/ipc_engine.py) | The 17 names and directions below are the register and invoice bridge contract. The engine already implements manual summary arithmetic and invoice tie-out. | Roll up each period's detail to exactly one row per component. Pass the result through both existing validators. |
| [Invoice bridge](../../../../../construction/services/ipc_invoice_bridge.py) and [document hooks](../../../../../construction/hooks.py) | A submitted summary invoice is tied to the approved IPC. Payment Entry already participates in scope enforcement. FD-11 identified the missing IPC-specific approval and settlement validation. | Add settlement checks alongside native ERPNext validations and existing scope checks. |

| Canonical direction | Exact component names, grouped by writer |
|---|---|
| Derived from Layer 2 | `Gross Certified Work (Original)`, `Gross Certified Work (Variations)` (Addition), `Gross Certified Value (Total)` (Subtotal) |
| Pre-VAT period movements | `Stockpiled Materials (Net)`, `Materials Price Differences` (Addition, signed) |
| Tax charged | `VAT Added` (Addition) |
| Settlement deductions | `VAT Withheld`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Insurance / Social Insurance`, `Tax Withholding`, `Penalty / Liquidated Damages` (Deduction, non-negative magnitude) |
| Signed adjustments | `Commercial Adjustment`, `Other Deductions / Additions`, `Tax Adjustment / Reference` (Addition, signed) |
| Derived at close | `Approved Net Payable` (Net Total) |

Only the designated writer supplies a component. Reserve the two work rows, subtotal and net total for the engine. Finance-approved tax rules own the statutory rows. A utility charge of EGP 2,000 maps to `Other Deductions / Additions = -2000.00`. A retention of EGP 6,000 maps to `Initial Retention = 6000.00`. Both reduce cash due by their displayed magnitude. Use a single writer for each taxable-base input so the tax rule consumes the rolled-up base exactly once.

## 3. Flexible Per-Project Deduction Architecture

Each contract owns its rule schedule. An employer can require a deduction on every certificate, once a quarter, after a progress milestone or against specific evidence.

### 3.1 Master Registry: `Contract Deduction Type`

| Field | Purpose & Options |
|---|---|
| `deduction_code` / `deduction_name_en` / `deduction_name_ar` | Unique bilingual identifier (e.g., `INIT-RET` / `Initial Retention` / `ضمان أعمال (ابتدائي)`). |
| `accounting_class` | • **`Refundable / Releasable Held Fund`** *(Asset Receivable held until milestone/clearance/LG swap: Initial Retention, Final Retention, Social Insurance Held Pending Clearance, Municipality Clearing Deposit, Snag/Defect Holdback, Performance Cash Deposit)*<br>• **`Advance Amortization`** *(reduces Customer Advances Liability + may qualify for a bank reduction request)*<br>• **`Tax / Authority Remittance Clearing`** *(`20%` Direct VAT Remittance, `1%` WHT, `100%` Gov VAT Withholding, Stamp Duty Clearing)*<br>• **`Non-Refundable Backcharge / Expense`** *(Project Expense / Contra-Charge: Delay Penalty, Owner-Supplied Materials, Site Electricity/Water, Engineering Syndicate Stamps, Safety Violation Fine)*<br>• **`Contractual Addition`** *(Positive claim / price adjustment / `تشوينات` stockpiles / `فروق أسعار` price differences)* |
| `summary_bucket` (`Select`) | Maps to an eligible component and direction from §2 (e.g., `Initial Retention`, `Final Retention`, `Insurance / Social Insurance`, `Penalty / Liquidated Damages`, `Other Deductions / Additions`), with the rule detail retained for reconciliation. |
| `affects_taxable_base` (`Check`) | `1` ONLY for pre-VAT commercial adjustments (`Stockpiled Materials (Net)`, `Materials Price Differences`). Use **`0`** for all post-VAT settlement deductions/held funds/penalties under this bridge. |
| `is_releasable` (`Check`) & `lg_replacement_allowed` (`Check`) | Enables held-fund balance tracking and **`Contract Held-Fund Release`** (§6) + Cash-to-Bank-LG swap (`استبدال المحجوز بخطاب ضمان`). |
| `default_gl_account_role` | Links to the corresponding account role on `IPC Financial Account Profile` (§7.1). |

### 3.2 Reusable Presets: `Contract Deduction Template`

Company/Contract-type templates (e.g., *NUCA Gov Direct 14%*, *Pre-Jul-2025 Gov Decree 418 5.04%*, *Armed Forces Engineering Contract*, *Private Developer FIDIC*, *GCC FIDIC*) store pre-configured rule sets that clone directly into a project's `Contract Commercial Profile` and remain editable before profile activation (`approval_state = Active`).

### 3.3 Per-Contract Schedule: `Contract Deduction Rule` (Child Table on `Contract Commercial Profile`)

Every project/contract configures an **ordered** table of rules:

| Field | Options / Role |
|---|---|
| `rule_code` & `sequence` | Deterministic dependency ordering (e.g., `10: Stockpiles`, `20: Price Diff`, `30: Advance Recovery`, `40: Initial Retention`, `50: Final Retention`, `60: Social Insurance Holdback`, `70: Engineering Stamps`, `80: Delay Penalty / Backcharge`). |
| `deduction_type` | `Link → Contract Deduction Type`. |
| `calculation_method` | **`Cumulative-to-Date Delta`** *(Default — §4: compute cumulative `Total Till Now` and subtract `Prior Approved Cumulative`)* **\|** **`Period Movement`** *(compute on current period change only: statutory VAT transitions & one-off/periodic backcharges)*. |
| `trigger_cadence` | • **`Every IPC (Automated)`** — evaluates automatically on every regular certificate.<br>• **`Periodic / Scheduled`** — fires every *N*th IPC (`interval_ipcs = 3`), on specific calendar months (`interval_months`), or within `[effective_from, effective_to]`.<br>• **`Threshold / Progress Window`** — evaluates eligible progress within the interval between `start_after_progress_pct` (e.g., `10%` mobilization threshold) and `stop_after_progress_pct` (e.g., `80%` full-recovery target).<br>• **`Manual / Event-Driven`** — inactive unless Commercial/QS/Finance adds an amount on a specific IPC (penalties, owner-supplied rebar/cement backcharge, site utilities). |
| `formula_mode` | `Percentage of Base` \| `Tiered / Slab %` \| `Fixed Amount Per Trigger` \| `Manual Verified`. |
| `base_reference` | `Cumulative Certified Work (Total)` \| `Cumulative Taxable Gross Base` \| `Cumulative Post-Advance Work` \| `Period Certified Work (Total)` \| `Period Taxable Gross Base` \| `Period VAT Added` \| `Referenced Rule Output (e.g., VAT base)`. |
| `rate_pct` / `fixed_amount` | Decimal rate or amount (plus optional slab JSON for progressive recovery like `0–20% work: 0%`, `20–80% work: 20%`). |
| `cap_amount` / `cap_pct_of_contract` | Independent ceiling for this rule (`cum_cap = min(cap_amount, contract_value * cap_pct / 100)` when set). |
| `release_rule_summary` | For releasable held funds: release trigger (`Initial Handover`, `Final Handover + DLP`, `Social Insurance Clearance`, `Custom Multi-Tranche`), tranche percentages (e.g., `50% / 50%`), and `lg_replacement_allowed`. |
| `override_policy` | `Policy Assisted` (auto-populates `system`, allows audited Owner/Commercial override) \| `Policy Enforced` (locks formula unless dual Commercial + Finance exception signed). |
| `gl_account_override` | Optional project-specific GL `Account` overriding the Company default on `IPC Financial Account Profile`. |

### 3.4 Per-IPC Traceability: `IPC Deduction Line` → `IPC Financial Summary`

The standalone IPC or the consolidated contract certificate stores one `IPC Deduction Line` per triggered rule or manual event. A member IPC contributes only its item valuations. Each line records the following fields.

- `rule_code`, `deduction_type`, `summary_bucket`, `calculation_method`,
- `basis_amount_used`, `applied_rate_or_fixed`,
- **Cumulative Triple:** `prior_approved_cum_amount`, `system_cum_amount`, `owner_cum_amount`, `approved_cum_amount`,
- **Period Delta Triple:** `period_system_amount`, `period_owner_amount`, `period_approved_amount = approved_cum_amount − prior_approved_cum_amount` *(for Cumulative-to-Date Delta rules)*,
- **Audit & Pool Link:** `variance_amount`, `variance_reason_code`, `variance_reason`, `supporting_evidence`, `held_fund_pool` (for releasing balances cleanly later).

At activation, validate unique rule codes, compatible units and currency, positive intervals, ordered non-overlapping slabs, eligible bucket/sign pairs and dependencies on earlier rules. Use a stable contract and rule key across revisions. Treat an omitted cap as unbounded and an explicit zero cap as zero. Freeze the template revision, rule identifiers, rates, bases, sequence, GL roles and effective date in the approval snapshot. Keep each line’s variance and evidence even when two overrides cancel out in the same summary bucket. Editing a template affects future clones. A prospective rate change starts a new effective revision with an agreed opening per rule. Apply the new rate to eligible movement after its effective date, then add the frozen opening. Any authorized retrospective adjustment needs a separately approved amount and reason.

For an existing manual profile, Finance must reconcile the last approved summary, unrecovered principal and booked balances to individual opening rules/pools before conversion. An aggregate legacy balance can require a documented split. Finance signs the opening reconciliation before switching the profile to assisted mode. Seed each opening once by contract, rule and cutover reference. Existing approved documents continue to verify under their original hash version.

## 4. Cumulative calculation and period movements

Use the most recent effective approved predecessor (including the locked opening and governed forward adjustments). Bind the calculation to its identity, hash, currency and precision. Recheck that predecessor at approval so two drafts cannot both advance the same sequence. An Owner override in one period therefore becomes the opening for the next.

### 4.1 Calculation and approval

For a cumulative **percentage** rule $r$, express its rate as a fraction (15% = 0.15) and apply the cap after rounding. A fixed event or progressive slab uses its configured formula. An advance recovery is also bounded by the principal still available for recovery.

$$\text{Cum\_System}(r)_t = \text{ApplyCap}\Big(\text{Round}\big(\text{Base\_To\_Date}_t \times \text{Rate}_r\big),\; \text{Cap}_r\Big)$$
$$\text{Period\_System}(r)_t = \text{Cum\_System}(r)_t - \text{Prior\_Approved\_Cum}(r)_{t-1}$$

Commercial approval applies the same opening to the final amount under `AD-06`.

$$\text{Period\_Approved}(r)_t = \text{Cum\_Approved}(r)_t - \text{Prior\_Approved\_Cum}(r)_{t-1}$$

#### Item valuation and contract movements

1. **Layer 2 (Per BOQ Item):** Compute cumulative quantity $K_{\text{cum}}$ → cumulative rate-band gross $L_{\text{cum}}$ → cumulative progress deduction $N_{\text{cum}}$ → cumulative net certified work $P_{\text{cum}}$, then $\text{Period\_Approved\_Value} = P_{\text{cum}} - \text{Prior\_Approved\_Cum\_Value}$.
2. **Layer 3 — Cumulative Certified Work & Stockpiles:**
   - $\text{Cum\_Gross\_Work\_Now} = \sum \text{Item.Cum\_Approved\_Value}$ → $\text{Period\_Gross\_Work} = \text{Cum\_Gross\_Work\_Now} - \text{Prior\_Approved\_Cum\_Gross\_Work}$.
   - $\text{Cum\_Stockpiles\_Now}$ (`رصيد التشوينات حتى تاريخه`) → $\text{Period\_Stockpiles\_Net} = \text{Cum\_Stockpiles\_Now} - \text{Prior\_Approved\_Cum\_Stockpiles}$. When site teams incorporate materials into permanent works, the QS verifies the lower closing stockpile balance. Its negative period movement offsets work that now includes those materials.
3. **Layer 3 — Held Funds & Advance Amortization:**
   - Initial Retention, Final Retention, Social Insurance Held, Advance Recovery, and custom capped pools evaluate on cumulative bases to date and subtract **`Prior_Approved_Cum`**, with the closing amount bounded by the approved cap (`min(raw_cum, cap)`).
4. **Layer 3 — When `Period Movement` Method MUST Be Used (Hybrid Support):**
   - **Rate changes.** Use the contract's Finance-approved treatment for each effective period. If a change takes effect within a certificate, split the eligible work by effective date and retain both bases and rates. Preserve the earlier approved tax. For VAT-inclusive prices use the existing inclusive tie-out (embedded VAT and zero incremental VAT by default). VAT withholding uses the approved VAT movement. WHT uses its own configured base.
   - **Scheduled and manual events.** Key an occurrence by contract, rule and period or evidence reference. Inactive periods carry the prior cumulative amount with zero movement. Retries and replacement drafts must refer to the same occurrence. A threshold rule defines whether the percentage applies to excess above threshold or the whole eligible base. Apply the final eligible slice when a period crosses its upper bound.
   - **Corrections.** A signed stockpile movement can reduce a positive invoice base. If a negative delta would enter a non-negative deduction bucket, retain the signed calculation and route it to Finance for a governed forward adjustment or pool release. A negative supply base follows D-03. Keep the original value, tax treatment and disposition traceable.

5. **Multi-Header Consolidation (`FD-17`):** Under `IPC Contract Certificate`, cumulative BOQ item totals across all member headers (`SA`, `TA`, `TB`) are summed **first** into consolidated $\text{Cum\_Gross\_Work\_Now}$ before running any `Contract Deduction Rule`, preventing double recovery of advances or caps.

### 4.2 Cumulative-First Multi-Period Worked Walkthrough (`0.00` Tolerance)

**Illustrative contract terms.** Regime C contract (`14%` VAT, `20%` direct VAT remittance, `1%` WHT), Contract Advance `200,000.00` backed by Advance Bank LG `200,000.00` (`25%` Cash Margin = `50,000.00`). Active flexible rules:

- *Rule 10 (`Cumulative-to-Date Delta`):* Stockpiled Materials `تشوينات` (`affects_taxable_base = 1`)
- *Rule 20 (`Cumulative-to-Date Delta`):* Materials Price Differences `فروق أسعار` (`affects_taxable_base = 1`)
- *Rule 30 (`Cumulative-to-Date Delta`):* Advance Recovery `15%` of `Cum_Gross_Work`, cap `200,000.00` (qualifies for a bank reduction request)
- *Rule 40 (`Cumulative-to-Date Delta`):* Initial Retention `5%` of `Cum_Gross_Work` (Pool 1 — Initial Handover)
- *Rule 50 (`Cumulative-to-Date Delta`):* Final Retention `5%` of `Cum_Gross_Work` (Pool 2 — Final Handover +1yr)
- *Rule 60 (`Cumulative-to-Date Delta`):* Social Insurance Held Pending Clearance `1%` of `Cum_Taxable_Base` (Pool 3 — Social Insurance Clearance)
- *Rule 70 (`Period Movement`, Manual/Event):* Site Utilities Backcharge (`Non-Refundable Expense`, cash-only post-VAT)

| Component / Balance (`EGP`) | `IPC-000` (Opening Locked Cum) | `IPC-001` Total Till Now | `IPC-001` Period (`Now − IPC-000`) | `IPC-002` Total Till Now | `IPC-002` Period (`Now − IPC-001`) |
|---|---:|---:|---:|---:|---:|
| **Gross Certified Work (Original + Var.)** | `400,000.00` | `500,000.00` | **`+100,000.00`** | `620,000.00` | **`+120,000.00`** |
| **Stockpiled Materials Balance (`تشوينات`)** | `0.00` | `10,000.00` | **`+10,000.00`** | `4,000.00` *(consumed)* | **`-6,000.00`** |
| **Materials Price Differences (`فروق أسعار`)** | `0.00` | `5,000.00` | **`+5,000.00`** | `5,000.00` | **`0.00`** |
| *Derived: Taxable Base (`Inv. net_total`)* | *`400,000.00`* | *`515,000.00`* | *`115,000.00`* | *`629,000.00`* | *`114,000.00`* |
| **VAT Added (`14%`, Period Movement)** | *Legacy settled* | — | **`+16,100.00`** | — | **`+15,960.00`** |
| *Derived: `Sales Invoice.grand_total`* | *Blocked (`IPC-000`)* | — | **`131,100.00`** | — | **`129,960.00`** |
| **Advance Recovery (`15%` Cum Work)** | `60,000.00` | `75,000.00` | **`(15,000.00)`** | `93,000.00` | **`(18,000.00)`** |
| **Pool 1: Initial Retention (`5%` Cum Work)** | `20,000.00` | `25,000.00` | **`(5,000.00)`** | `31,000.00` | **`(6,000.00)`** |
| **Pool 2: Final Retention (`5%` Cum Work)** | `20,000.00` | `25,000.00` | **`(5,000.00)`** | `31,000.00` | **`(6,000.00)`** |
| **Pool 3: Social Insurance Held (`1%` Cum Tax Base)** | `4,000.00` | `5,150.00` | **`(1,150.00)`** | `6,290.00` | **`(1,140.00)`** |
| **VAT Withheld (`20%` of Period VAT)** | — | — | **`(3,220.00)`** | — | **`(3,192.00)`** |
| **Tax Withholding (`1%` of Period Tax Base)** | — | — | **`(1,150.00)`** | — | **`(1,140.00)`** |
| **Site Utilities Backcharge (`Period Event`)** | `0.00` | `0.00` | `0.00` | `2,000.00` | **`(2,000.00)`** |
| *Derived: Total Settlement Deductions* | — | — | *`30,520.00`* | — | *`37,472.00`* |
| **`Approved Net Payable` (Cash Due)** | **Blocked (`IPC-000`)** | — | **`100,580.00`** | — | **`92,488.00`** |
| **LG face after bank endorsement** | `140,000.00` | `125,000.00` | `-15,000.00` LG | `107,000.00` | `-18,000.00` LG |
| **Margin after confirmed bank refund (`25%` example)** | `35,000.00` | `31,250.00` | `+3,750.00` cash | `26,750.00` | `+4,500.00` cash |

**Voucher reconciliation (EGP).** Parentheses in the table show the effect on cash due. The final margin row shows the cash returned by the bank in each period.

- **`IPC-001`:** `SI Grand Total (131,100.00) − Advance Allocation (15,000.00) = Open AR (116,100.00)`. `Payment Entry`: Cash `100,580.00 + Initial Ret 5,000.00 + Final Ret 5,000.00 + Social Ins 1,150.00 + VAT Withheld 3,220.00 + WHT 1,150.00 = 116,100.00`. A separate bank credit in this example returns `3,750.00` unrestricted cash back from `Margin with Banks`.
- **`IPC-002`:** `SI Grand Total (129,960.00) − Advance Allocation (18,000.00) = Open AR (111,960.00)`. `Payment Entry`: Cash `92,488.00 + Initial Ret 6,000.00 + Final Ret 6,000.00 + Social Ins 1,140.00 + VAT Withheld 3,192.00 + WHT 1,140.00 + Utilities Backcharge 2,000.00 = 111,960.00`. A separate bank credit returns `4,500.00` unrestricted cash back from `Margin with Banks`.
- **Additional bridge cases:** Regime B (`36% × 14% = 5.04%` on `45,625.00` → `SI 47,924.50`, cash due `37,883.35`) and `FD-12` Zero-Cash Tax Invoice (`50,000.00` + `14%` VAT `7,000.00` = `57,000.00` SI offset by `25,000` advance + `5,000` retentions + `1,900` tax withholdings + `25,100` delay penalty → `0.00` cash due, `Sales Invoice` still mandatory).

---

## 5. Advance Payment & Bank Letter of Guarantee (`LG`) Treasury Module (Egypt & Gulf Market Model)

### 5.1 ERPNext and the bank as sources of record

ERPNext already provides a `Bank Guarantee` with bank number, beneficiary, project, validity, amount, margin and charges. Use one native instrument per guarantee. The installed Desk form defaults a provided guarantee to a Purchase Order and displays a supplier. For a guarantee issued to an employer, the construction form must capture the customer/beneficiary and validate the native instrument link without requiring a fictitious purchase order. The proposed `Contract Bank Guarantee` is a one-to-one construction extension linking it to facilities, rule schedules, amendments and cash evidence. Capture original instrument facts once and derive current exposure from endorsed events. Treasury records the margin, commission frequency and reduction terms from the actual bank advice. [ERPNext Bank Guarantee documentation](https://docs.frappe.io/erpnext/bank-guarantee)

### 5.2 New Treasury DocTypes

1. **`Bank Credit Facility` (`BCF-{#####}`):**
   - Company + Issuing Bank + Facility Reference (`تسهيل خطابات الضمان`).
   - `total_lg_facility_limit`, `utilized_lg_exposure` (auto-summed from active LGs), `available_lg_capacity`, `default_cash_margin_pct`, `default_quarterly_commission_pct`.
   - Enforces credit-limit alert/check before issuing a new LG or expanding an existing guarantee.

2. **`Contract Bank Guarantee` (`CBG-{#####}`):**
   - **LG Category (`lg_type`):** `Bid Bond (ابتدائي)` | `Performance Bond (نهائي)` | `Advance Payment Guarantee (دفعة مقدمة)` | `Retention Guarantee (ضمان محجوزات)`.
   - **Contract & Cost Links:** unique native `Bank Guarantee` link, `company`, `project`, `cost_center`, `customer` (beneficiary), `boq_header`, `commercial_profile`, `issuing_bank`, `bank_credit_facility`, `bank_lg_number`, `currency`.
   - **Amounts & Margin (original terms read from the linked instrument):** `original_face_value`, `current_active_face_value`, `cash_margin_pct`, `initial_cash_margin_amount`, `current_cash_margin_held`, `cash_margin_account` (`Margin with Banks`), `bank_account` (funding account).
   - **Timeline & Renewal:** `issue_date`, `expiry_date`, `alert_days_before_expiry` (e.g., `30` days), `commission_rate_pct_per_quarter`, `cumulative_commissions_charged` (rolled up to project cost ledger), `status` (`Draft | Issued | Partially Reduced | Extended / Renewed | Released / Returned | Liquidated`).
   - **Integration Links:**
     - If `Advance Payment Guarantee`: links `advance_recovery_rule` / `Advance Recovery Policy` + enables **Progressive Reduction**.
     - If `Retention Guarantee`: links `Contract Held-Fund Release` (§6) replacing held cash retention.
   - **Private Evidence & Audit:** `lg_scan_pdf` (`validate_private_pdf_attachment`), `lg_scan_sha256`.

3. **`Contract LG Amendment` (`CLGA-{#####}` — Sub-Document / Event Log):**
   - Captures every bank-confirmed lifecycle event atomically (`FOR UPDATE NOWAIT` on `Contract Bank Guarantee` and `Bank Credit Facility`):
     - `Issuance` · `Quarterly Renewal / Extension` · `Progressive IPC Reduction` (`linked_ipc` / `linked_contract_certificate`) · `Cash Margin Release` · `Full Release / Return of Original LG` · `Employer Liquidation (Call)`.

### 5.3 Treasury events and voucher treatment

| Trigger and evidence | Treasury movement | Finance action |
|---|---|---|
| Issuance advice, facility and bank debit | Consume the endorsed exposure in the facility currency. Record margin actually immobilized. | Debit restricted bank margin and project issuance fees as applicable, credit operating bank for the debit advice. Link the submitted voucher. |
| Extension or renewal with bank advice | Revise expiry and fee basis. Alert Treasury before the next contractual expiry. Expiry alone leaves exposure open pending bank confirmation. | Debit project renewal expense and credit bank for confirmed fees, subject to Finance's approved fee treatment. |
| IPC approved with advance recovery | Record a pending reduction request. For the example's one-for-one guarantee, eligible unrequested face is `max(0, endorsed face − required cover on remaining principal − outstanding request amounts)`. Bound the request by eligible unapplied recoveries. Use the instrument's terms for other coverage ratios or floors. | Approval creates no cash entry. Treasury reconciles a reversal of advance recovery against outstanding requests and any need to reinstate cover. |
| Bank endorses a reduction or return | Reduce face and facility exposure by the endorsed amount. Track a partial approval and any pending remainder separately. | Record margin still held until a bank advice confirms its refund. Debit operating bank and credit restricted margin for the actual refund. |
| Employer calls the guarantee | Record called amount, residual exposure, margin applied and any bank-funded shortfall from the bank advice. | Finance approves the loss or recoverable claim and credits the documented funding sources. Reconcile residual balances before closure. |

Use the bank event reference as a unique posting key per instrument. Lock the instrument and shared facility before recalculating capacity on issue, increase or reduction. Keep currency and conversion evidence for foreign-currency facilities. Each voucher or reversal references its originating event. D-06 governs disclosure of face value. D-07 governs the margin account.

### 5.4 Advance cash receipt and VAT timing

Voucher 0 records the original advance against the customer and project (debit bank, credit the Finance-approved customer advance account). It may precede the first IPC. Later allocation against the approved invoice reduces outstanding AR under §7.2. Store `advance_vat_timing` on the approved commercial profile as the single source for receipt taxation and later IPC offset. Finance confirms the treatment before enabling it. The tax document and ETA payload belong to the deferred integration in §7.3.

## 6. Generic Multi-Pool Held-Fund Release Workflow (`Contract Held-Fund Release`)

Instead of hardcoding release logic for only two retentions, Phase 3 introduces **`Contract Held-Fund Pool`** (trackable balance per `Refundable / Releasable Held Fund` deduction rule on a contract) and **`Contract Held-Fund Release`** (`CHFR-{#####}`).

### 6.1 Supported Release Pool Examples

1. **Initial Retention (`ضمان أعمال ابتدائي`):** Released at Taking-Over Certificate / `تسليم ابتدائي` (e.g., `50%` or `100%` of Initial Retention pool).
2. **Final Retention (`ضمان نهائي`):** Released after +1-year Defects Notification Period + Final Handover (`تسليم نهائي`) + clearance letters.
3. **Social Insurance Held Pending Clearance (`تأمينات مقاولات محتجزة لحين المخالصة`):** Released incrementally or upon attaching Social Insurance Authority clearance certificate (`مخالصة التأمينات الاجتماعية`).
4. **Municipality / Utility / Defect Snag Holdbacks:** Contract-specific refundable deposits released upon clearing specific technical/authority conditions.

### 6.2 Pool balance, approval and settlement

Track four amounts per contract, currency and pool: opening booked balance, newly booked withholdings, settled releases/offsets, and approved reservations still awaiting settlement. The available amount equals opening booked balance + subsequent net posted withholdings − subsequent net settled releases/offsets − active reservations. Also display the certified amount awaiting booking. Finance can release a balance once the receivable exists in the ledger.

| Settlement path | Eligibility and authorization | Entry on actual settlement |
|---|---|---|
| Cash release | Commercial confirms the handover or clearance and Finance verifies the amount. A clearance can authorize several partial tranches. | Debit bank and credit the pool receivable for the cash received. |
| Defect offset or forfeiture | Record the accepted charge, evidence and offset against the named pool. Allow a split between cash and forfeiture. | Debit approved expense/contra account for the offset and bank for actual cash. Credit the pool receivable for their sum. |
| Cash against a retention LG | Reserve unused cover on an endorsed retention LG for the same beneficiary, company, contract and currency. Require permission on the pool and verify coverage dates and employer acceptance. | On receipt, debit bank and credit the pool receivable. Keep the LG exposure until a bank-confirmed reduction or return. |

A release may span multiple tranches. Each tranche has its own approved amount and voucher allocation. Use a Finance-reviewed Payment Entry where the native document supports the posting, or a balanced Journal Entry against the named pool. Settlement of a previously booked receivable creates no further revenue invoice.

### 6.3 Lifecycle and concurrency

Preparer submits private supporting evidence. Finance verifies it. A distinct Commercial approver authorizes the amount. Server-side scope and role checks apply at each step. Reserve the amount atomically on approval, locking the pool rows in stable order and the linked LG capacity when applicable. Voucher submission consumes the reservation once. Cancelling an unpaid approval frees its reservation. Reversing a posted voucher restores the receivable and reopens its reservation if the approval still stands. Preserve the original voucher and reversal links. Reconcile the pool ledger to its GL account by project, currency and posting date.

## 7. Option-1 GL Mapping, `Payment Entry` Gate (`F-03`) & Future ETA Boundary

### 7.1 Company account mapping in `IPC Financial Account Profile`

Maps standard accounting roles per `Company` (avoiding hardcoding account names and supporting project-level `gl_account_override` on `Contract Deduction Rule`):

- `contract_receivable_account` (AR), `summary_revenue_account` (Income), `summary_billing_item` (non-stock `IPC-CONTRACT-WORKS`), `output_vat_payable_account`,
- `customer_advances_liability_account`, **`margin_with_banks_account`**, **`bank_lg_commissions_expense_account`**, with guarantee face exposure reported under D-06,
- `default_initial_retention_receivable`, `default_final_retention_receivable`, `default_social_insurance_held_account`, `vat_direct_remittance_clearing_account`, `withholding_tax_receivable_account`, `penalty_expense_account`, `backcharge_recovery_account`.
- Validate company, currency, posting account, dimensions and effective mapping before Finance submits the voucher. Check the existing DEC-04 dimension setup with a summary invoice. Configuration also needs a project charge account and a receivable account for each active pool.

### 7.2 Payment Entry gate and Option-1 settlement (F-03)

1. **Classify each reference.** Resolve the submitted Sales Invoice to its standalone IPC or contract certificate using the existing invoice link and lock. For IPC settlement validate company, party, project, currency and document scope. Apply the contract advance workflow to a new, unallocated Voucher 0 and the approved pool-release workflow to Voucher 4. Ordinary non-IPC references retain their native payment path.
2. **Verify approval.** Validate on save and repeat under lock before submission. Require `Commercial Approved`, a valid approved snapshot, Finance verification of the approved financial content, and the D-04 posting date. Exclude opening certificates. For pre-3A approvals that lack the new Finance hash, verify their original snapshot version and obtain a linked Finance attestation against that exact hash before first new settlement. Preserve historical signatures.
3. **Allocate once.** For each invoice and currency reconcile `grand total = applied advance + attributable cash + signed non-advance settlement deductions + remaining AR`. At final settlement, remaining AR and each approved component's unsettled balance must equal zero. Each partial allocation must fit both its approved component and remaining native outstanding. Use ERPNext's posted allocations, including Payment Reconciliation, for the advance. A recovered advance appears once in that identity. Validate later allocation/unreconciliation at its accounting entry point as well as Payment Entry submission.
4. **Attribute each deduction.** Native Payment Entry deduction rows carry account, cost center and amount at voucher level. Add explicit invoice/component allocation detail for mixed or multi-invoice payments. Verify the shares sum to the native deduction row and preserve each reference's cash allocation. If allocation detail is unavailable, require a separate voucher for the ambiguous IPC settlement. Identify exchange differences by their native accounting role and reconcile document and company currency separately.
5. **Post and reverse.** The proposed settlement button fills only the unpaid eligible lines. Finance submits. Serialize submissions against the same invoice, lock invoices and certificate parents in stable name order within each type, then re-read native outstanding and posted allocations. Keep BOQ Header outside the accounting lock path. A lock conflict rolls back all allocations and returns a retriable conflict to Finance. A retry reuses the voucher/reference/line identity. A cancellation reverses exactly its allocations and may reopen AR. For a zero-cash IPC use a balanced, invoice-referenced non-cash settlement via a Finance-reviewed Journal Entry for any residual after advance allocation. The installed Payment Entry controller requires nonzero paid and received amounts. Apply the same approval, component, outstanding and cancellation checks to that Journal Entry. Confirm AR and Payment Ledger together in the pilot.

### 7.3 Interface to the deferred Egyptian ETA and company-wide tax plan

Phase 3 supplies the approved certificate identity and hash, company, customer, currency, VAT-inclusive flag, effective regime/rate and dates, work, signed stockpiles, price differences, tax base, VAT charged/withheld, advance treatment, cash-only deductions and source invoice references. Preserve the period splits and pre-cutoff evidence used by Finance. A contract renewal or variation exceeding the contract's recorded limit triggers Finance review of the effective treatment.

The future company-wide design owns government and private submissions, regime encoding, invoice UUIDs and signatures, tax point, supply-reversal credit notes, purchase/subcontractor input VAT and WHT Form 41. The closure pack records the Owner's operational Q1–Q6 decisions and the outstanding advisor confirmation for live ETA encoding. Amounts and rates in §4 are acceptance fixtures. Negative IPC invoicing stays disabled pending that separate decision. [Phase 2 Finance closure pack](PHASE2_IPC_TAX_FINANCE_CLOSURE_PACK.md)

## 8. FD-11 approval controls for both certificate paths

| Gap | Engineering requirement | Acceptance evidence |
|---|---|---|
| F-01 · External certificate | Make the external PDF, its reference and external certification date optional in both Workbench and service transitions. Always require the internal approval record. If supplied, bind the private PDF to the record, validate its contents and freeze its SHA-256. | Complete an internal-only approval and an approval with external evidence. Reject an invalid or changed attachment. |
| F-02 · Finance verification | Add `finance_verification_hash` alongside `finance_verified_by/on` and stamp regular IPCs before Owner submission. Hash the effective financial content, member set, quantities, values, component details and applicable rule version. Exclude the stamp itself. Invalidate it on relevant edits and verify the final hash again at Commercial approval. | An Owner quantity or amount edit invalidates the previous verification. An independent Finance user can reverify the revised content. |
| F-03 · Payment approval | Implement the invoice-backed gate in §7.2 against the manual summary in 3A. Extend the same allocations with rule/pool detail as 3B and 3C arrive. | Pre-approval and backdated settlements fail. Two partial receipts, an advance allocation, cancellation and reissue reconcile. |
| F-04 · Quantity audit | Freeze `system_calculated_qty`, `owner_certified_qty` and `approved_qty` with Owner–system and approved–system variances. Preserve `variance_qty`, which currently compares the certified quantity to the submitted cumulative quantity. Synchronize approved quantity to the carried-forward certified quantity. Require reason and evidence for variances. | An Owner adjustment changes the approved opening of IPC-002 and leaves the original system figure visible. |
| F-05 · Identity | Capture the authenticated internal recorder and timestamp. When an external person certifies, capture name, role, channel and available reference. Mark the internal-only path explicitly under D-01. | The audit distinguishes an internally recorded external response from an internal-only review and identifies the accountable user in each. |
| F-06 · Protected fields | Extend the existing name-scoped IPC and contract-certificate transition guards to protected child values, quantities, summary rows and verification fields. Enforce validation on both parent controllers and their service paths. | Desk and API writes outside the governed service cannot change protected values. Normal authorized transitions succeed. |

Retain the existing workflow statuses and four distinct duties (preparation, QS verification, Finance verification and Commercial approval). Extend the existing snapshot verifier by version for new financial fields. The FD-11 report also records F-07–F-10 on workflow mapping, plan amendments and Exhibit D. Include the approved cumulative quantity in the replay exhibit and use its six-check scorecard. [FD-11 verification and acceptance checklist](FD11_OWNER_CERTIFICATION_REVISION_VERIFICATION_2026-12-08.md)

## 9. Delivery sequence and evidence required

| Slice | Deliverable and dependency | Evidence for acceptance |
|---|---|---|
| **3A · FD-11** | The Owner authorized implementation on 9 December 2026. The Construction working tree contains the approval, legacy verification and invoice-backed settlement controls for standalone and contract IPCs. The controls use the Phase 2 manual summary and Finance-approved component mapping. | The authorized live synthetic rehearsal ran on `v16.localhost` on 10 December 2026. It settled IPC-001/002 with zero register mismatches. Real-contract acceptance requires the 20-case FD-11 replay with the actual customer, project, contract and opening ledger, locked BOQ, accounts, tax template, billing item and four scoped users. |
| **3B · Rule calculation** | Policy sign-off for D-02 and D-03 is complete. The Owner authorized implementation on 10 December 2026. Implement types, templates, effective-dated rules, openings, line audit, summary rollup and the regime-change review. Prove the manual-to-assisted cutover before activating a schedule. | Reproduce §4.2 at EGP 0.00 difference for each financial component on both consecutive certificates. Exercise an Owner override, inclusive VAT, an intra-period rate change, cap/threshold crossing, skipped and repeated events, negative stockpiles, a negative deduction delta and multi-header aggregation. Verify historical hashes and reject an unbalanced opening split. |
| **3C · Treasury** | Policy sign-off for D-05 through D-07 is complete. The Owner authorized implementation on 10 December 2026 in two stages. First implement held-fund pools, reservations, cash releases and defect offsets. Then implement bank facilities, guarantee events, margin, and cash releases against accepted retention guarantees. | The synthetic live pilot ran on `v16.localhost` on 11 December 2026. Separate sessions proved the reservation, shared-cover and settlement races; retry/cancel/post and the pool ledger reconciled. Issuance to a customer without a purchase order, partial endorsement with delayed margin refund, an employer call, expiry without memo GL, capacity blocking and advance reduction from an approved IPC recovery passed. A fresh applied-schedule fixture closed the ordinary booked-vs-certified path: two rules sharing one canonical bucket/account stream, two native certificates/invoices, four native settlement vouchers with `IPC-COMPONENT`/`IPC-RULE` detail, exact per-rule caps, a release/reversal/cancellation and fail-closed absent/ambiguous detail all passed (38/38 checks). A second fresh fixture then proved one native mixed-invoice Payment Entry with explicit invoice/component/rule deductions, exact independent pool balances, and a native all-non-cash (Defect Offset) settlement/reversal with no bank cash (34/34 checks). A read-only recheck also classifies the retained 3B component-only stream exactly. Both authored live suites re-ran after the final booking fix. Mixed-invoice and all-non-cash still need real-contract evidence; the settled-cover retirement policy remains open. |
| **3D · ETA dependency** | Hand approved commercial and tax-base facts to the future company-wide design. | Separate Owner, Finance and tax review governs activation of statutory submission and negative invoicing. |

Before each implementation slice, retain the existing repository checks for schema drift, AI context/JS, offline tests, SQL suppressions, Semgrep review, localization and pre-commit. Record the candidate commit, executed cases and monetary differences with the replay. A failed assisted-mode comparison returns future drafts to manual verification. Preserve already approved snapshots and reverse posted vouchers through their native cancellation path.

## 10. Decision register and sign-offs

**Owner decision · 9 December 2026 · v2.1.** “I approve D-01 through D-07 as recommended.”

**Departmental decision · 9 December 2026 · v2.1.** “I approve D-01 as Commercial and D-04 as Finance.”

**Departmental decision · 9 December 2026 · v2.1.** “I approve D-02 and D-03 as Commercial and Finance.”

**Departmental decision · 9 December 2026 · v2.1.** “I approve D-05 as Finance, Commercial and Treasury.”

**Departmental decision · 9 December 2026 · v2.1.** “I approve D-06 and D-07 as Finance Controller and Treasury.”

| ID and subject | Disposition approved by Owner | Departmental sign-off status, slice and acceptance evidence |
|---|---|---|
| **D-01 · External Owner identity** | Adopt the internal recorder plus external identity fields when external certification occurs. The recorder owns the entry and the existing four-duty workflow remains usable for an internal-only certificate. | Commercial approved 9 December 2026 (3A). Review one audit record for each path. |
| **D-02 · Default calculation mode** | Keep existing profiles manual. Default new profiles with a validated, activated schedule to Policy Assisted. Without a complete schedule use Manual Verified Summary. Make Policy Enforced an explicit contract choice with a recorded Finance and Commercial exception process. | Commercial and Finance approved 9 December 2026 (3B). Compare two assisted certificates against their manually verified results. |
| **D-03 · Negative stockpile or supply base** | Accept signed stockpile consumption. A negative stockpile can still leave a positive invoice base, as in IPC-002. If the whole supply base is negative, preserve the signed base, classify the cause and route to Pending Reconciliation. With negative invoicing disabled, use a linked carry-forward for a Finance-approved supply reversal, consume it once, and carry its tax regime with it. Cash-only penalties use the settlement path. | Commercial and Finance approved 9 December 2026 (3B). Trace one positive-base case and one negative-base carry through the next IPC. Finance confirms the tax disposition before release. |
| **D-04 · Payment date** | Require final Commercial approval at submission and a settlement posting date on or after the approval date in the site's timezone. For same-day posting, re-read the committed approval before submitting. Preserve the actual original date of an unallocated advance. | Finance approved 9 December 2026 (3A). Demonstrate prior-day rejection, same-day payment after approval and a pre-IPC advance later allocated. |
| **D-05 · Held-fund settlement** | Support cash, documented defect offset and cash against an accepted retention LG. Separate eligibility evidence, approval reservation and actual settlement. Each tranche consumes a booked pool balance once. | Finance, Commercial and Treasury approved 9 December 2026 (3C). Match each path, including a split cash/offset, to its voucher and residual pool balance. |
| **D-06 · LG memo entries** | Use the guarantee subledger and exposure disclosure report by default (`القيود النظامية` disclosure). Defer the optional company-level memo posting until Finance demonstrates the intended accounts and reporting treatment. A pair of ordinary asset/liability entries would increase both balance-sheet totals. | Finance Controller and Treasury approved 9 December 2026 (3C). Compare face exposure, trial balance and published balance sheet for issue, reduction and return before enabling any memo posting. |
| **D-07 · Margin with Banks** | Use a dedicated restricted deposit asset tagged to project. Finance chooses current or non-current presentation from the restriction and expected release. Credit that account only for evidenced cash returned or margin applied to a call. | Finance Controller and Treasury approved 9 December 2026 (3C). Trace a bank debit, a partial refund and a continuing restriction through the project ledger and statement. |

### Slice 3A implementation review · 10 December 2026

- The posted-advance checks use ERPNext’s invoice-linked Payment Ledger Entry and match order-backed advance evidence through the native voucher references. Partial reconciliation preserves prior allocations and their evidence. Native unreconciliation removes references for the selected invoice and voucher, and the reversal follows that scope. Settlement evidence is writable through the governed service.
- Independent review verified 491 offline tests, 94 subtests, 232 JavaScript tests, all 12 context checks, and the schema, SQL suppression and scope metadata checks. The offline evidence includes the regression for direct evidence creation and edits.
- The local source localization check found no missing strings. The check still reports the local Frappe checkout’s divergence from the pinned vendor commit.

### Slice 3A live pilot record · 10 December 2026

- The synthetic standalone replay locked IPC-000 and carried approved quantities and values from IPC-001 into IPC-002. Both invoices settled to EGP 0.00 open receivables with EGP 3,438,360.00 total cash and zero register mismatches. The first replay recorded 17 passes, two partial cases and one uncovered case. The follow-ups tested advance reapplication after partial cash, draft-total protection, a new IPC-000 audit and MariaDB lock contention using two connections.
- Seven additional rollback-safe live tests passed, including a consolidated two-certificate replay, both native foreign-currency receivable modes, all five immutability checks, scoped register access and an invoice-referenced non-cash Journal Entry after advance allocation. The Journal Entry settled a mapped retention component and left the approved cash balance outstanding. This test covers the non-cash posting path. The last independent checkout run passed 496 offline tests, 94 subtests and 232 JavaScript tests.
- Real FD-11 acceptance remains open. The actual opening invoiced and collected balances and the two consecutive contract IPCs were unavailable. The synthetic IPC-002 also excluded the EGP 10,000.00 positive Commercial Adjustment. Finance and Commercial must determine its accounting treatment before accepting that case. The pilot flags were restored and the retained synthetic approval hashes were unchanged.
- The reports and evidence are stored locally outside Git under `fd11-rehearsal-2026-12-10`. The follow-up reports supplement the original scorecard and identify which checks used separate synthetic fixtures.

### Slice 3B implementation review · 10 December 2026

- The Construction working tree contains the deduction engine, templates, effective-dated schedules, cutover and parity checks, and standalone and consolidated Workbench workflows. The activation record binds the Finance-reviewed opening split and two consecutive benchmark periods to the schedule. Policy Enforced requires distinct Commercial and Finance attestations. Cutover and carry records use governed state changes, and once-only rules check occurrences across the approved certificate chain.
- The §4.2 replay matched each manual summary component at EGP 0.00 difference. Cash due was EGP 100,580.00 and EGP 92,488.00. Offline checks covered rule and quantity overrides, caps, timing, historical hashes, and negative supply carries through the invoice and settlement paths. The carry changes the invoice base once. Legacy tax adjustments retain their historical settlement treatment.
- The offline suite passed 542 tests and 94 subtests. Context checks passed 12 of 12, including 233 JavaScript tests. The Arabic catalog validates and the source scan reports zero missing messages. The deployed localization manifest and freshness evidence still refer to the previous catalog, and the local Frappe checkout differs from the pinned vendor commit.
- The Owner authorized the Slice 3B live pilot on `v16.localhost` on 10 December 2026, including migration, schedule activation and the Desk replay. The pilot schedule must pass component-by-component parity before activation. Finance supplies the dated splits for intra-period VAT. A carry with tax treatments that cannot be represented by a single rate requires Finance disposition. The EGP 10,000.00 positive Commercial Adjustment and real-contract FD-11 acceptance remain open.

### Slice 3B live pilot record · 10 December 2026

- The migrated `v16.localhost` site activated synthetic Policy Assisted profile `CCP-BOQ-2026-11956` through cutover `CDC-11964`. Two consecutive approved Desk certificates matched every §4.2 financial component at EGP 0.00 difference. Cash received was EGP 100,580.00 and EGP 92,488.00. Both invoices were paid in full, with EGP 0.00 open receivables and zero register mismatches. The deliberate parity failure returned its test profile to manual mode.
- Desk testing verified draft recalculation and Finance re-verification after an edit. Blank, explicit-zero and positive caps survived save and reopen. New schedule fingerprints bind the advance principal limit. Changing it invalidated a pending cutover and exception during live testing. The applied pilot schedule and both approved certificate hashes still verify. The temporary pilot accounts were disabled and their sessions invalidated after replay. Site-wide measurement and certification flags were restored.
- Independent checkout checks passed 555 offline tests, 94 subtests, 12 context checks and 233 JavaScript tests. The translated source catalog has no missing entries. The localization gate still reports stale deployment evidence and manifest hashes and a divergence from the pinned Frappe commit. The historical localization evidence also requires separate review.
- Private evidence is retained under `fd11-rehearsal-2026-12-10`, including the live pilot, cap persistence and principal binding reports. The synthetic replay establishes the technical pilot result. Real-contract FD-11 acceptance and disposition of the EGP 10,000.00 positive Commercial Adjustment remain open.

### Slice 3C stage-two implementation review · 10 December 2026

- The working tree contains the stage-two treasury implementation: `Bank Credit Facility` (company/bank/currency limit), `Contract Bank Guarantee` (one-to-one native instrument link, customer beneficiary, four categories, no supplier or purchase order), `Contract LG Amendment` (hash-chained bank-confirmed event ledger) and `Contract LG Reduction Request`. Guarantee exposure is recomputed from live documents under facility and guarantee locks before each issue; margin is recomputed from the latest posted event. The four categories are Bid Bond, Performance Bond, Advance Payment Guarantee and Retention Guarantee.
- Issuance, renewal/extension, bank-endorsed reduction, confirmed cash-margin refund, full return, employer call and expiry-only reminder are separate events. A face endorsement cannot move margin; a margin refund cannot move face. A call records the called amount, the margin actually applied and the bank-funded shortfall from the advice. Expiry records a reminder and leaves exposure open. Advance reduction requests are bounded by the written cover ratio/floor, remaining advance principal, eligible unapplied recoveries and outstanding requests.
- Finance-reviewed Journal Entries post margin, commission, refund and call shortfall with project and cost-center dimensions. The event voucher is linked, balanced and immutable; reversing the latest event restores face, margin, called/refund/commission totals, expiry and facility exposure once. Direct Desk/REST edits to facilities, live guarantees, posted events or event vouchers are refused. Native Bank Guarantee facts are protected after issuance, and a cancellation is blocked while construction events are live.
- D-05 now completes the retention-LG cash-release path: `Cash Against Retention LG` requires an accepted, endorsed Retention Guarantee for the same beneficiary, company, contract, project and currency, valid on the release date, with unused face. Approval reserves that cover once under the facility/guarantee locks; settlement debits bank and credits the pool receivable; reversal restores the pool and keeps cover reserved; cancelling frees it. Existing cash and defect-offset paths keep their prior hashes and balances.
- D-06 is served by the subledger/exposure disclosure API by company, project, category, currency and facility, with no memo GL posting. D-07 is served by a Finance-approved restricted margin account and Current/Non-current classification on the guarantee and by treasury roles on the Finance-approved account profile.
- Stage-one integration review fixes are included: a rule's approved amount is enforced as a cumulative per-certificate cap across posted vouchers, and shared-stream booking removal/unreconciliation subtracts only the selected rule/pool allocation instead of the whole GL stream.
- Offline verification passed 600 tests and 94 subtests, including the §4.2 stage-one matrix, independent GL opening reconciliation, native Bank Guarantee rejection of a supplier/purchase order, exact issuance/refund/call debit-credit rows, cumulative rule caps, shared-stream attribution, advance-request eligibility, retention-cover exhaustion, event hashes and reversals. Context checks passed 12 of 12, including 233 JavaScript tests; schema facts, scope metadata and SQL suppression checks passed. The source localization scan reports zero missing messages after adding Arabic entries; the recorded manifest/freshness evidence and the local vendor checkout remain stale as previously reported.
- Not executed: live site migration or activation, the committed two-connection issue/cover races, real bank advices, the daily expiry notifier and a live event-voucher reversal. The rollback-safe `construction/tests/test_ipc_slice_3c_stage2_live.py` covers the sequential flows and gates both races behind `RUN_LIVE_STAGE2_RACE=1`; the owner must authorize the live pilot separately. The real-contract FD-11 acceptance and the EGP 10,000.00 positive Commercial Adjustment remain open.

### Slice 3C treasury remediation review · 10 December 2026

- Reduction endorsements now reload the request after the facility → guarantee → request locks. A retry with the same bank reference, amount, request, evidence and date returns the existing posted outcome; partial and full retries no longer double-count or fail because the request has closed. A changed amount, request, evidence, effective/posting date or event type is refused, including two requests trying to reuse one bank reference.
- Event and request lookups use current locking reads so a transaction that waited for the guarantee lock sees the committed request/event ledger. Linked reversals recompute the request's endorsed amount, status, last event and bank reference from the remaining posted endorsements instead of subtracting from a possibly stale field. The generic event endpoint and `confirm_reduction` cannot link a reduction request; only `endorse_reduction_request` may do so.
- A voluntary reduction or return that would leave the guarantee's face below its reserved retention-LG cover is refused instead of silently stranding a D-05 release reservation. An evidenced employer call that impairs reserved cover is still recorded and carries a deterministic impairment note on the event for audit. Reversing an issuance while retained cover is reserved is refused.
- Offline regressions exercise partial/full endorsement retries, a full-return retry, changed identity, a second request reusing the same reference, lock order and current request state, reversal after multiple endorsements, bypass refusal, reserved-cover reduction/return refusal, an impairing call with its audit note, and issuance-reversal refusal. The full offline suite passes 609 tests and 94 subtests; schema drift, 12 context checks including 233 JavaScript tests, and scope metadata pass. The localization extract now reports zero missing messages after adding the new Arabic entries; the recorded manifest/freshness evidence, contract hashes and local vendor checkout remain stale exactly as previously reported.
- Remaining live gap: retiring D-05 cover reservations when a retention LG is finally reduced or returned after its releases are settled needs a governed business rule that identifies the release(s) affected and keeps the pool ledger consistent. Until that rule is approved, the service surfaces the conflict and refuses the voluntary movement. No live migration, activation, committed race, real bank advice or live reversal was executed.

### Slice 3C live pilot record · 11 December 2026

- The authorized synthetic pilot ran on `v16.localhost` after a private site backup. Migration created the two held-fund and four treasury DocTypes; the expected unique keys, schema facts and built asset mapping were verified. The authored live suites ran four cases with one skipped pool-creation case needing a supplied applied schedule, and five cases with the authored shared-cover skeleton still skipped; both were re-run after the final booking fix with the same skip profile.
- Stage one proved pool opening reconciliation at EGP 0.00, two settled releases with exact retry, a cash/defect-offset split, reversal reopening the reservation, cancellation freeing it, and a committed two-connection reservation race with one winner and no partial write. The first booked-vs-certified pass failed closed as unclassified; investigation showed the existing 3B Payment Entries did carry component detail, but the service never selected the GL `account`, rejected native negative Payment-Ledger receipts as inactive and dropped voucher identity in the removal guard. After those fixes a read-only retained-stream recheck classifies booked `11,000` / `11,000` / `2,290` against GL with zero difference and no unclassified rows.
- A fresh isolated applied schedule (`ZZ-FD11-3CBC`) closed the ordinary booked-vs-certified path end to end: rules `40` and `45` share the Initial Retention bucket/account stream, two native certificates were approved and their invoices submitted, and four native partial-receipt Payment Entries carried `IPC-COMPONENT`/`IPC-RULE` detail. Before settlement certified was `2,000` / `1,000` / `3,000` / `1,000` with booked and available `0`; after posting booked equalled certified (`4,000` / `2,000` / `6,000` / `2,000`), the shared stream carried GL `6,000` split exactly `4,000` + `2,000`, every row was attributed to its rule pool, and per-rule caps held. A `3,000` reservation refused native unreconciliation, a `2,000` release settled and reversed through a native Journal Entry, cancellation restored availability, and absent/ambiguous detail failed closed without mutating the ledger (38/38 checks).
- A second fresh isolated schedule (`ZZ-FD11-3CMN`) closed the mixed-invoice and all-non-cash remainder. One native Payment Entry referenced both IPC invoices and carried twelve deduction rows with explicit `IPC-INVOICE`/`IPC-COMPONENT`/`IPC-RULE` detail; both invoices cleared and rules `40`/`45`/`50`/`60` ended at independent booked/certified/available balances `4,000`/`2,000`/`6,000`/`2,000`, with the shared Initial stream split exactly `4,000` + `2,000` and every row resolving to its invoice and rule. A `6,000` Final Retention release then settled entirely on the Defect Offset path (`cash=0`) through a governed Journal Entry with only an offset debit and a pool credit, no bank/cash GL row, no revenue invoice, and exact pool ledger movement; native reversal and cancellation restored the reservation. The whole fixture rolled back to the identical GL footprint, counts, flags and retained hashes (34/34 checks).
- The first mixed-invoice run exposed a further candidate defect: ERPNext does not stamp `voucher_detail_no` on Payment Entry deduction GL rows, so when several deductions share one account (shared bucket or mixed invoice) the service collapsed every row to the first account match. The fix pairs the voucher's deduction GL rows with its child rows in native creation order by `(account, amount)`, failing closed without an exact pairing; a narrow offline regression covers same-account/same-amount rows across two invoices and two rules.
- Stage two proved accepted retention-LG cash release, cover reserved once and kept through reversal, refusal to strand reserved cover, exact face/margin restoration on endorsement and refund retries, employer call with margin and bank-funded shortfall rows, expiry reminder with no memo GL, D-06 disclosure equal to live documents, capacity blocking, and project/cost-center postings. A committed shared-LG-cover race left one winner and one retry refusal (unused cover 0); a committed settlement race reused one voucher after a lock loser retried. Advance-guarantee progression from an approved IPC recovery passed partial endorsement, exact retry, changed-identity refusal, full endorsement, reversal and re-endorsement.
- Candidate defects fixed in the working tree: the pool status guard blocking service activation; float/string boundaries for release, facility, guarantee, capacity, cover and disclosure amounts; the invalid Frappe v16 `submit(ignore_permissions=True)`; missing `allow_on_submit` on settlement fields; cancelled-voucher link handling on reversal/retry; two tuple-unpack errors in account/treasury resolution; type-aware immutable-field comparison; the missing GL `account` projection that hid component/rule detail; the `amount > 0` Payment-Ledger test that rejected native negative receipts; the removal-guard query that omitted voucher identity; and the missing Payment Entry deduction-row pairing that collapsed shared-account GL rows in mixed-invoice/shared-bucket vouchers. Stage-two tests also gained segregation-of-duties and stage-one fixtures gained isolation/cleanup.
- Final state restored the original feature flags, full record counts, the six 3A hashes, the 3B profile/cutover and both 3B certificate hashes; the 3B register stayed at nine rows with zero mismatches and zero open AR. No synthetic pilot rows or users remain, and both fresh fixtures' pre/post GL footprints are identical. The re-run suites left a small set of orphan `3C Live…` BOQ/policy children plus `s2d_*` helper users; a narrow missing-header cleanup removed only those and the final verifier re-confirmed the exact pre-run footprint. The offline suite passed 612 tests and 94 subtests, all 12 context checks passed, and both authored live suites re-ran after the final booking fix (stage one four cases with one skip; stage two five cases with one skip). The `c3_14` shared-stream fixture (38/38) and the retained ordinary recheck (8/8) also re-ran unchanged.
- Real FD-11 acceptance, the EGP 10,000 positive Commercial Adjustment, a governed rule for retiring settled retention-LG cover reservations, real bank advices, Desk/browser replay, foreign-currency treasury and the stale localization/vendor evidence remain open. Mixed-invoice allocation and all-non-cash settlement pass synthetically but still need real-contract evidence. Private evidence is under `fd11-rehearsal-2026-12-10`.

## Plan review evidence · 9 December 2026

- **Source checks.** Matched the 17 summary names against both the DocType JSON and `FINANCIAL_COMPONENT_SPECS`. Read the [approval and snapshot services](../../../../../construction/services/ipc_service.py), [invoice bridge](../../../../../construction/services/ipc_invoice_bridge.py), and [IPC Calculation controller](../../../../../construction/construction/doctype/ipc_calculation/ipc_calculation.py). Checked the installed ERPNext Bank Guarantee and Payment Entry controllers and the Payment Entry Deduction schema for §§5 and 7.
- **Financial replay.** Read the two period columns directly from §4.2, checked the cumulative deltas and applied the documented signs to the canonical summary. Both `validate_financial_summary_bridge` and `compute_ipc_invoice_bridge_totals` reconciled. Invoice less settlement deductions equalled cash due at EGP 0.00 difference in both periods. The EGP 57,000.00 / 0.00 FD-12 example required an invoice. The existing regime test also reproduced EGP 37,883.35 for Regime B. [IPC engine regression cases](../../../../../tests_offline/test_ipc_engine_rules.py)
- **Checkout checks.** `pytest -q tests_offline/test_ipc*.py` passed all 44 cases. `python3 scripts/schema_drift_checker.py` passed. `python3 scripts/ai_context_check.py` passed 12/12 checks, including 232 JavaScript tests. These results cover the current implementation. Phase 3 voucher posting, database race tests and the live FD-11 rehearsal remain open.
- **Review context.** Consulted the repository instructions and professional engineering standard, context index, schema facts, workflow, session and release-gap notes, and the Phase 2 planning and FD-11 materials linked in §1.
