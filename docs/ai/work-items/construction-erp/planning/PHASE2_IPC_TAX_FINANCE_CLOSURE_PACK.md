# Phase 2 IPC — Tax Advisor & Finance Closure Pack

**Document Status:** Step 1 Governance & Technical Closure Deliverable (Awaiting Licensed Egyptian Tax Advisor & Finance Countersignature)
**Owner Disposition Update (7 December 2026):** All 6 operational decisions (**Q1–Q6**) were discussed and **Owner-approved** without waiting for written external signatures (see §6). External Tax Advisor countersignature on Regime B ETA XML tag encoding is deferred until live ETA e-invoicing integration.
**Codebase Baseline:** `MohamedElrefae/constructionerp`, branch `develop`, local commit `ec10734` (`feat(ipc): deliver Phase 2 IPC slices 2A-2D and record owner acceptance`)
**Delivery Status:** Phase 2 Slices **2A–2D** are **already delivered, live-verified (`29/29` on `v16.localhost`), Owner-accepted (7 Dec 2026), and committed locally (`ec10734`)** — remaining work is statutory/Finance countersignature, Step 2 local Track C closure, and Step 3 `FD-11` real-data pilot replay.
**Safety Invariant:** `Contract Commercial Profile.negative_ipc_invoicing_enabled` remains locked at **`0`** (`FD-06`) until Tax Advisor + Finance jointly confirm the penalty vs. supply-reversal distinction, ETA linking window, and ERPNext `is_return = 1` schema mapping.

---

## Epistemic Source-Tagging Standard (Corrected)

- **`[VERIFIED PRIMARY SOURCE]`** — Directly verified against official Egyptian statutes, official ETA PDFs (`eta.gov.eg`, including Law 157/2025 PDF and Ministerial Decree 418/2025 PDF), official ETA e-Invoicing SDK documentation (`sdk.invoicing.eta.gov.eg`), or official Frappe/ERPNext v16 source code.
- **`[SECONDARY INTERPRETATION]`** — Verified against reputable advisory firms, Big-4 tax alerts, financial press, or technical blogs (`Deloitte Tax@Hand`, `TaxSpoc`, `VATUpdate`, `Amwal Al Ghad`, `Al Masdar`, `Al Mal`, `Accflex`); usable for design/bridge readiness, **not** a substitute for licensed Tax Advisor sign-off.
- **`[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]`** — Depends on private contract dates/clauses, supporting pre-effective-date documentation, contract-specified variation percentage limits, company tax file rules, or formal written sign-off prior to live ETA filing or unlocking `FD-06`.

---

## 1. Corrected Statutory & Open-Issue Research Ledger

### 1.1 `FD-07 Regime B` & `FD-05` — VAT Law 157/2025, Ministerial Decree 418/2025 & Contracting Taxes

| Item | Tag | Verified Position & Legal Citations | System Impact (`ec10734`) |
|---|---|---|---|
| **Abolition of 5% Schedule Tax → 14% Standard VAT** | `[VERIFIED PRIMARY SOURCE]` | **Law No. 157 of 2025** (published 17 July 2025, effective **18 July 2025**, repealing Item 9 of the VAT Schedule to Law No. 67 of 2016; `eta.gov.eg/sites/default/files/2025-07/vat-law_no.157.of_.2025.pdf`) moved contracting/construction from the 5% Schedule Tax (no input credit) to **14% Standard VAT** with input VAT deductibility on qualified project inputs. | Matches `Contract Commercial Profile.vat_regime = "Law 157/2025 General (14%)"` (Regime C). |
| **Continuing Pre-18-July-2025 Contracts (`36% × 14% = 5.04%`)** | `[VERIFIED PRIMARY SOURCE]` *(ETA copy of Ministerial Decree 418/2025, pp. 1–2: `eta.gov.eg/sites/default/files/2025-12/mof.decision.no_.418.of_.2025.pdf`)* + `[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]` | **Ministerial Decree No. 418 of 2025** (issued & published 23 October 2025) sets the transitional rule for contracts **concluded AND supported by a consultant-approved certificate (`مستخلص معتمد`), electronic invoice (`فاتورة إلكترونية`), or electronic receipt (`إيصال إلكتروني`) before Law 157/2025 took effect (18 July 2025)**, with performance continuing afterward: taxable base = **`36%` of invoice value**, taxed at **14%** (= **`5.04%`** effective burden), with **no input VAT deduction**. Subcontractor VAT exemption requires a certified remittance statement from the main contractor. | Confirms our implemented Regime B arithmetic (`45,625.00 × 36% × 14% = 2,299.50` -> `47,924.50` grand total -> `37,883.35` cash due). Requires Tax Advisor sign-off on **both** the contract conclusion date and pre-18-July-2025 supporting document before live ETA filing. |
| **CRITICAL Decree 418 Reclassification Caveat (Renewal or Excess Beyond Contract-Specified Percentage)** | `[VERIFIED PRIMARY SOURCE]` *(ETA copy of Ministerial Decree 418/2025, pp. 1–2)* + `[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]` | Under Decree 418/2025, **renewing the contract OR an increase beyond the percentage specified in the contract (`نسبة الزيادة المنصوص عليها في العقد`) reclassifies the work into Regime C (full 14% VAT with input deduction)**. | **Mandatory Commercial/Finance Control:** Before applying Regime B (`5.04%`) on any pre-18-July-2025 contract with Variation Orders (`AD-04`), Commercial & Finance must capture the **percentage specified in the contract** and verify whether VOs remain within that contractual limit. |
| **`20%` Government Direct VAT Remittance (`توريد مباشر 20%`)** | `[SECONDARY INTERPRETATION]` *(TaxSpoc / ETA Oct 2025 guide summaries)* + `[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]` | Under VAT Law 67/2016 Executive Regulations (`eta.gov.eg/sites/default/files/2024-02/VAT-Executive-Regulations-English.pdf`) & ETA contractor guidance for ministries, local administrations, and public bodies, the employer remits **20% of due VAT** directly to ETA and the contractor settles the remaining **80%** (net of eligible inputs under Regime C). Historical 5% Schedule contracts often applied `100%` employer withholding. | Matches `vat_withholding_regime` choices (`Full Employer Withholding (100%)`, `Government Direct Remittance (20% of VAT)`, `None`). Confirm employer public-entity classification per contract. |
| **`1%` Contracting WHT, `تشوينات` (`FD-22`), & `فروق أسعار` (`FD-23`)** | `[SECONDARY INTERPRETATION]` *(Accflex, Egyls, BabelSoft summaries of Law 91/2005 Art. 59 / Ministerial Decree 405/2018 & Law 84/2017)* + `[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]` | **1% WHT (`ضريبة الخصم والتحصيل`)** is withheld by public/corporate employers on **ex-VAT certified payments including `تشوينات` (`FD-22`)** as a prepaid income tax credit. Council of State & ETA rulings treat **`فروق أسعار` (`FD-23`)** as part of taxable contract consideration carrying VAT and WHT per the base contract regime. Social Insurance (**Law 148/2019**) clearing withholdings do **not** reduce the VAT base. | Matches `ipc_engine.py`: `expected_invoice_net_before_vat = gross_certified_work + stockpiled_materials_net + materials_price_differences`; WHT (`Tax Withholding`) & `Insurance / Social Insurance` reduce cash collectible post-VAT. Tax Advisor must confirm edge case of **negative net `تشوينات` movement** in a period. |

### 1.2 `FD-12` — Zero-Cash Tax Invoice Rule (**System Rule Accepted; Statutory Basis Pending Written Advisor Confirmation**)

- **Accepted System Rule (`[REQUIRES TAX ADVISOR / CONTRACT SIGN-OFF]` for controlling statutory provision):** Positive expected invoice gross due (`expected_invoice_grand_total`, which reflects certified work, stockpiled materials, materials price differences, and VAT) can require a VAT-bearing `Sales Invoice` even when approved cash due (`approved_net_payable`) is `0.00` due to advance recovery, retention, or settlement deductions. Zero-Net Closed applies when expected invoice gross due and approved cash due are both zero. (`expected_invoice_grand_total == 0` and `approved_net_payable == 0`, already locked in [`compute_ipc_invoice_bridge_totals`](file:///home/mohamed/frappe-bench/apps/construction/construction/services/ipc_engine.py#L1021-L1022)).
- **Pending Verification:** **System rule accepted; statutory basis and applicable tax point pending written advisor confirmation.** Prior working notes referenced Law 67/2016 Art. 24 in error (Art. 24 governs changes in use of Art. 23 exempt goods, not construction certificate tax point); **Sign-Off Sheet Q6** asks the licensed Egyptian tax advisor to identify and confirm the controlling statutory / Executive Regulation provision for the contract.

### 1.3 `FD-06` — Negative IPCs & Credit Notes (**Corrected Position — Remains Gated at `0`**)

- **`[VERIFIED PRIMARY SOURCE]`** Under the **ETA e-Invoicing SDK** (`sdk.invoicing.eta.gov.eg/types/credit-note/`), a **Credit Note** uses `documentType = "c"` (`documentTypeVersion = "1.0"`), requires a populated **`references: string[]`** array containing valid active prior ETA invoice UUIDs, and passes through ETA's *Reference Document Validator* capping adjusted values against previously invoiced lines.
- **Critical Correction (Penalty ≠ Quantity/Supply Reversal):** Do **not** conflate contractual delay penalties / liquidated damages (`غرامة تأخير`) with quantity or scope reversals.
  - A **supply / quantity reversal** reducing previously certified & invoiced works represents a genuine reduction of taxable consideration eligible for an ETA Credit Note (`documentType = "c"`) linked to the original invoice UUID(s) — OR, where commercially agreed, carried forward into the next positive IPC (`Carry Into Next IPC`).
  - A **contractual penalty / liquidated damage (`غرامة تأخير`)** reduces cash collectible without reducing the underlying taxable construction supply; blindly issuing an ETA VAT Credit Note for a penalty risks unlawful VAT reduction and ETA audit rejection.
- **Gate Disposition (`negative_ipc_invoicing_enabled = 0`):** Keeps blocking `Sales Invoice` creation on negative-net certificates while routing them through `Pending Reconciliation` (`QS + Commercial + Finance` stamps) and `Carry Into Next IPC`. Flipping `negative_ipc_invoicing_enabled = 1` remains **blocked** until Tax Advisor + Finance sign off: (1) penalty vs. supply-reversal rule, (2) ETA Credit Note linking time window across monthly VAT periods, and (3) ERPNext v16 `Sales Invoice` (`is_return = 1`, `return_against` vs. standalone credit note & AR register bounds).

### 1.4 `FD-01`–`FD-04`, `FD-08`–`FD-10`, `FD-13`, `FD-15`–`FD-19`, `FD-21`–`FD-23`

- **Contract-Configured Statutory Policies (`FD-01`–`FD-04`, `FD-10`, `FD-15`, `FD-19`, `FD-22`, `FD-23`):** Law 182/2018 (Art. 32–33 Performance/Final Insurance & Art. 46 `±25%` variation threshold), Executive Regulations 692/2019 (`تشوينات` advance caps, initial/final handover retention releases), and Law 84/2017 (`فروق أسعار`) are **per-contract policies**, correctly parameterized in `Contract Commercial Profile`, `Contract Quantity Tolerance Policy`, `Advance Recovery Policy`, and `Retention Policy`. They require signed contract inputs at onboarding rather than hardcoded ERP logic.
- **Governance / SOP Items (`FD-09`, `FD-13`, `FD-16`, `FD-18`, `FD-21`):** Resolved functionally (`Contract BOQ / المقايسة التعاقدية`, `Execution breakdown / هيكل تنفيذ الأعمال`, `Location / الموقع`; `تعلية = QS-layer percent_retention`; mid-stream `IPC-000` history warning flag); remaining action is formal written DoA threshold & cutover waiver SOP sign-off (`§4`).
- **Pilot Exhibit Gate (`FD-08`, `FD-11`, `FD-17`):** Still pending internal collection of two genuine consecutive signed certificates from one pilot contract (`Track B`) — **remains paused**.

---

## 2. Verified ETA e-Invoicing SDK `T1` / `T2` / `T4` Tax Code Mapping

Source: `[VERIFIED PRIMARY SOURCE]` ETA e-Invoicing SDK (`https://sdk.invoicing.eta.gov.eg/codes/tax-types/` Tax Types & Tax Subtypes code tables).

> **Scope Note on Code Tables:** The ETA SDK code list confirms the official definitions of `V009`, `V010`, `Tbl01`, and `W001`. It does **not** establish that the 64% outside the transitional tax base under Decree 418/2025 is an exempt supply, or that submitting a single `V010` line at `5.04%` is the accepted filing method. Q2 on the Sign-Off Sheet explicitly asks the licensed Tax Advisor to specify or attach the accepted ETA filing encoding.

| ETA Parent Tax Type | Code | Arabic Description | Subtype Code | ETA Description | Construction IPC Role |
|---|---|---|---|---|---|
| **`T1`** | Value Added Tax | ضريبة القيمة المضافة | **`V009`** | General Item sales / سلع عامة | Standard **14% VAT** (Regime C) and candidate for 14% VAT on the **36% transitional base** under Decree 418/2025 (subject to Advisor Q2 encoding choice). |
| **`T1`** | Value Added Tax | ضريبة القيمة المضافة | **`V010`** | Other Rates / نسب ضريبة أخرى | Candidate **only if** ETA Portal guidance accepts a combined `5.04%` summary rate on a single line (unconfirmed by SDK code table alone). |
| **`T2`** | Table Tax (Percentage) | ضريبة الجدول (نسبية) | **`Tbl01`** | Table tax percentage / ضريبة الجدول نسبية | Historical **5% Contracting Schedule Tax** (Regime A — pre-18-July-2025 billing; kept for legacy reference/adjustments). |
| **`T4`** | Withholding Tax (WHT) | الخصم تحت حساب الضريبة | **`W001`** | Contracting / المقاولات | **1% Contracting Income Tax Withholding** (`Law 91/2005 Art. 59 / Decree 405/2018`). Confirm whether posted on ETA invoice XML or settled solely via employer Form 41 receipt at collection. |
| **`T4`** | Withholding Tax (WHT) | الخصم تحت حساب الضريبة | **`W002`** | Supplies / التوريدات | Reference only: pure material supply contracts (if separate from contracting `W001` — do not mix with `W001` contracting). |
| **`T4`** | Withholding Tax (WHT) | الخصم تحت حساب الضريبة | **`W004`** | Services / الخدمات | Reference only: pure design/consulting services (`3%`) — inapplicable to contractor execution IPCs (`W001`). |

### Regime-by-Regime ETA Encoding & `prices_include_vat` Matrix

| Scenario | `prices_include_vat` | Line Taxable Base Formula (`net_before_vat`) | ETA Tax Type / Subtype Candidates | Open Tax Advisor Confirmation Needed |
|---|---|---|---|---|
| **Regime A** (Historical 5%) | `0` (ex-VAT) | `gross_work + mos + price_diff` | `T2` / `Tbl01` (`5%`) | Closed for pre-18-Jul-2025 billed invoices; superseded for post-18-Jul-2025 billings. |
| **Regime B** (Decree 418/2025, `36% × 14%`) | `0` (ex-VAT) | `36%` transitional base (`16,425.00` on `45,625.00`) | **Opt B1:** 2-line split (`36%` @ `T1/V009` 14% + `64%` outside transitional tax base — non-exempt classification per ETA guidance)<br>**Opt B2:** 1 line (`100%` @ `T1/V010` 5.04%)<br>**Opt B3:** **Other encoding** (per attached ETA guidance / accepted example) | Confirm accepted ETA encoding (**Opt B1**, **Opt B2**, or **Other encoding** with ETA guidance attached) + whether **`T4`/`W001` (1%)** is embedded on ETA XML or accounted on settlement only + confirm 20% employer VAT remittance stays off ETA line price. |
| **Regime C** (Law 157/2025, `14%`) | `0` (ex-VAT) | `100%` of (`gross_work + mos + price_diff`) | `T1` / `V009` (`14%`) + optional `T4` / `W001` (`1%`) | Confirm **`T4`/`W001` (1%)** placement (ETA XML vs payment settlement) + contract-specified variation percentage boundary separating Regime B vs C. |
| **VAT-Inclusive Contract** (`prices_include_vat = 1`) | `1` (incl-VAT) | `gross_incl_vat / (1 + eff_rate)` (extract VAT; never add on top) | `T1` / `V009` (or Decree 418 encoding per Q2) | Confirm exact `sales_invoice.net_total` extraction before ETA upload so `grand_total` matches inclusive certificate value without double-taxing. |

*(CRITICAL ETA RULE: Advance Recovery, Initial/Final Retention, 20% Direct VAT Remittance, Social Insurance, and Penalties MUST NOT be deducted as ETA commercial line discounts `discount` that lower VAT output. They are settlement / balance-sheet allocations in ERPNext Voucher 2 & Voucher 3 below.)*

---

## 3. ERPNext v16 Option-1 Chart of Accounts & `BOQ Item` Dimension DR/CR Blueprint (`FD-07`)

This blueprint translates `[VERIFIED PRIMARY SOURCE]` ERPNext v16 `Sales Invoice` + `Payment Entry` (`Deductions or Loss` table & Customer Advance Allocation) mechanics into the exact Chart of Accounts and balanced voucher sequence matching [`ipc_invoice_bridge.py`](file:///home/mohamed/frappe-bench/apps/construction/construction/services/ipc_invoice_bridge.py).

### 3.1 Recommended ERPNext Chart of Accounts Mapping

| Account Purpose | ERPNext Root / Account Type | Direction During IPC Billing & Settlement |
|---|---|---|
| **Accounts Receivable (Contract Customer)** | Asset — `Receivable` | `DR` on `Sales Invoice` (`grand_total`), `CR` by Advances & `Payment Entry` to `0.00` |
| **Contracting Revenue (Summary Income)** | Income — Direct Income | `CR` on `Sales Invoice` (`expected_invoice_net_before_vat`) |
| **Output VAT / Schedule Tax Payable** | Liability — `Tax` | `CR` on `Sales Invoice` (`VAT Added`) |
| **Customer Advances Liability** *(or Unallocated Advance AR)* | Liability — Current Liability *(or Receivable credit)* | `CR` when advance cash arrives; `DR` when allocated to `Sales Invoice` |
| **Retention Receivable — Initial (`ضمان ابتدائي`)** | Asset — Current / Non-Current Asset | `DR` via `Payment Entry.deductions` on IPC receipt; `CR` on Initial Completion payment |
| **Retention Receivable — Final (`ضمان نهائي`)** | Asset — Non-Current Asset | `DR` via `Payment Entry.deductions` on IPC receipt; `CR` on Final Completion payment |
| **VAT Direct Remittance Clearing (`توريد مباشر ض.ق.م`)** | Asset / Tax Clearing | `DR` via `Payment Entry.deductions` (`20%` or `100%`); netted/reconciled against `Output VAT Payable` upon employer Form / ETA settlement |
| **Withholding Tax Receivable (`1% خصم وتحصيل`)** | Asset — Prepaid Income Tax / Tax Asset | `DR` via `Payment Entry.deductions` (`1%`); offset against annual Corporate Income Tax return |
| **Social Insurance Held / Clearing (`تأمينات مقاولات`)** | Asset (Receivable until cleared) or Expense | `DR` via `Payment Entry.deductions` when withheld by employer |
| **Penalties / Liquidated Damages (`غرامة تأخير`)** | Expense — Direct Project Expense | `DR` via `Payment Entry.deductions` if accepted; do **not** reduce `Sales Invoice` VAT output |

### 3.2 `BOQ Item` Accounting Dimension Rule (`DEC-04`)

In [`construction/install.py`](file:///home/mohamed/frappe-bench/apps/construction/construction/install.py#L242-L279), `setup_boq_accounting_dimension()` registers `BOQ Item` as an ERPNext `Accounting Dimension`. However, under **`DEC-04`**, [`_enforce_no_construction_detail_on_items`](file:///home/mohamed/frappe-bench/apps/construction/construction/services/ipc_invoice_bridge.py#L68-L96) strictly **forbids** setting `boq_item`, `boq_item_stage`, `boq_header`, `boq_structure`, or `is_progress_billing = 1` on `Sales Invoice Item` rows when `is_ipc_invoice = 1` (preventing P&L / WIP double-counting against cost-transaction dimensions).

- **Mandatory ERPNext Configuration (`Accounting Dimension` → `BOQ Item`):**
  1. Leave **"Mandatory for Balance Sheet"** and **"Mandatory for Profit and Loss"** **UNCHECKED** globally for `BOQ Item` (or add a Company exemption if P&L accounts would otherwise block `is_ipc_invoice = 1` summary revenue posting).
  2. Attribute summary revenue on `is_ipc_invoice = 1` invoices using **`Project`** and **`Cost Center`** dimensions, while BOQ-item-level progress valuation lives strictly inside `IPC Calculation Item` / `IPC Contract Certificate`.

### 3.3 Exact Balanced DR/CR Vouchers (Illustrative IPC-002: Period Work = EGP 45,625.00, Advance = 15%, Initial Retention = 5%)

**Prerequisite Voucher 0 (Advance Receipt upon Contract Commencement — e.g., EGP 20,000.00):**
- `DR` Bank / Cash Account: `20,000.00`
- `CR` Customer Advances Liability (or unallocated `Accounts Receivable` advance entry linked to `Customer` / `Project`): `20,000.00`

#### Voucher 1: Submit Summary `Sales Invoice` (`is_ipc_invoice = 1`, `disable_rounded_total = 1`)

| Account | Regime A (`5%`) | Regime B — Prov. (`5.04%`) | Regime C (`14%`) | Side |
|---|---:|---:|---:|---|
| Accounts Receivable (`Customer`) | `47,906.25` | `47,924.50` | `52,012.50` | **DR** |
| Contracting Revenue (Summary Item) | `45,625.00` | `45,625.00` | `45,625.00` | **CR** |
| Output VAT / Schedule Tax Payable | `2,281.25` | `2,299.50` | `6,387.50` | **CR** |
| **Total DR == Total CR** | **`47,906.25`** | **`47,924.50`** | **`52,012.50`** | **Balanced** |

*(Resulting `Sales Invoice.outstanding_amount` after submit equals `grand_total`, immediately visible in `IPC Register & Contract Financial Status` with `0.00` variance.)*

#### Voucher 2: Allocate Customer Advance Recovery (`Payment Reconciliation` / `Payment Entry` Advance Allocation)

| Account | Regime A | Regime B | Regime C | Side |
|---|---:|---:|---:|---|
| Customer Advances Liability | `6,843.75` | `6,843.75` | `6,843.75` | **DR** |
| Accounts Receivable (`Sales Invoice` reference) | `6,843.75` | `6,843.75` | `6,843.75` | **CR** |
| **Remaining Open AR on `Sales Invoice`** | **`41,062.50`** | **`41,080.75`** | **`45,168.75`** | |

#### Voucher 3: `Payment Entry` (`Receive`) on Cash Collection Using `Deductions or Loss` Table

| Account / Component | Regime A | Regime B | Regime C | Side |
|---|---:|---:|---:|---|
| Bank Account (`Paid Amount` = `Approved Net Payable`) | **`36,500.00`** | **`37,883.35`** | **`41,153.75`** | **DR** |
| VAT Direct Remittance Clearing (`Deductions` row 1) | `2,281.25` *(100%)* | `459.90` *(20%)* | `1,277.50` *(20%)* | **DR** |
| `1%` WHT Receivable (`Deductions` row 2) | `0.00` | `456.25` *(1%)* | `456.25` *(1%)* | **DR** |
| Initial Retention Receivable (`Deductions` row 3) | `2,281.25` *(5%)* | `2,281.25` *(5%)* | `2,281.25` *(5%)* | **DR** |
| **Total `Allocated Amount` (`CR` Accounts Receivable)** | **`41,062.50`** | **`41,080.75`** | **`45,168.75`** | **CR** |
| **Voucher Balance (`DR == CR`)** | **`41,062.50`** | **`41,080.75`** | **`45,168.75`** | **Balanced** |

*(Resulting `Sales Invoice.outstanding_amount` in ERPNext & `IPC Register` drops cleanly to `0.00` -> `Invoiced — Paid (Reconciled)`.)*

#### Optional Voucher 4 (Subsequent Handover Events):
- **VAT Direct Remittance Clearing (Period End / Tax Filing):** `DR Output VAT Payable` (`459.90` or `1,277.50`) / `CR VAT Direct Remittance Clearing` (`459.90` or `1,277.50`) upon receipt of official government remittance advice; pay remaining `80%` net of eligible `Input VAT` (Regime C) to ETA.
- **Retention Release (`Payment Entry - Receive` referencing Journal Entry / Retention Receivable):** `DR Bank` `2,281.25` / `CR Initial Retention Receivable` `2,281.25`.

---

## 4. 1-Page Bilingual Tax Advisor & Finance Sign-Off Sheet (`استمارة الاعتماد الضريبي والمالي`)

> **Project:** Construction ERP — Phase 2 IPC (`ec10734`) · **Gates Covered:** `FD-05`, `FD-06`, `FD-07 Regime B`, `FD-12`, and Operational Tax Bases

### Decision Items for Signature / بنود الاعتماد المطلوب التوقيع عليها

| # | Question (English) | السؤال (بالعربية) | Options / Decision Choice (اختيار القرار) |
|---|---|---|---|
| **Q1** | **Law 157/2025 & Decree 418/2025 Eligibility, Contract Renewal & Contract Variation Limit:** Record **BOTH** prerequisites for Regime B (`36% × 14% = 5.04%`, no input credit): contract **concluded** before 18 July 2025 **AND** supported by a pre-18-July-2025 **consultant-approved certificate, e-invoice, or e-receipt** (with performance continuing afterward). Then answer both reclassification triggers separately: (1) **Was the contract renewed? If so, on what date?** (2) **Did the increase in work exceed the percentage specified in the contract? Record the contractual and actual percentages.** | **شروط الأهلية وتجديد العقد ونسبة الزيادة وفقاً للقانون ١٥٧ لسنة ٢٠٢٥ والقرار ٤١٨ لسنة ٢٠٢٥:** إثبات الشرطين معاً لتطبيق النظام الانتقالي B (`36% × 14% = 5.04%` بدون خصم مدخلات): عقد **مُبرم** قبل ١٨ يوليو ٢٠٢٥ **ومُدعم** بمستخلص معتمد من الاستشاري أو فاتورة إلكترونية أو إيصال إلكتروني قبل ذلك التاريخ مع استمرار التنفيذ بعده، ثم الإجابة عن سببي التحول إلى النظام C (`14%`) بشكل منفصل: (١) **هل تم تجديد العقد؟ وإذا كانت الإجابة بنعم، ففي أي تاريخ؟** (٢) **هل تجاوزت الزيادة في الأعمال النسبة المنصوص عليها في العقد؟ تُسجَّل النسبة التعاقدية والنسبة الفعلية.** | Contract Conclusion Date: `________` <br> Pre-18-Jul-2025 Supporting Doc (Cert / e-Inv / e-Rcpt) & Date: `________` <br> Contract Renewed (`تجديد العقد`): `[ ] No` `[ ] Yes` — Renewal Date: `________` <br> Increase Exceeded Contract % (`تجاوز النسبة التعاقدية`): `[ ] No` `[ ] Yes` — Contractual %: `_____%` / Actual %: `_____%` <br> Regime: `[ ] Regime B` `[ ] Regime C` |
| **Q2** | **ETA e-Invoicing Encoding (`T1`/`T2`/`T4`) & Direct Remittance:** SDK code tables confirm `V009`, `V010`, `Tbl01`, and `W001`, but do not establish whether the 64% outside the transitional base is exempt or whether single-line `V010` @ 5.04% is accepted. Select the verified ETA encoding (or attach accepted ETA guidance), confirm **`20%` direct remittance** stays off line discounts, and state **`1%` WHT (`T4/W001`)** placement. | **تكويد الفاتورة الإلكترونية وخصم المنبع والتوريد المباشر:** تؤكد جداول الـ SDK تعريفات `V009` و`V010` و`Tbl01` و`W001` دون إثبات إعفاء نسبة الـ ٦٤٪ أو اعتماد سطر واحد بـ `V010` عند ٥٫٠٤٪. حدد التكويد المعتمد (أو أرفق توجيه المصلحة / مثالاً معتمداً)، وأكد عدم خفض قيمة الفاتورة بخصم الـ ٢٠٪، وموضع الـ ١٪ (`T4/W001`). | `[ ] Option B1 (Split 36% @ T1/V009 14% + 64% outside transitional base)` <br> `[ ] Option B2 (Single line T1/V010 @ 5.04%)` <br> `[ ] Other encoding — attach ETA guidance or an accepted example applicable to this regime` <br> `T4/W001`: `[ ] On ETA XML  [ ] Settlement Only` · `20% VAT Direct`: `[ ] Confirmed` |
| **Q3** | **Tax Bases for `تشوينات` (`FD-22`), `فروق أسعار` (`FD-23`), Social Insurance & Incl-VAT (`prices_include_vat = 1`):** Confirm that `تشوينات` (net period movement) and `فروق أسعار` sit inside the ex-VAT VAT + 1% WHT base, confirm treatment when `تشوينات` net movement is negative, and confirm Social Insurance (Law 148/2019) deducts cash post-VAT. | **وعاء الضريبة للتشوينات وفروق الأسعار والتأمينات الاجتماعية والعقود شاملة الضريبة:** تأكيد إدراج صافي التشوينات وفروق الأسعار ضمن وعاء ضريبة القيمة المضافة والـ ١٪، وتحديد المعالجة عند سلبية صافي التشوينات، وتأكيد خصم التأمينات الاجتماعية (قانون ١٤٨ لسنة ٢٠١٩) من صافي الدفع دون تخفيض وعاء الضريبة. | `[ ] Confirmed as modeled in ipc_engine.py` <br> `[ ] Exception required (attach note): __________` |
| **Q4** | **ERPNext v16 Option-1 CoA & `BOQ Item` Dimension (`FD-07`):** Approve the 3-step GL flow (Voucher 1 Gross `Sales Invoice` → Voucher 2 Advance Allocation → Voucher 3 `Payment Entry` with `Deductions or Loss`) and keeping `BOQ Item` Accounting Dimension **non-mandatory on P&L** for `is_ipc_invoice = 1`. | **دليل الحسابات والربط المحاسبي على ERPNext v16:** اعتماد دورة القيد من ٣ خطوات (فاتورة المبيعات بإجمالي الأعمال والضريبة ← تسوية الدفعة المقدمة ← سند القبض مع جدول الاستقطاعات للضمان والـ ٢٠٪ والـ ١٪) وإبقاء بُعد `BOQ Item` غير إلزامي على حسابات الإيراد الإجمالية للفاتورة. | `[ ] Approved` <br> `[ ] Revisions attached` |
| **Q5** | **`FD-06` Negative IPC & ETA Credit Note Policy:** Confirm contractual penalties (`غرامة تأخير`) are **NOT** issued as VAT Credit Notes (`documentType = "c"`), state the ETA Credit Note linking window (days) for genuine supply reversals referencing active invoice UUIDs, and rule whether `negative_ipc_invoicing_enabled` stays **`0`** (`Carry Into Next IPC` default) or unlocks ERPNext `is_return = 1`. | **سياسة المستخلص السالب وإشعارات الدائن (`FD-06`):** تأكيد أن غرامات التأخير لا تُصدر كإشعار دائن ضريبي مخفّض للضريبة، وتحديد المهلة القانونية لربط إشعار الدائن (`documentType = "c"`) بالفاتورة الأصلية في حالة عكس كميات سابقة، واعتماد استمرار إيقاف الفوترة السالبة (`0`) أو التصريح بتفعيل `is_return = 1`. | Penalty ≠ Credit Note VAT Reversal: `[ ] Confirmed` <br> ETA Linking Window: `_______ days` <br> Setting: `[ ] Keep locked at 0 (Carry Forward)` <br> `[ ] Unlock is_return = 1 after test` |
| **Q6** | **`FD-12` Zero-Cash Certificate Statutory Invoicing:** **System rule accepted; statutory basis and applicable tax point pending written advisor confirmation.** Keep the rule that positive expected invoice gross due (including certified work, stockpiled materials, or price differences) can require a VAT-bearing `Sales Invoice` even when approved cash due is `0.00`. Zero-Net Closed applies when expected invoice gross due and approved cash due are both zero. Identify the controlling statutory / Executive Regulation provision for the contract. | **الأساس القانوني للمستخلص الصفري نقداً (`FD-12`):** **القاعدة النظامية معتمدة؛ والأساس القانوني ونقطة استحقاق الضريبة قيد تأكيد مستشار الضرائب كتابياً.** تأكيد إبقاء قاعدة إمكانية وجوب إصدار الفاتورة الضريبية متى كان إجمالي الفاتورة المتوقع شامل الضريبة موجباً (شاملاً الأعمال المعتمدة أو التشوينات أو فروق الأسعار) حتى لو كان صافي المستحق المعتمد للدفع صفراً. يُطبَّق الإغلاق الصفري بدون فاتورة عندما يكون كلٌّ من إجمالي الفاتورة المتوقع شامل الضريبة وصافي المستحق المعتمد للدفع صفراً. وتحديد النص القانوني/اللائحي الحاكم للعقد. | `[ ] System rule & tax point confirmed` <br> Controlling Statutory Provision (النص القانوني الحاكم): `__________` <br> `[ ] Exception required: __________` |

### Sign-Off Block / التوقيعات والاعتماد

| Role / الصفة | Name / الاسم | Signature / التوقيع | Date / التاريخ | Stamp / الختم |
|---|---|---|---|---|
| **Licensed Egyptian Tax Advisor** / مستشار الضرائب القانوني | | | | |
| **Finance Manager** / المدير المالي | | | | |
| **Commercial Manager** / مدير العقود | | | | |
| **Owner / Head of Engineering** / المالك / رئيس الهندسة | | | | |

---

## 5. Exact Gate Sequence After This Pack (Do Not Skip)

1. **Present Sign-Off Pack (`Section 4`)** to Licensed Egyptian Tax Advisor + Finance Manager to collect written signatures on Q1–Q6.
2. **Track C — Step 2 Local Engineering Gates (requires separate authorization):** Run live browser acceptance (`construction/tests/test_browser_scope.js` + Desk interactive walkthrough) and triage/close the 3 global localization notices (`vendor-delta`, `freshness-stale`, `manifest-stale`) on `v16.localhost`.
3. **Track B / Step 3 — `FD-11` Real-Data Pilot Replay (blocked on external exhibits):** Once two genuine consecutive signed pilot certificates + measurements + invoices from one contract are provided, run the 5-check Runbook §7 replay on `v16.localhost`.

---

## 6. Owner Operational Disposition Record (7 December 2026)

In session review on **7 December 2026**, the Owner discussed and operationally approved all 6 closure items (**Q1–Q6**) without waiting for written external signatures (`zero` Phase 2 code or schema changes required; formal external Tax Advisor countersignature on ETA XML tag selection remains deferred until live ETA e-invoicing integration):

| Item | Gate(s) | Owner-Approved Operational Decision | Phase 2 System Posture | Deferred / Future Follow-Up |
|---|---|---|---|---|
| **Q1** | `FD-07 Regime B/C`, Law 157/2025 & Decree 418/2025 | Support both per `Contract Commercial Profile`: default new contracts operationally to **Regime C (`14%` Standard VAT)** and allow **Regime B (`36% × 14% = 5.04%`)** on eligible pre-18-July-2025 contracts. | Already supported in `Contract Commercial Profile` and `ipc_engine.py` (optional future UI default change if requested). | Verify contract-specific pre-18-Jul-2025 evidence and VO limit at contract onboarding. |
| **Q2** | `FD-05`, `FD-07` ETA Encoding (`T1`/`T2`/`T4`) | Approve **Option-1 settlement-only bridge** (`20%` direct VAT remittance & `1%` WHT stay off invoice discounts, cleared at settlement) and defer the final Regime B ETA XML tag choice (2-line `36% @ T1/V009` vs. single-line `T1/V010`) until ETA integration. | Matches `ipc_engine.py` & `ipc_invoice_bridge.py` as delivered. | Confirm final Regime B XML tag (**Opt B1** vs. **Opt B2**) during ETA e-invoicing integration / Tax Advisor filing check. |
| **Q3** | `FD-22` `تشوينات`, `FD-23` `فروق أسعار`, Social Insurance | Approve as modeled in `ipc_engine.py` (net `تشوينات` and `فروق أسعار` sit inside the ex-VAT VAT + `1%` WHT base; Social Insurance deducted post-VAT). | Matches `compute_ipc_invoice_bridge_totals()` (`ipc_engine.py`). | None. |
| **Q4** | `FD-07` ERPNext v16 CoA & `BOQ Item` Dimension | Approve the **3-voucher Option-1 CoA flow** (Voucher 1 Gross `Sales Invoice` → Voucher 2 Advance Allocation → Voucher 3 `Payment Entry` with `Deductions or Loss`) and keep `BOQ Item` Accounting Dimension **non-mandatory on P&L** for summary-only IPC `Sales Invoice`s (`is_ipc_invoice = 1`). | Matches `ipc_invoice_bridge.py` & CoA blueprint (`§3`). | Optional `Payment Entry` / Retention voucher templates in **Increment 4**. |
| **Q5** | `FD-06` Negative IPCs, Penalties & Credit Notes | Confirm contractual delay penalties (`غرامة تأخير`) are **not** VAT Credit Notes; keep `negative_ipc_invoicing_enabled = 0` (`Carry Into Next IPC`) for Phase 2 and build ERPNext Credit Note (`is_return = 1`) support in **Increment 4**. | `negative_ipc_invoicing_enabled` stays `0` (`DEC-09` routes negative net through `Pending Reconciliation`). | Author & deliver ERPNext `is_return = 1` + ETA Credit Note linking flow inside **Increment 4** (`deductions-financial-relationships-plan.md`). |
| **Q6** | `FD-12` Zero-Cash Tax Invoice vs. Zero-Net Closed | Approve current `FD-12` rule: require a VAT-bearing `Sales Invoice` when expected invoice gross due `> 0` even if approved cash due `= 0.00`; apply **`Zero-Net Closed`** only when both expected invoice gross due and approved cash due equal `0.00`. | Locked in `ipc_engine.py` & `ipc_register.py`. | Optional legal article citation during Tax Advisor filing check. |
