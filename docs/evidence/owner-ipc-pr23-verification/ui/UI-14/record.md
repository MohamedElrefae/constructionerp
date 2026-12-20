# UI-14 — L3 lifecycle: Submitted for Certification → Finance Verify → private Owner-Signed PDF upload → Preview dialog

**Status:** PASS

- **Acting users / roles:** `cm_prep_e2e@example.com` (Commercial preparer — submit & record consultant PDF), `fin_e2e@example.com` (Finance — Verify Finance).
- **Submitted for Certification:** IPC `IPC-BOQ-E2E-SA-00140` transitioned to `Submitted for Certification`, `submitted_by=cm_prep_e2e@example.com`, `submitted_on=2026-12-20 19:39:44.874518` (Finance cleared).
- **Finance Verify:** `finance_verified_by=fin_e2e@example.com`, `finance_verified_on=2026-12-20 19:40:08.787284`, hash `196fe1dea62c2c7d…`.
- **Synthetic private Owner-Signed PDF:** generated local disposable PDF (`%PDF-`, 17167 bytes, SHA-256 `2db941a5456328188d8e7c721a7027e0dcfbc6cc84d5a76ed7d2361c33cea659`); uploaded via Desk prompt (`api_fallback`); recorded reference `OWNER-IPC-REF-UI14-001`, certified date `2026-12-20`; stored `owner_ipc_document=/private/files/synthetic_owner_signed_ipc.pdf`, `owner_ipc_document_hash=2db941a5456328188d8e7c721a7027e0dcfbc6cc84d5a76ed7d2361c33cea659`, `certification_basis=External Signed Document` (matches PDF SHA-256).
- **No auto-approval:** resulting status `Consultant Signed — Pending Commercial Approval` (`commercial_approver` empty); independent Commercial approval remains required.
- **Private file / HTTP 200:** File doc private `[{'name': '5fb1a0fa5f', 'file_name': 'synthetic_owner_signed_ipc.pdf', 'file_url': '/private/files/synthetic_owner_signed_ipc.pdf', 'is_private': 1, 'file_size': 17167, 'attached_to_doctype': 'IPC Calculation', 'attached_to_name': 'IPC-BOQ-E2E-SA-00140', 'attached_to_field': 'owner_ipc_document'}]`; GET `/private/files/synthetic_owner_signed_ipc.pdf` → HTTP `200`, bytes `17167`, `%PDF-` magic and SHA-256 match = `True`.
- **Preview Owner Signed PDF dialog:** button clicked; dialog text `Owner Signed IPC Document Close  Reference: OWNER-IPC-REF-UI14-001 SHA-256: 2db941a5456328188d8e7c721a7027e0dcfbc6cc84d5a76ed7d2361c33cea659`; embedded viewer `{"tag": "IFRAME", "src": "/private/files/synthetic_owner_signed_ipc.pdf", "data": null}`; network responses `[{'status': 200, 'url': 'http://verify5app.localhost:18223/private/files/synthetic_owner_signed_ipc.pdf'}, {'status': 200, 'url': 'http://verify5app.localhost:18223/private/files/synthetic_owner_signed_ipc.pdf'}]`.
- **Expected vs observed:** `{"submitted_for_certification": true, "finance_verified": true, "owner_pdf_recorded_hash_matches": true, "status_consultant_signed_not_approved": true, "file_private_pdf_http_200": true, "file_doc_private": true, "preview_dialog_opened": true}`.
- **Console:** app errors = 0; raw entries = 93 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui14_submitted_for_certification_en.png`
- `ui14_finance_verified_en.png`
- `ui14_owner_signed_prompt_en.png`
- `ui14_preview_owner_signed_pdf_en.png`
- `evidence.json`, `console.log`, `record.md`
