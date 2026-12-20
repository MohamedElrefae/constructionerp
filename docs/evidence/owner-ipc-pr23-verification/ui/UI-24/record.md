# UI-24 — Payment & Settlement (prior-date rejection, native advance allocation, partial → final receipts, FD-12 zero-cash)

**Status:** PASS

- **Acting user / role:** `fin_e2e@example.com` (Finance — Accountant/Accounts Manager) for all Payment Entries, Payment Reconciliation controller RPCs and Journal Entry.
- **(a) Prior-date / pre-approval payment rejection:** Desk `Payment Entry` (Receive, party Customer, posting date `2026-12-19` before Commercial Approval `2026-12-20`, allocated `1000` to `ACC-SINV-2026-00002`) → Save blocked with `Message
Settlement posting date 2026-12-19 precedes final Commercial Approval on 2026-12-20.`; API insert also refused (`Settlement posting date 2026-12-19 precedes final Commercial Approval on 2026-12-20. | frappe.exceptions.ValidationError: Settlement posting date 2026-12-19 precedes final Commercial Approval on 2026-`); no Payment Entry created (`None`). Screenshot `ui24_a_prior_date_payment_refused_en.png`.
- **(c) Partial → final receipts to `outstanding_amount = 0.00` on IPC Sales Invoice `ACC-SINV-2026-00002` (192,600):**
  - Partial receipt via Desk `Payment Entry` `ACC-PAY-2026-00001` (`100,000.00`, submitted) → SI outstanding `92600.0`, status `Partly Paid`; register row AR status `Invoiced — Partially Paid (Reconciled)`, outstanding `92600`, mismatch `0`.
  - Final receipt via Desk `Payment Entry` `ACC-PAY-2026-00002` (`92,600.00`, submitted) → SI outstanding `0.0`, status `Paid`; register AR status `Invoiced — Paid (Reconciled)`, outstanding `0`, mismatch `0`.
- **(b) Native Advance `Payment Entry` allocation:**
  - IPC Sales Invoice `ACC-SINV-2026-00003` for approved `IPC-BOQ-ADV-FIX-00158` (gross `1000.00`, Advance Recovery `200.00`, approved net `800.00`) submitted via Desk.
  - Unallocated customer Advance Payment Entry `ACC-PAY-2026-00003` (`200.00`) created & submitted via Desk → `unallocated_amount=200.0`.
  - Allocated natively against the submitted IPC invoice via Payment Reconciliation controller RPCs (`get_unreconciled_entries` → `allocate_entries` → `reconcile`; same `/api/method/run_doc_method` calls Desk uses) as Finance → allocation `200.00` (`difference 0.00`), message `Successfully Reconciled`; `IPC Advance Settlement Evidence` Active row classification `Unallocated Advance`, amount `200.00`; PE unallocated `0.0`. Combined with final cash receipt `800.00` via Desk `Payment Entry` `ACC-PAY-2026-00004` → IPC invoice outstanding `0.0`, status `Paid`; register AR status `Invoiced — Paid (Reconciled)`, mismatch `0`.
  - *Observation:* Payment Reconciliation Desk page rendered inputs but did not expose its custom action buttons in this v16 session; allocation executed through the same whitelisted RPCs and validated state inspected in Desk/API.
- **(d) FD-12 zero-cash invoice (`gross > 0`, `cash = 0.00`):**
  - Approved `IPC-BOQ-FD12-FIX-00167`: gross certified work `1000.0`, Initial Retention `1000.0`, approved net payable `0.0`, initial invoicing status `Pending Invoice`.
  - Summary Sales Invoice `ACC-SINV-2026-00004` submitted via Desk (grand total `1000.00`, cash due `0.00`, cert `Invoiced`).
  - Zero-cash settlement Journal Entry `ACC-JV-2026-00004` posted via Desk: debit `Initial Retention Asset - ZFR 1000.00` (`IPC-COMPONENT::Initial Retention`) / credit `Debtors - ZFR 1000.00` linked `Sales Invoice ACC-SINV-2026-00004` — **no Bank/Cash account row** (`gl_has_bank_or_cash=False`), total debit `1000.0`; invoice outstanding `0.0`, status `Paid`; register row AR status `Invoiced — Paid (Reconciled)`, mismatch `0`.
- **Expected vs observed:** `{"a_prior_date_refused_ui": true, "a_prior_date_refused_api_no_pe_created": true, "c_partial_receipt_reduces_outstanding": true, "c_partial_register_partially_paid_reconciled": true, "c_final_receipt_clears_to_zero_paid": true, "c_register_paid_reconciled_mismatch_0": true, "c_mismatch_count_zero": true, "b_advance_pe_unallocated_then_allocated": true, "b_invoice_paid_with_advance_plus_cash": true, "b_register_paid_reconciled": true, "d_fd12_cert_gross_positive_cash_zero": true, "d_fd12_invoice_submitted_grand_1000": true, "d_zero_cash_je_submitted_no_bank_cash": true, "d_zero_cash_je_credits_receivable_and_debits_mapped": true, "d_invoice_paid_after_zero_cash_je": true, "d_register_paid_zero_mismatch": true}`.
- **Console:** raw entries `159`, app errors `6` (intentional prior-date 417 refusal; environmental socket.io 404s).

## Evidence files in this bundle
- `ui24_a_prior_date_payment_refused_en.png`
- `ui24_c_partial_receipt_submitted_en.png`, `ui24_c_final_receipt_submitted_en.png`, `ui24_c_si_paid_desk_en.png`
- `ui24_b_advance_pe_submitted_allocated_desk_en.png`, `ui24_b_advance_invoice_paid_desk_en.png`
- `ui24_d_fd12_zero_cash_je_draft_en.png`, `ui24_d_fd12_zero_cash_je_submitted_en.png`, `ui24_d_fd12_cert_after_settlement_desk_en.png`
- `evidence.json`, `console.log`, `record.md`
