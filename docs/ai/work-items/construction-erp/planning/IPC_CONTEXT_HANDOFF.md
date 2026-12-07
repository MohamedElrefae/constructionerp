# Construction ERP — IPC End-to-End Context Handoff

**Purpose:** This document preserves the complete business, architectural, and planning context for the Construction ERP Interim Payment Certificate (IPC) work. It is intended for the Owner, local AI agent, and any future AI agent. It must be read before continuing IPC design or implementation.

**Status:** Planning and solution design only. No production code, schema, migration, site activation, or branch change is authorized by this document.

**Product priority:** IPC is the core commercial selling point of the Construction ERP application.

**Target market:** Egyptian construction contracts, especially Government Direct Contracts (`عقد مباشر`), with indicative/remeasured BOQ, Arabic/English bilingual certification, owner/consultant-controlled IPC formats, progressive billing, advances, retention, deductions, and statutory invoicing.

**Platform:** Frappe Framework v16, ERPNext v16, MariaDB/InnoDB, custom Frappe app `construction`.

**Repository:** https://github.com/MohamedElrefae/constructionerp  
**Working branch:** `develop`  
**Relevant baselines mentioned in planning:** `ebde1c2` for the original pilot-plan baseline; `ba73f9e` for the Phase 1 released/sign-off baseline referenced by the IPC architecture report.

**Test site:** `v16.localhost` is the authorized local test site. It contains test data. Do not create another disposable site unless separately instructed.

---

## 1. What has been completed

### Phase 1 foundation

Phase 1 delivered the operational foundation required for IPC:

- `BOQ Header`, `BOQ Structure`, `BOQ Item`, and `BOQ Item Stage`.
- `BOQ Quantity Revision` spine supporting drawing revisions, instructions, remeasurements, rate revisions, and new drawing work items.
- Decoupled scope approval and pricing approval.
- Effective-dated scope and pricing revisions.
- Rate bands and valuation logic at BOQ Item level.
- `Stage Plan Revision` for atomic multi-location WBS/Stage planning changes.
- `Progress Measurement` append-only dated measurement ledger.
- Site Engineer submission and independent QS acceptance/rejection workflow.
- Dated `-1` corrections that preserve original accepted measurements.
- Read-only rollups to `BOQ Item Stage` and `BOQ Item`.
- Cutoff handoff API: `construction.api.progress_measurement_api.get_accepted_progress_as_of`.
- Feature flags: `enable_stage_plan_revisions` and `enable_progress_measurement_ledger`.
- Site work is restricted to `v16.localhost`.

Phase 1 deliberately excluded IPC, Sales Invoice integration, deductions, retention, advances, tax, GL automation, cost control, and subcontractor IPCs.

### Planning completed

The following planning documents exist and must be treated as primary inputs:

- `construction-erp-pilot-plan.md`
- `PHASE1_VO_STAGES_PROGRESS_PLAN.md`
- `PHASE1_HANDOFF_TO_IPC.md`
- `PHASE1_USER_GUIDE.md`
- `PHASE2_IPC_PLAN.md`
- `PHASE2_IPC_ARCHITECTURE_DECISION_REPORT.md`

The Phase 2 IPC plan is still a draft. It must be revised before Slice 2A implementation.

---

## 2. Core IPC business model

The IPC is not merely an invoice. It is the commercial certification and financial-control module that converts accepted site work into an owner-approved payment entitlement.

The end-to-end flow is:

```text
Contract / BOQ
→ Approved drawing or scope revision
→ Rate / pricing approval
→ WBS / Stage planning
→ Site measurement
→ QS acceptance
→ IPC preparation and cutoff snapshot
→ Owner / consultant certification
→ Commercial approval
→ Approved IPC net payable
→ Finance-created Sales Invoice
→ Payment and reconciliation
→ Corrections, reversals, retention release, advance recovery
```

### Fundamental separation

The system must preserve three distinct layers:

| Layer | Owner | Purpose |
|---|---|---|
| Operational measurement | Site Engineer and QS | Records and accepts physical work |
| Commercial certification | Consultant/Owner and Commercial/Contracts | Determines payable entitlement |
| Financial invoicing | Finance | Creates and submits the ERPNext Sales Invoice |

A site measurement does not create a payment entitlement. A consultant certification and Commercial approval create the payment entitlement. Finance invoices the approved result.

---

## 3. Approved decisions

These decisions were approved during the IPC planning discussion and govern the revised Phase 2 design.

### DEC-01: One Sales Invoice equals one IPC

One ERPNext Sales Invoice equals one IPC. Never combine multiple IPC periods on one Sales Invoice.

An IPC Calculation may be linked to at most one active, non-cancelled Sales Invoice.

### DEC-02: Sales Invoice carries summary only

Add a summary-only child table to Sales Invoice named `Sales Invoice IPC Summary`.

It contains only:

- IPC number
- IPC period start and end
- Contract/project reference
- Gross certified value
- Advance recovery summary
- Initial retention summary
- Final retention summary
- Other deductions/additions summary
- Tax treatment/reference
- Approved net payable
- Commercial approval metadata
- Link to IPC Calculation

It must not contain BOQ Item rows, WBS/Stage rows, measurement rows, certification grids, deduction formulas, or adjustment lines.

### DEC-03: Invoice total tie-out

The Sales Invoice total must equal the approved IPC net payable.

The exact ERPNext comparison field—`grand_total`, `rounded_total`, or `net_total`—and rounding tolerance remain open Finance decisions.

### DEC-04: No construction detail on invoice

Detailed BOQ Item, WBS/Stage, measurement, certification, deduction-formula, and adjustment data remain in linked construction records.

The Sales Invoice provides drill-down links to the IPC Calculation and supporting evidence.

### DEC-05: Advance recovery is contract-configured

Advance recovery is not a fixed 15% system rule. The pilot example may use 15%, but the percentage, calculation base, recovery ceiling, schedule, tax interaction, and accounting treatment must be defined by the contract and confirmed by Finance/Legal.

Advance recovery reduces current IPC cash payable and reduces outstanding advance liability. It does not reduce recognized contract revenue.

### DEC-06: Initial retention is contract-configured

Initial retention is a contract-configured withholding policy. The pilot example uses 5%, released at initial site completion, but the percentage, calculation base, cap, release evidence, tax treatment, and accounting treatment must be confirmed from the contract and Finance/Legal.

### DEC-07: Final retention is contract-configured

Final retention is a separate contract-configured withholding policy. The pilot example uses 5%, released one year after completion or at the contractually defined defects-liability expiry, but its percentage, calculation base, cap, release trigger, release evidence, tax treatment, and accounting treatment must be confirmed.

Initial and final retention must remain separate cumulative balances and separate release events.

### DEC-08: Deductions require a separate plan

Phase 2 builds only the manual-verified financial summary bridge and cumulative balance structure.

It does not build a generic automated deduction, tax, or GL engine.

A separate detailed plan must define advance recovery, initial retention, final retention, insurance, tax withholding, penalties, commercial adjustments, negative IPC treatment, currency/rounding, GL integration, and reconciliation rules using the actual pilot contract and Finance/Legal approvals.

### DEC-09: Negative IPC net may be invoiced

A negative IPC net may be invoiced, but it requires explicit approval, linked correction/reversal evidence, reconciliation controls, and Finance-confirmed ERPNext Credit Note/e-invoice treatment.

The exact credit-note, negative-invoice, tax, and GL treatment remains open.

### DEC-10: Commercial approval before Finance invoicing

Commercial/Contracts approves the final IPC net payable before Sales Invoice submission.

Finance creates the Sales Invoice manually from the approved IPC.

No automatic Sales Invoice generation is authorized in Release 1.

### DEC-11: IPC-000 opening baseline

Create an approved and locked `IPC-000` opening baseline before the first system-generated IPC.

For a new contract, create an explicit zero opening.

`IPC-000` captures cumulative prior certified quantities/values, prior invoices, remaining advance balance, initial retention held, final retention held, other balances, and outstanding receivable as applicable.

`IPC-000` can never be invoiced.

---

## 4. Architectural decisions

### AD-01: BOQ Item-level certification

Certification and valuation must occur strictly at BOQ Item level.

Create one IPC certification line per eligible BOQ Item, including carried-forward items and explicitly skipped/omitted items with prior certified balances.

The WBS/Stage breakdown remains a read-only evidence snapshot. It must not be used to allocate certified value across Stages.

Example:

- Accepted measured quantity: 350 m³ across floor Stages.
- Consultant certifies 330 m³ at BOQ Item level.
- Uncertified WIP: 20 m³.
- Stage measured quantities remain unchanged.
- Next IPC opens from 330 m³ certified quantity.

Rate bands remain cumulative at BOQ Item level. Do not split rate bands across Direct and Staged quantities.

### AD-02: External consultant signs; ERP records evidence

Do not build an external consultant portal in Release 1.

The consultant signs externally. An authorized internal user uploads the signed private PDF and records the certified figures and differences.

Required controls:

- Private PDF upload.
- PDF validation.
- SHA-256 digest.
- Upload timestamp.
- Uploader identity.
- Immutable IPC link.
- File-access permission control.
- Strict segregation of duties.

Workflow states:

```text
Draft
→ Submitted for Certification
→ Consultant Signed — Pending Commercial Approval
→ Commercial Approved
→ Invoiced
→ Cancelled / Superseded / Adjusted
```

An uploaded consultant PDF must not automatically become Commercial Approved.

### AD-03: Contract Commercial Profile and financial bridge

Add `Contract Commercial Profile` as a 1:1 extension of `BOQ Header`.

It must include:

- Customer
- Company
- Currency
- Contract type
- Rounding policy
- Tax policy reference
- Advance recovery policy reference
- Initial retention policy reference
- Final retention policy reference
- IPC numbering policy
- IPC approval policy
- Effective dates
- Approval state

Add an `IPC Financial Summary` inside the IPC Calculation.

It must include:

- Gross certified value
- Advance recovery
- Initial retention
- Final retention
- Other deductions/additions
- Tax adjustment/reference
- Approved net payable
- Cumulative prior net payable
- Cumulative current net payable

Phase 2 uses `Manual Verified Summary` mode: Commercial users enter and approve deduction/retention/advance amounts, while the system validates arithmetic and cumulative balances.

The automated formula, tax, and GL engine is deferred.

### AD-04: Contract-driven quantity tolerance

Do not hardcode a rule that the system certifies only up to priced quantity.

Evaluate certified quantity against:

- Contract quantity-tolerance policy.
- Approved rate bands.
- Approved scope.
- Provisional-rate authorization, if applicable.

A typical Egyptian government contract may allow a quantity change within a tolerance—often ±25%—at the original contract rate. Quantity beyond tolerance may require a Variation Order, revised rate, or explicitly authorized provisional rate.

The system must calculate and display separately:

- Tolerance reference quantity.
- Tolerance ceiling quantity.
- Certified cumulative quantity.
- Within-tolerance certifiable quantity.
- Beyond-tolerance exposure quantity.
- Value at contract rate.
- Value requiring commercial decision.
- VO attention status.
- Applicable rate basis.

Do not automatically create a Variation Order when tolerance is exceeded. Create a non-blocking `VO Attention Required` commercial signal.

Certification beyond tolerance requires an explicitly authorized provisional rate, VO, or revised-rate rule.

### AD-05: Flagship IPC product scope

Include these deliverables, but sequence them after the core IPC engine:

1. Bilingual English/Arabic RTL IPC Certificate Print Package: `مستخلص جاري`.
2. IPC Commercial Reconciliation Workbench.
3. Finance “Link Approved IPC” picker and live variance banner.
4. IPC Register and Contract Financial Status Report.

Recommended slices:

| Slice | Deliverable |
|---|---|
| 2A | Core IPC engine: BOQ Item certification, evidence snapshot, Decimal handoff, financial summary, cumulative balances, approvals |
| 2B | Bilingual certificate and Sales Invoice bridge |
| 2C | Commercial reconciliation workbench and Finance picker |
| 2D | IPC register and financial status reporting |

### AD-06: Controlled commercial override and owner IPC reconciliation

This is a critical Egyptian-market requirement.

The owner/consultant IPC format is not guaranteed to be stable. It may change by contract, owner, consultant, period, or commercial practice.

Therefore, the ERP must calculate a proposed entitlement but must not assume that its calculation always controls the owner’s IPC.

Preserve three values at BOQ Item and IPC level:

| Value | Meaning | Financial effect |
|---|---|---|
| `system_calculated_value` | ERP calculation from accepted measurement, approved scope, rate bands, factor, and contract policy | Internal proposed entitlement; never deleted |
| `owner_certified_value` | Value certified by consultant/owner in their IPC format | External commercial certification |
| `approved_value` | Final Commercial/Contracts-approved value used for invoicing | Drives Sales Invoice net payable |

When values differ:

- Retain the system calculation.
- Retain the owner-certified value.
- Calculate and display variance.
- Require reason code, explanation, and supporting evidence.
- Require independent Commercial/Contracts approval.
- Freeze the approved result.

The approved value has the financial effect. The ERP-calculated value remains as internal reference and audit baseline.

### AD-07: Contract-driven deductions and financial relationships

Advance recovery, retention, insurance, tax withholding, penalties, and other deductions must be contract-configured.

Do not merge them into one generic deduction amount.

Each type has a different financial consequence:

| Type | Financial effect |
|---|---|
| Advance recovery | Reduces current cash payable and advance liability |
| Initial retention | Creates future release obligation |
| Final retention | Creates separate future release obligation |
| Insurance/social insurance | May be statutory or contractual; affects cost, cash flow, and potentially tax |
| Tax withholding | May affect invoice tax and GL treatment |
| Penalty/liquidated damages | Reduces payable; requires approval and separate accounting |
| Commercial adjustment | Corrects prior certified value or rate; requires traceable authorization |

Phase 2 must retain parallel values for each component:

- `system_calculated_amount`
- `owner_certified_amount`
- `approved_amount`
- `variance_amount`
- `variance_reason`
- `supporting_evidence`
- `approval_status`
- `cumulative_previous_amount`
- `cumulative_current_amount`

The owner-approved amount has the financial effect. The ERP-calculated amount remains visible for reconciliation.

---

## 5. IPC locking and later changes

Once an IPC reaches `Commercial Approved`:

- Freeze certification lines.
- Freeze financial summary.
- Freeze approved net payable.
- Freeze owner PDF, hash, approval actor, and approval time.
- Freeze Sales Invoice linkage.
- Prevent ordinary edits, deletion, and retroactive changes.

A later owner change must not edit the approved IPC.

Use one of these governed paths:

| Scenario | Correct response |
|---|---|
| Owner reduces item value in next IPC | Record as negative commercial movement in next IPC |
| Owner corrects a prior IPC after approval | Create linked `IPC Adjustment / Correction` |
| Owner reverses a certified item | Create linked negative adjustment |
| Owner changes deductions or retention | Create linked financial adjustment |
| Finance cancels Sales Invoice | Clear active invoice lock; retain commercial approval and audit history |
| Owner issues revised IPC | Governed supersession workflow; retain original |

The next IPC opens from the latest commercially effective cumulative approved balance, not from a rewritten prior IPC.

Example:

- IPC-001 system calculation: EGP 3,500.
- IPC-001 owner certified/approved: EGP 3,300.
- IPC-002 opening certified value: EGP 3,300.
- IPC-002 system calculation: EGP 2,000 additional.
- IPC-002 owner certified/approved: EGP 1,800.
- Cumulative approved value after IPC-002: EGP 5,100.

The ERP retains IPC-001 calculated EGP 3,500 and approved EGP 3,300. It uses EGP 3,300 as commercial carry-forward for IPC-002.

---

## 6. Sales Invoice architecture

ERPNext Sales Invoice is the financial document of record.

The construction app is the commercial evidence and certification layer.

### Sales Invoice IPC Summary

The Sales Invoice child table must be summary-only.

Recommended fields:

- `ipc_calculation`
- `ipc_number`
- `ipc_period_start`
- `ipc_period_end`
- `boq_header`
- `project`
- `gross_certified_value`
- `advance_recovery_summary`
- `initial_retention_summary`
- `final_retention_summary`
- `other_deductions_additions_summary`
- `tax_treatment_reference`
- `approved_net_payable`
- `commercial_approval_status`
- `commercial_approved_by`

### Field collision rule

Do not reuse the existing child-level `Sales Invoice Item.is_progress_billing` field as the IPC invoice gate.

Add a distinct parent-level field:

- `is_ipc_invoice`

When `is_ipc_invoice = 1`:

- Require exactly one `Sales Invoice IPC Summary` row.
- Forbid `Sales Invoice Item.boq_item`.
- Forbid `Sales Invoice Item.boq_item_stage`.
- Forbid `Sales Invoice Item.is_progress_billing = 1`.
- Validate that Sales Invoice total equals approved IPC net payable.
- Validate project, company, currency, and customer consistency.

Existing non-IPC Sales Invoices must remain unaffected.

### Invoice lifecycle

Add hooks for:

- `validate`
- `before_submit`
- `on_submit`
- `on_cancel`
- `on_trash`

Use an orthogonal `invoicing_status` on IPC Calculation so cancelling an invoice does not corrupt Commercial approval.

Add:

- Append-only Invoice Link Audit child table.
- Nullable `active_ipc_lock` with MariaDB unique index.
- Clear `active_ipc_lock` on invoice cancel/trash to allow safe reissue.

Use deadlock-free locking:

- Sales Invoice hooks may lock only `tabIPC Calculation` with `FOR UPDATE NOWAIT`.
- Never acquire `tabBOQ Header` locks after `tabSales Invoice`.

---

## 7. Security, precision, and evidence

### Caller-session security

Do not use a privileged service identity to prepare IPC handoff data.

Execute the IPC handoff adapter strictly under `frappe.session.user`.

Fail closed if the caller cannot see all required project, BOQ, WBS, or measurement evidence.

Extend `BROWSE_ROLES` only for explicitly authorized IPC roles.

### Decimal precision

Use exact `Decimal` arithmetic for:

- Quantities.
- Rates.
- Certified values.
- Deductions.
- Cumulative balances.
- SHA-256 digests.

Do not use binary floating-point `flt()` for financial certification.

### Evidence manifest

The IPC handoff adapter must return:

- Exact Decimal strings.
- Included Progress Measurement IDs.
- Included Measurement Line IDs.
- Revision IDs.
- Rate-band version.
- Cutoff timestamp.
- Site timezone.
- Company.
- Currency.
- Customer.
- Contract context.
- Deterministic evidence-manifest hash.

The IPC must freeze the exact source response and observation time used for certification.

---

## 8. Legacy certification lockout

Add an opt-in rollout flag:

- `enable_ipc_certification`

When enabled:

- Lock manual editing of legacy `BOQ Item Stage.certified_qty`.
- Preserve historical Stage certification values.
- Make `BOQ Item.quantity_certified` the authoritative certification rollup.
- Maintain `BOQ Header.total_certified_value` as a controlled rollup.
- Update downstream readers that still rely on legacy Stage certification.
- Wire IPC Calculation into BOQ and file permission guards.

---

## 9. Open decisions

These remain open and must not be assumed by any agent.

| ID | Decision | Required confirmation |
|---|---|---|
| FD-01 | Advance-recovery base | Is the percentage applied to gross certified value, value before retention, or another contractual base? |
| FD-02 | Advance balance | What is the opening advance balance, recovery cap, and stop condition? |
| FD-03 | Retention base | Are retention percentages based on gross certified value, and are there caps? |
| FD-04 | Retention release evidence | What document/event authorizes initial and final release? |
| FD-05 | Tax sequence | Is VAT calculated before or after advance recovery, retention, and other deductions? |
| FD-06 | Negative IPC accounting | Is a negative Sales Invoice, credit note, or next-period recovery required? |
| FD-07 | GL and AR treatment | What accounts, dimensions, tax accounts, and reconciliation rules apply? |
| FD-08 | Owner IPC format | What owner/consultant IPC formats must be supported in Release 1? |
| FD-09 | Override authority | Who may enter and approve item-level and IPC-level overrides? |
| FD-10 | Quantity tolerance | What are the actual contractual increase/decrease tolerances and rate rules? |

---

## 10. Current next step

The next step is **not implementation**.

The next step is to revise `PHASE2_IPC_PLAN.md` into the final HoE-ready implementation blueprint, incorporating:

- AD-01 through AD-07.
- DEC-01 through DEC-11.
- Controlled commercial override.
- Owner IPC reconciliation.
- Contract-driven quantity tolerance.
- Contract-driven deductions and financial relationships.
- Sales Invoice summary-only integration.
- IPC locking and linked correction model.
- Security, Decimal precision, and evidence manifest.
- Bilingual certificate, workbench, Finance picker, and IPC register.

No code, schema, migration, site change, branch change, issue, or pull request should be created until the revised plan is reviewed and explicitly authorized.
