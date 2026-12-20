# UI-26 — Reports: `IPC Register and Contract Financial Status` EN + Arabic RTL

**Status:** PASS

- **Acting users / roles:** `fin_e2e@example.com` (Finance — EN top-level & include-members views), `cm_prep_e2e@example.com` (Commercial preparer — temporarily switched to `ar`, verified, then restored to `en`).
- **Route:** `/desk/query-report/IPC Register and Contract Financial Status` (`/desk/query-report/IPC%20Register%20and%20Contract%20Financial%20Status`).
- **EN Top-Level Certificates view:** rows `14`, columns `44`, filters `{"company": "ZZ-FD11-REH Contracting (SYNTHETIC)", "project": "PROJ-0001", "certificate_scope": "Top-Level Certificates"}`, KPI cards visible (`Certificates Shown`, `Active Approved Certificates`, `Reconciliation Mismatches` = `0`). Screenshot `ui26_register_top_level_en.png`.
- **EN Include Member IPCs view:** rows `18` (> top-level), columns `44`, zero mismatches. Screenshot `ui26_register_include_members_en.png`.
- **API register report:** row_count `14`, mismatch_count `0`, columns `44`, summary `[{"value": 14, "label": "Certificates Shown", "datatype": "Int", "indicator": "Blue"}, {"value": 5, "label": "Active Approved Certificates", "datatype": "Int", "indicator": "Green"}, {"value": 0, "label": "Reconciliation Mismatches", "datatype": "Int", "indicator": "Green"}, {"value": "219600", "label": "Total Period Approved Gross", "datatype": "Currency", "currency": "EGP", "indicator": "Blue"}, {"value": "204750", "label": "Total Approved Net Payable", "datatype": "Currency", "currency": "EGP", "indicator": "Green"}, {"value": "194600", "label": "Total Invoiced Gross", "datatype": "Currency", "currency": "EGP", "indicator": "Blue"}, {"value": "0", "label": "Total Open AR Outstanding", "datatype": "Currency", "currency": "EGP", "indicator": "Green"}]`.
- **Arabic RTL view:** `documentElement` `lang=ar`, `dir=rtl`, Arabic characters `2832`, Arabic labels found `['المستخلص', 'الشهادات', 'المشروع', 'الشركة', 'شهادة', 'المعتمدة']`, rows `14`, columns `44`; screenshot `ui26_register_ar_rtl.png`; user language restored `en` = `True`.
- **Expected vs observed:** `{"en_top_level_rows": true, "en_top_level_mismatches_zero": true, "en_top_level_report_labels": true, "en_include_members_more_rows_same_zero": true, "api_report_zero_mismatches_and_summary": true, "ar_rtl_document": true, "ar_rtl_arabic_labels_present": true, "ar_rtl_report_data_renders": true, "ar_language_restored_to_en": true, "console_app_errors_zero": true}`.
- **Console:** app errors = `0`; raw entries = `42` (environmental socket.io 404s).

## Evidence files in this bundle
- `ui26_register_top_level_en.png`
- `ui26_register_include_members_en.png`
- `ui26_register_ar_rtl.png`
- `evidence.json`, `console.log`, `record.md`
