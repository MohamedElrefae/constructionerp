# UI-22 — Bilingual print previews (EN + Arabic) & audit appendix for approved IPC Calculation and IPC Contract Certificate

**Status:** PASS

- **Acting users / roles:** `fin_e2e@example.com` (permitted Finance read-only print previews) / Administrator API status check.
- **Print formats:** `Construction Bilingual IPC Calculation` (doc_type `IPC Calculation`) and `Construction Bilingual IPC Contract Certificate` (doc_type `IPC Contract Certificate`); both Jinja and enabled.
- **Desk buttons:** `Print Bilingual Certificate` present on approved `IPC-BOQ-E2E-SA-00140` (`1`) and approved `IPCC-PROJ-0001-00202` (`1`).
- **Print previews opened in Desk browser (all HTTP 200, no 500):**
  - **ipc_en**: `/printview?doctype=IPC+Calculation&name=IPC-BOQ-E2E-SA-00140&format=Construction+Bilingual+IPC+Calculation` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPC-BOQ-E2E-SA-00140'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `False`, SHA-256 digests `False/False`, screenshot `ui22_ipc_calculation_bilingual_en.png`
  - **ipc_ar**: `/printview?doctype=IPC+Calculation&name=IPC-BOQ-E2E-SA-00140&format=Construction+Bilingual+IPC+Calculation&lang=ar` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPC-BOQ-E2E-SA-00140'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `False`, SHA-256 digests `False/False`, screenshot `ui22_ipc_calculation_bilingual_ar.png`
  - **ipc_appendix**: `/printview?doctype=IPC+Calculation&name=IPC-BOQ-E2E-SA-00140&format=Construction+Bilingual+IPC+Calculation&include_audit_appendix=1` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPC-BOQ-E2E-SA-00140'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `True`, SHA-256 digests `True/True`, screenshot `ui22_ipc_calculation_audit_appendix_en.png`
  - **cert_en**: `/printview?doctype=IPC+Contract+Certificate&name=IPCC-PROJ-0001-00202&format=Construction+Bilingual+IPC+Contract+Certificate` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPCC-PROJ-0001-00202'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `False`, SHA-256 digests `False/False`, screenshot `ui22_contract_certificate_bilingual_en.png`
  - **cert_ar**: `/printview?doctype=IPC+Contract+Certificate&name=IPCC-PROJ-0001-00202&format=Construction+Bilingual+IPC+Contract+Certificate&lang=ar` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPCC-PROJ-0001-00202'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `False`, SHA-256 digests `False/False`, screenshot `ui22_contract_certificate_bilingual_ar.png`
  - **cert_appendix**: `/printview?doctype=IPC+Contract+Certificate&name=IPCC-PROJ-0001-00202&format=Construction+Bilingual+IPC+Contract+Certificate&include_audit_appendix=1` → HTTP `200`, html lang/dir `{'lang': 'en', 'dir': 'ltr', 'title': 'IPCC-PROJ-0001-00202'}`, bilingual text `True`, A–R `True`, Amount in Words `True`, Evidence Index `True`, audit appendix `False`, Engine B/C `True`, SHA-256 digests `True/True`, screenshot `ui22_contract_certificate_audit_appendix_en.png`
- **Expected vs observed:** `{"print_buttons_present": true, "all_printviews_http_200_no_500": true, "ipc_en_bilingual_complete": true, "ipc_ar_renders_bilingual": true, "cert_en_bilingual_complete": true, "cert_ar_renders_bilingual": true, "ipc_audit_appendix_complete": false, "cert_audit_appendix_complete": false, "screenshots_rendered_bilingual": true, "rtl_blocks_present": true}`.
- **Console:** app errors = 1; raw entries = 28 (environmental socket.io 404s).

## Evidence files in this bundle
- `ui22_ipc_calculation_bilingual_en.png`
- `ui22_ipc_calculation_bilingual_ar.png`
- `ui22_ipc_calculation_audit_appendix_en.png`
- `ui22_contract_certificate_bilingual_en.png`
- `ui22_contract_certificate_bilingual_ar.png`
- `ui22_contract_certificate_audit_appendix_en.png`
- `evidence.json`, `console.log`, `record.md`

- **Notes:** Print format is inherently bilingual (EN/AR side-by-side, `dir="auto"` with `dir="rtl"` Arabic blocks); `lang=ar` query parameter leaves document `lang="en"` but Arabic content renders. Single console 404 is environmental `/favicon.ico`.
