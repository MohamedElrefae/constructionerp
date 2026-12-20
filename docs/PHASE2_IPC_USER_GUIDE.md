# Phase 2 IPC — Bilingual User Guide (Workflow & Reports)
# دليل المستخدم ثنائي اللغة لدورة المستخلصات (IPC) والتقارير

**Audience / الفئة المستهدفة:** Site Engineers, QS Engineers, Project Managers, Contracts & Commercial Managers, Accountants, Accounts Managers, and Management / مهندسو الموقع، مهندسو الكميات والحصر (QS)، مديرو المشاريع، مديرو العقود والتجاري، المحاسبون، مديرو الحسابات، والإدارة العليا.

**Scope / النطاق:** Phase 2 Interim Payment Certificates (IPC), Commercial Reconciliation Workbench, Bilingual Print Packages, `Sales Invoice` Summary Linking & AR Collection, `IPC Adjustment` & Supersession, and `IPC Register and Contract Financial Status`.

**Related guides:** [Main end-to-end guide](USER_GUIDE.md) · [WBS & Execution Stages](wbs_stages_user_guide.md) · [Progress measurement (Phase 1)](ai/work-items/construction-erp/planning/PHASE1_USER_GUIDE.md) · [Operational runbook](ai/work-items/construction-erp/planning/PHASE2_IPC_OPERATIONAL_RUNBOOK.md)

> **Unified Guide Available (`GAP-DOC-01`) / الدليل الموحد المحدّث:** For the consolidated end-to-end Owner IPC workflow — covering **Slices 3A–3C** (AR Settlement, Deductions Engine, Held Funds & Bank Guarantees), **FD-21** (Physical Locations, 6 entry modes, 2dp precision), **PR #15**, **PRs #16–#18** Desk UI actions, and the **`UI-01`–`UI-26`** test guide — see [OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md). / *للدليل الشامل المحدّث لدورة مستخلصات المالك (شاملًا الشرائح 3A–3C، وحصر المواقع FD-21، وإجراءات الواجهة في PRs #16–#18، ودليل اختبارات الواجهة `UI-01`–`UI-26`)، راجع [OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md](OWNER_IPC_END_TO_END_USER_AND_UI_TEST_GUIDE.md).*
> **Technical Reference Available / المرجع الفني المتاح:** For canonical Owner IPC architecture, schema, governance, security, multi-app deployment, and CI/developer commands, see [OWNER_IPC_TECHNICAL_REFERENCE.md](OWNER_IPC_TECHNICAL_REFERENCE.md). / *للرجوع الفني الموحد لمعمارية ومخططات وحوكمة وأمان ونشر وتكامل واختبارات مستخلصات المالك، راجع [OWNER_IPC_TECHNICAL_REFERENCE.md](OWNER_IPC_TECHNICAL_REFERENCE.md).*

> **Current qualification status (2026-12-07) / حالة التأهيل الحالية:**
> - Slices `2A`, `2B`, `2C` and `2D` are **accepted by the owner**. / *تم اعتماد الشرائح 2A–2D من المالك.*
> - Synthetic browser acceptance across the 6 saved-IPC Desk/report/invoice/print surfaces passed on `v16.localhost` with 0 construction/IPC JS errors. / *تم اجتياز اختبار المتصفح للأسطح الستة على الموقع التجريبي.*
> - **Closure Pack `Q1–Q6` & Step 2 localization gates:** Owner operationally approved `Q1–Q6` (`0f52ade`; final Regime B ETA XML tag choice deferred until ETA integration) and Step 2 CI localization gates are verified (`vendor-delta` only locally against private CI vendor pin). **Still open:** `FD-11` real-data pilot replay. Nothing in this guide should be read as closing `FD-11`. / *تم اعتماد قرارات Q1–Q6 تشغيليًا واجتياز بوابات الترجمة في CI، وتبقى مطابقة العقد التجريبي الحقيقي FD-11 مفتوحة.*

> **Standing Governance Controls / ضوابط الحوكمة المفعّلة:**
> - **Negative IPC Invoicing (`FD-06`):** By Owner decision (`0f52ade`), `Contract Commercial Profile.negative_ipc_invoicing_enabled` remains hard-locked at **`0`** (`Carry Into Next IPC`) for Phase 2. Negative-net certificates route through 3-party reconciliation (`Pending Reconciliation`), and enabling Credit Notes (`is_return = 1`) requires a reviewed code/schema release in **Increment 4**.
>
>   *يظل خيار فوترة المستخلصات السالبة مقفلًا (`0` — ترحيل للمستخلص التالي) بقرار المالك في المرحلة الثانية؛ ولا يُسمح بإصدار إشعار دائن إلا عبر تطوير وإصدار المرحلة الرابعة (`Increment 4`).*
> - **Transitional Decree 418 VAT Regime (`FD-07 Regime B`):** New contracts default to **Regime C (`14%` Standard VAT)** (`c8a2cf2`), while **Regime B (`Law 157/2025 Existing (36% x 14%)` = `5.04%`)** is supported on eligible pre-18-July-2025 contracts (`0f52ade`). Final Regime B ETA e-Invoicing XML tag selection is deferred until ETA integration.
>
>   *تُعدّ العقود الجديدة افتراضيًا على النظام الضريبي العام C (`14%`) مع دعم النظام الانتقالي B (`36% × 14% = 5.04%`) للعقود المؤهلة قبل ١٨ يوليو ٢٠٢٥، ويُؤجل حسم تكويد الـ XML النهائي حتى التكامل مع منظومة الفاتورة الإلكترونية.*
> - **Real-Contract Pilot Replay (`FD-11`):** Replay verification against two genuine consecutive signed certificates from an active contract remains the final pre-go-live pilot check before live commercial cutover.
>
>   *تظل مطابقة شهادتين متتاليتين حقيقيتين موقّعتين من عقد فعلي خطوة التحقق التجريبية النهائية قبل التشغيل الإنتاجي.*

---

## 1. Overview & End-to-End Lifecycle (L2 → L3 → L4)
## 1. نظرة عامة ودورة العمل الكاملة (من الحصر إلى التحصيل)

Phase 2 separates **field execution progress (L2)**, **owner/consultant certification & commercial reconciliation (L3)**, and **financial billing & AR settlement (L4)** while maintaining an immutable audit trail and exact reconciliation across every layer.

يفصل نظام المستخلصات في المرحلة الثانية بين **حصر التنفيذ الميداني (L2)**، و**الاعتماد التجاري ومطابقة الاستشاري (L3)**، و**الفوترة المالية والتحصيل المحاسبي (L4)**، مع حفظ سجل تدقيق غير قابل للتعديل وضمان التطابق المالي الكامل بين جميع المستويات.

```mermaid
flowchart TD
    S["1. Setup: Locked BOQ + Active Commercial Profile + Policies"] --> O["2. Opening Baseline IPC-000 (Opening Locked)"]
    O --> L2["3. L2 Progress Measurement (Site Submit -> Independent QS Accept)"]
    L2 --> L3A["4. Prepare & Submit IPC Calculation or IPC Contract Certificate"]
    L3A --> L3B["5. Record Consultant Signed PDF + Commercial Reconciliation Workbench Overrides"]
    L3B --> NEG{"Approved Net Payable < 0?"}
    NEG -- "Yes (DEC-09)" --> STAMP["6a. Pending Reconciliation: QS + Commercial + Finance Independent Stamps"]
    STAMP --> L3C["6b. Commercial Approved (Snapshots & Policy Balances Frozen)"]
    NEG -- "No" --> L3C
    L3C --> PRINT["7. Bilingual EN/AR Print Package (+ Optional Audit Appendix)"]
    L3C --> FIN["8. L4 Sales Invoice (Is IPC Invoice -> Link Approved IPC -> Green Reconciled -> Submit)"]
    FIN --> PAY["9. Payment Entry AR Settlement -> IPC Register Updates Automatically"]
    L3C --> ADJ["Optional: Post-Approval IPC Adjustment or Governed Supersession"]
    ADJ --> REG["10. IPC Register and Contract Financial Status Report"]
    PAY --> REG
```

### Single-BOQ vs. Multi-Header Certificates / المستخلص الفردي مقابل شهادة مستخلص العقد المجمعة

| Document Type / نوع المستند | Arabic Label / التسمية بالعربية | When to Use / متى يُستخدم |
|---|---|---|
| **`IPC Calculation`** | **`شهادة المستخلص`** | Standalone billing for a **single** `BOQ Header`. / مستخلص منفرد لمقايسة (`BOQ Header`) واحدة فقط. |
| **`IPC Contract Certificate`** | **`شهادة مستخلص العقد`** | Combined contract-level billing aggregating **multiple member `BOQ Header`s** that share the same `Project` and `Contract Reference` (each member header remains linked as a member `IPC Calculation`). / شهادة مجمعة على مستوى العقد تضم عدة مقايسات مشتركة في المشروع ومرجع العقد. |

---

## 2. Roles, Permissions, Segregation of Duties (SoD) & Scope Control
## 2. الأدوار والصلاحيات وفصل المهام ونطاق العمل

### 2.1 Role Matrix / مصفوفة الصلاحيات

| Role / الدور | `Contract Commercial Profile` | `IPC Calculation` & `IPC Contract Certificate` | `IPC Adjustment` | `IPC Register & Financial Status` |
|---|---|---|---|---|
| **QS Engineer** | Read, Report | Read, Write, Create, Print, Report, Export + **QS Stamp** | Read, Write, Create, Print, Report, Export | View (within permitted scope) |
| **Project Manager** | Read, Report | Read, Write, Create, Print, Report, Export | Read, Write, Create, Print, Report, Export | View (within permitted scope) |
| **Contracts Manager** | Read, Write, Create, Print, Report, Export (+ Activate if not drafter) | Full operational access + **Commercial Approval / Commercial Stamp** | Read, Write, Create, Print, Report, Export + **Approve Adjustment** | View (within permitted scope) |
| **Construction Owner** | Full access | Full access + **Commercial Approval / Commercial Stamp** | Full access + **Approve Adjustment** | View (whole access if permitted) |
| **Accountant** | Read, Report | Read, Print, Report, Export + **Finance Opening Verification / Finance Stamp** | Read, Print, Report, Export + **Verify Finance** | View + **`Sales Invoice` Link / Submit / Cancel** |
| **Accounts Manager** | Read, Write, Create, Print, Report, Export (+ Activate if not drafter) | Read, Print, Report, Export + **Finance Opening Verification / Finance Stamp** | Read, Print, Report, Export + **Verify Finance** | View + **`Sales Invoice` Link / Submit / Cancel** |
| **Read-Only** | Read | Read | Read | View (read-only) |
| **System Manager** | Full access | Full access (still bound by non-bypass SoD) | Full access (still bound by non-bypass SoD) | View |

### 2.2 Strict Non-Bypass Segregation of Duties (SoD) / قواعد فصل المهام الصارمة

The server enforces SoD via explicit role and user-identity checks — **`Administrator` cannot bypass these rules**:
يفرض الخادم قواعد فصل المهام على جميع المستخدمين بما فيهم مدير النظام (`Administrator`):

1. **Contract Commercial Profile Activation / تفعيل الملف التجاري للعقد:** The user who drafted the profile cannot activate it. / *منشئ الملف التجاري لا يمكنه تفعيله.*
2. **Progress Measurement Review / مراجعة قياسات التقدم (L2):** The QS Engineer who accepts/rejects a `Progress Measurement` must be a different user from the submitter. / *يجب أن يختلف مهندس الكميات المراجع عن مقدم القياس.*
3. **Opening Baseline (`IPC-000`) / الرصيد الافتتاحي:** Finance verification (`Accountant` / `Accounts Manager`) is required first; the Commercial Locker (`Contracts Manager` / `Construction Owner`) cannot be the Finance Verifier, and for non-zero opening balances cannot be the preparer either. / *التحقق المالي يسبق الإقفال التجاري، ولا يجوز أن يكون المقفل هو المراجع المالي أو معدّ الرصيد غير الصفري.*
4. **Commercial Approval (`IPC Calculation` / `IPC Contract Certificate`) / الاعتماد التجاري:** The Commercial Approver (`Contracts Manager` or `Construction Owner`) **cannot** be the preparer, submitter, or user who recorded external consultant certification. / *المعتمد التجاري لا يمكن أن يكون المعدّ أو المقدّم أو مسجّل اعتماد الاستشاري.*
5. **Negative Net 3-Party Reconciliation (`DEC-09`) / مطابقة صافي المستخلص السالب:** Requires **three distinct users** holding explicit roles: **QS Engineer** + **Commercial Approver** (`Contracts Manager` / `Construction Owner`) + **Finance** (`Accountant` / `Accounts Manager`). None of the three stamps may share the same user. / *يتطلب 3 مستخدمين مختلفين بأدوارهم الصريحة.*
6. **Post-Approval `IPC Adjustment` / تسوية المستخلص بعد الاعتماد:** Finance verification (`Accountant` / `Accounts Manager`) must differ from the preparer and Commercial Approver; the Commercial Approver (`Contracts Manager` / `Construction Owner`) must differ from both the preparer and Finance Verifier. / *فصل كامل بين المعدّ والمراجع المالي والمعتمد التجاري.*
7. **IPC `Sales Invoice` Cancellation / إلغاء فاتورة مبيعات المستخلص:** Restricted explicitly to `Accountant` or `Accounts Manager` with a mandatory cancellation reason. / *مقصور على المحاسب أو مدير الحسابات مع إدخال سبب الإلغاء.*

### 2.3 Whole-IPC Scope Control (`User Scope Context`) / ضوابط نطاق العمل الكامل

When `Construction Settings.enable_scope_context` is enabled (`1`):
- A user can view, print, or act on an `IPC Calculation`, `IPC Contract Certificate`, `IPC Adjustment`, or row in `IPC Register and Contract Financial Status` **only if their active scope grants access to the complete BOQ Header (and all member BOQ Headers of a Contract Certificate)**.
- Partial-WBS users (restricted to a subset of BOQ Structures within a header) are denied whole-certificate financial visibility (`fail-closed`). Ask your administrator to verify **Working Context / User Scope Context** if you receive an authorization denial.
- *عند تفعيل نظام النطاق، لا يظهر المستخلص أو التقرير إلا للمستخدم المصرح له بكامل المقايسة (وكامل مقايسات شهادة العقد). يُحجب العرض تلقائيًا عن المستخدم ذي النطاق الجزئي.*

---

## 3. Contract Setup & Prerequisites (Before First IPC)
## 3. الإعداد المسبق للعقد ومتطلبات التشغيل

Before creating `IPC-000` or any monthly certificate, confirm with Commercial & Finance that all prerequisites are active:
قبل إنشاء الرصيد الافتتاحي أو أي مستخلص دوري، تأكد من استكمال التالي:

1. **System Feature Flags (`Construction Settings` / إعدادات الإنشاءات):**
   - `Enable Stage Plan Revisions` (`enable_stage_plan_revisions`) = **Checked (`1`)**
   - `Enable Progress Measurement Ledger` (`enable_progress_measurement_ledger`) = **Checked (`1`)**
   - `Enable IPC Certification` (`enable_ipc_certification`) = **Checked (`1`)**
2. **Locked BOQ Headers / مقايسات مقفلة:**
   - Every target `BOQ Header` is **Locked** (`status = Locked`), with approved baseline quantities and unit rates. Member headers consolidated into one `IPC Contract Certificate` must belong to the same `Project`, `Company`, and `Contract Reference`.
3. **Active `Contract Commercial Profile` / الملف التجاري للعقد (حالة `Active`):**
   - **Contract Type / نوع العقد:** `Government Direct (Indicative BOQ)` | `Private Fixed BOQ` | `Re-measured Unit Price` | `Lump Sum`
   - **VAT Regime / النظام الضريبي:**
     - `Historical 5% Schedule Tax` (pre-18-July-2025 5% schedule tax)
     - `Law 157/2025 Existing (36% x 14%)` (transitional Decree 418/2025 effective 5.04%)
     - `Law 157/2025 General (14%)` (standard 14% VAT)
     - `Exempt / Other`
   - **VAT Withholding Regime / نظام خصم ضريبة القيمة المضافة:** `None` | `Full Employer Withholding (100%)` | `Government Direct Remittance (20% of VAT)`
   - **Progress Deduction Mode (`deduction_mode`) / نمط استقطاع التقدم (الاستقطاع المئوي للأعمال غير المكتملة):** `none` or `weighted`
   - **Rounding / التقريب:** `Rounding Precision` + `Rounding Mode` (`ROUND_HALF_UP` or `ROUND_HALF_EVEN`) + `Rounding Tolerance`
   - **Approval State / حالة الاعتماد:** Draft drafted by Contracts/Commercial → reviewed & activated (`Active`) by a different authorized user (`Contracts Manager`, `Accounts Manager`, or `Construction Owner`).
4. **Linked Governance Policies / السياسات المرتبطة:**
   - **`Contract Quantity Tolerance Policy`** — governs allowable variation percentage before `VO Attention Required` triggers (`AD-04`).
   - **`Advance Recovery Policy` (`سياسة استرداد الدفعة المقدمة`)** — tracks opening & remaining advance balance.
   - **Initial & Final `Retention Policy` records** — separate policies tracking cumulative initial retention (استبقاء أولي) and final retention (استبقاء نهائي) held.

---

## 4. Opening Baseline Certificate (`IPC-000`) & Mid-Contract Cutover
## 4. شهادة الرصيد الافتتاحي (`IPC-000`)

Every contract starts its Phase 2 IPC chain with a governed opening baseline **`IPC-000`**:
تبدأ سلسلة مستخلصات كل عقد بشهادة رصيد افتتاحي محكومة **`IPC-000`**:

1. **New Contract (Zero Opening) / عقد جديد (رصيد افتتاحي صفري):**
   - Creates `IPC-000` (standalone or contract-wide across member BOQ Headers) with zero prior certified quantities and zero financial balances.
2. **Mid-Contract Cutover (Previously Signed Legacy Certificates) / عقود قائمة (نقل رصيد مستخلصات سابقة موقعة):**
   - Record prior signed cumulative certified quantities per `BOQ Item` and opening `IPC Financial Summary` balances (`Gross Certified Work`, `Advance Recovery`, `Initial Retention`, `Final Retention`, `Approved Net Payable`) matching the last signed physical certificate.
   - If pre-cutover measurement history is unavailable in the ledger, complete `Pre-Opening History Unavailable` + `Pre-Opening Exception Note`.
   - Confirm `Advance Recovery Policy` remaining balance and Initial/Final `Retention Policy` cumulative balances align.
3. **Two-Step Governance Sign-Off (`Opening Locked` / `رصيد افتتاحي مقفل`):**
   - **Step A (Finance):** `Accountant` or `Accounts Manager` verifies opening balances against legacy ledgers (`verify_opening_baseline_finance` / `verify_contract_certificate_finance`).
   - **Step B (Commercial Lock):** `Contracts Manager` or `Construction Owner` locks `IPC-000` (`lock_opening_baseline_ipc` / `lock_contract_opening_certificate`). Status becomes **`Opening Locked` (`رصيد افتتاحي مقفل`)**.
4. **Invoicing Rule (`DEC-11`) / قاعدة الفوترة:**
   - `IPC-000` always carries `Invoicing Status = "Not Applicable (Opening)"` and **can never be linked to a `Sales Invoice`**. Regular monthly billing begins with **`IPC-001`**.

---

## 5. Monthly Certification Cycle (L2 → L3)
## 5. الدورة الشهرية لإعداد واعتماد المستخلص (L2 → L3)

> **Desk Lifecycle & Governance Controls / أزرار دورة العمل في الواجهة:**
> On any saved `IPC Calculation` or `IPC Contract Certificate` (excluding contract-bound member IPCs and terminal records), the top **`Workflow` (`سير العمل`)** dropdown provides direct one-click actions matching the active state: **`Verify Finance` (`تحقق المالية`)** / **`Opening Locked` (`رصيد افتتاحي مقفل`)** for `IPC-000`, **`Submitted for Certification` (`مقدم للاعتماد`)**, **`Owner Signed IPC Document` (`مستند مستخلص المالك الموقّع`)**, **`Returned`**, **`Commercial Approved` (`معتمد تجارياً`)**, and **`Reject`**. Initial period preparation/creation (`prepare_*`, `create_*_opening_*`) and `Contract Commercial Profile` activation run through your site's governed entry points. Commercial Reconciliation Workbench, overrides, D12 3-party stamps, PDF preview, bilingual printing, `IPC Adjustment` creation & approvals, Finance `Sales Invoice` linking, and the `IPC Register` report all operate directly inside Frappe Desk.

### Step-by-Step Monthly Flow / خطوات الدورة الشهرية

1. **L2 — Field Execution & QS Acceptance (`Progress Measurement`):**
   - Site Engineers submit `Progress Measurement` sheets (`Period Measurement` or `Dated Adjustment / Correction`) on or before the period `Cutoff Date`.
   - An independent `QS Engineer` (not the submitter) reviews evidence and accepts the sheet so quantities become eligible for certification.
2. **L3 Prepare (`Draft`):**
   - Commercial / QS prepares the certificate for the period (`IPC Period Start`, `IPC Period End`, `Cutoff Date`, optional `Committee Cap Qty`).
   - The system snapshots accepted measurement evidence (`IPC Measurement Snapshot`), calculates cumulative & period gross work, flags any `Uncertified WIP` and `VO Attention Required` exposure, and runs Engine B/C diagnostics.
   - Open the document in Desk to inspect the **Commercial Reconciliation Workbench** (Section 6).
3. **L3 Submit (`Submitted for Certification` / `مقدم للاعتماد`):**
   - Submits the prepared certificate to external Owner/Consultant review (or `Returned` back to `Draft` if rework is needed before consultant signing).
4. **L3 External Consultant Evidence & Override Reconciliation (`Consultant Signed — Pending Commercial Approval` / `موقّع من الاستشاري — بانتظار الاعتماد التجاري`):**
   - Attach the **private signed Owner/Consultant PDF** (`%PDF-`, validated SHA-256 checksum recorded in `Owner IPC Document SHA-256`), enter **`Owner IPC Reference`** (`owner_ipc_reference`) and **`Consultant Certified Date`** (`consultant_certified_date`), and apply any item/summary overrides with mandatory **Reason Codes** and **Override Reasons**.
   - **Negative Net Rule (`DEC-09`):** If `Approved Net Payable < 0`, status automatically enters **`Pending Reconciliation` (`بانتظار المطابقة`)** instead of proceeding directly to approval. Three independent stamps (**QS Engineer** + **Contracts Manager/Owner** + **Accountant/Accounts Manager**) are then recorded directly on the Desk Workbench.
5. **L3 Commercial Approval (`Commercial Approved` / `معتمد تجارياً`):**
   - An independent `Contracts Manager` or `Construction Owner` (distinct from preparer, submitter, and consultant-evidence recorder) grants final Commercial Approval.
   - Upon approval, the system becomes **strictly read-only** in Desk, computes & freezes **`Approved Snapshot SHA-256`**, snapshots closing `Advance Recovery` and Initial/Final `Retention` balances, updates `BOQ Item.quantity_certified` and `BOQ Header.total_certified_value`, and sets `Invoicing Status` to **`Pending Invoice`** (or **`Zero-Net Closed`** if both expected invoice gross due and approved cash due equal `0.00`).

### Certificate Workflow Statuses / حالات دورة حياة شهادة المستخلص

| Status (EN) | Arabic Translation (`ar.po`) | Form Editable? | Next Actions Allowed / الإجراءات التالية المسموحة |
|---|---|---|---|
| **Draft** | مسودة (`Draft`) | Yes (overrides/refresh via service) | Refresh Draft, Submit for Certification |
| **Submitted for Certification** | **`مقدم للاعتماد`** | No (awaiting consultant) | Return to Draft, Record Consultant Signed Evidence |
| **Returned** | مُرتجع (`Returned`) | Returned for rework | Revise & Resubmit / Refresh |
| **Consultant Signed — Pending Commercial Approval** | **`موقّع من الاستشاري — بانتظار الاعتماد التجاري`** | Workbench Overrides (`Override` button if permitted) | Edit Item Overrides, Commercial Approve, Reject |
| **Pending Reconciliation** | **`بانتظار المطابقة`** | Workbench Overrides + D12 Stamps | Record QS / Commercial / Finance Stamps → Commercial Approve or Reject |
| **Commercial Approved** | **`معتمد تجارياً`** | **Read-Only (Frozen)** | Print Bilingual Certificate, Link in `Sales Invoice`, Create `IPC Adjustment`, or Supersede (before invoicing) |
| **Opening Locked** | **`رصيد افتتاحي مقفل`** | **Read-Only (Frozen)** | Print Cover Sheet, Reference for `IPC-001`, Post-approval Adjustment |
| **Rejected** | مرفوض (`Rejected`) | **Read-Only (Terminal)** | Historical audit inspection only (never invoiced) |
| **Superseded** | **`مُستبدل بالإحلال`** | **Read-Only (Terminal)** | Replaced by new certificate version; historical snapshots preserved |

---

## 6. Commercial Reconciliation Workbench (`منصة المطابقة التجارية`) — Desk Guide
## 6. دليل استخدام منصة المطابقة التجارية في الواجهة

When you open any saved `IPC Calculation` or `IPC Contract Certificate`, Frappe automatically mounts the **Commercial Reconciliation Workbench** at the top of the form.

عند فتح أي سجل محفوظ من **شهادة المستخلص (`IPC Calculation`)** أو **شهادة مستخلص العقد (`IPC Contract Certificate`)**، تظهر **منصة المطابقة التجارية** تلقائيًا أعلى النموذج.

### 6.1 Top Form Action Buttons / أزرار شريط الأدوات العلوي

| Button (EN) | Arabic (`ar.po`) | When Visible | Function / الوظيفة |
|---|---|---|---|
| **`Refresh Workbench`** | **`تحديث منصة المطابقة`** | Always on saved docs | Reloads KPI cards, items schedule, financial bridge, and D12 panel from server. / *يعيد تحميل كافة بيانات وبطاقات المنصة.* |
| **`Print Bilingual Certificate`** | **`طباعة الشهادة ثنائية اللغة`** | Always on saved docs | Opens Frappe Print Preview with `Construction Bilingual IPC Calculation` or `Construction Bilingual IPC Contract Certificate`. |
| **`Preview Owner Signed PDF`** | **`معاينة ملف PDF الموقع`** | When `owner_ipc_document` PDF is attached | Opens modal displaying `Owner IPC Reference`, file **SHA-256 digest**, and embedded same-origin private PDF viewer. |
| **`Create IPC Adjustment`** | **`إنشاء تسوية مستخلص`** | Only when `Commercial Approved`, non-opening (`is_opening_baseline = 0`), and standalone (or top-level Contract Certificate) | Opens a pre-filled new `IPC Adjustment` form targeting this certificate. / *يفتح نموذج تسوية مستخلص جديد مرتبط بهذه الشهادة.* |
| **`Workflow` (`Verify Finance`, `Opening Locked`, `Submitted for Certification`, `Owner Signed IPC Document`, `Returned`, `Commercial Approved`, `Reject`)** | **`سير العمل` (`تحقق المالية`، `رصيد افتتاحي مقفل`، `مقدم للاعتماد`، `مستند مستخلص المالك الموقّع`، `معتمد تجارياً`)** | State-gated on non-terminal standalone `IPC Calculation` / `IPC Contract Certificate` docs | Executes the active lifecycle transition directly from Desk and reloads the form (`Opening Baseline` verify/lock, submit, attach signed consultant PDF + Ref + Date, return with reason, commercial approve, or reject with reason). |

### 6.2 Top 11 KPI Cards / بطاقات مؤشرات الأداء (11 بطاقة)

1. **`Contract Revised Value`** — Total approved contract value (after approved variations). / *القيمة التعاقدية المعدّلة.*
2. **`Cumulative Accepted Measured Value`** — Value of QS-accepted L2 progress measurements up to cutoff. / *قيمة الأعمال المنفذة المقبولة من الحصر.*
3. **`System Calculated Gross`** — Engine-computed gross value prior to owner overrides. / *إجمالي قيمة النظام قبل تعديل الاستشاري.*
4. **`Owner Certified Gross`** — Gross value reported from the consultant-signed certificate. / *إجمالي القيمة المعتمدة من الاستشاري.*
5. **`Approved Gross`** — Final approved cumulative/period valuation figure. / *إجمالي القيمة المعتمدة نهائيًا.*
6. **`Total Override Variance`** — Net variance between approved and system gross (amber warning if ≠ 0). / *إجمالي فروق المطابقة والتسويات.*
7. **`Approved Net Payable`** — Final cash due for payment (red alert if negative, green if ≥ 0). / *صافي المستحق المعتمد للدفع.*
8. **`Total Uncertified WIP Value`** — Accepted measured work not yet certified (`Measured - Certified`; amber if > 0). / *قيمة الأعمال المنفذة غير المعتمدة بعد.*
9. **`Remaining Advance Balance`** — Advance balance remaining after this certificate (`Unavailable (not snapshotted)` on legacy un-snapshotted docs). / *رصيد الدفعة المقدمة المتبقي.*
10. **`Initial Retention Held`** — Cumulative initial retention balance held. / *إجمالي الاستبقاء الأولي المحجوز.*
11. **`Final Retention Held`** — Cumulative final retention balance held. / *إجمالي الاستبقاء النهائي المحجوز.*

### 6.3 Filters & BOQ Item Schedule / التصفية وجدول بنود المقايسة

- **4 Toggle Filter Buttons / أزرار التصفية:**
  - `Show Only Items With Variance` — filters to rows where owner/approved values diverge from system calculations.
  - `Show Only Uncertified WIP > 0` — highlights items with measured work exceeding certified quantities.
  - `Show Only VO Attention Required` — displays items carrying the **`VO Attention Required` (`يتطلب مراجعة أمر تغيير`)** badge where measured/certified quantities exceed contractual tolerance ceilings (`AD-04`).
  - `Show Only Negative / D12 Lines` — isolates negative-movement items requiring D12 classification.
- **Search Box (`Filter by item or structure...`):** instant client-side filter by `BOQ Item`, `BOQ Header`, `BOQ Structure`, WBS path, or `Override Reason Code`.
- **Per-Item Row Actions (`Actions`):**
  - **`Evidence`**: opens **Measurement & PDF Evidence Drill-Down** showing every underlying `BOQ Item Stage` / Node, `Location / WBS`, `Cum Accepted`, `Progress Ded %` (تعلية), clickable `Progress Measurements` links, clickable `BOQ Revisions` links, plus the signed PDF reference and embedded preview.
  - **`Rate Bands`**: opens **Rate Bands Valuation Breakdown** showing banded pricing thresholds (`From Qty`, `To Qty`, `Unit Rate`) or uniform contract rate (`AD-01` / Rate Basis Snapshot).
  - **`Override`** *(shown only while overrides are editable prior to terminal approval)*: opens **Edit Item Override** modal to edit `Certified Cum Qty`, `Committee Cap Qty (leave blank to clear)`, `Owner Certified Value`, `Override Reason Code` (`Consultant Disputed Qty`, `Rate Pending`, `Owner Deduction Format`, `Retention Adjustment`, `Rounding`, `Committee Cap`, `Advance Adjustment`, `Other`), `Override Reason`, and `D12 Negative Classification` (`None`, `Quantity Movement`, `Value Movement`, `Commercial Adjustment`), then click **`Save Override`**. Whenever approved qty/value diverges from system or un-capped measured qty, both `Override Reason Code` and `Override Reason` are mandatory.

### 6.4 Financial Summary Reconciliation (`AD-07`) & D12 Panel / ملخص التسوية المالية ولوحة الحوكمة

- **Financial Summary Reconciliation (`AD-07`):** displays **`System`**, **`Owner`**, **`Approved`**, **`Variance`**, and **`Prior -> Current Cum`** across all 17 standardized financial components:
  1. `Gross Certified Work (Original)` (أعمال المقايسة الأصلية)
  2. `Gross Certified Work (Variations)` (أعمال أوامر التغيير)
  3. `Gross Certified Value (Total)` (إجمالي الأعمال المعتمدة)
  4. `Stockpiled Materials (Net)` (`تشوينات` / `FD-22`)
  5. `Materials Price Differences` (`فروق أسعار` / `FD-23`)
  6. `VAT Added` (ضريبة القيمة المضافة المضافة)
  7. `VAT Withheld` (ض.ق.م المستقطعة / الموردة مباشرة)
  8. `Advance Recovery` (استرداد الدفعة المقدمة)
  9. `Initial Retention` (الاستبقاء الأولي / ضمان الأعمال)
  10. `Final Retention` (الاستبقاء النهائي)
  11. `Insurance / Social Insurance` (التأمينات الاجتماعية)
  12. `Tax Withholding` (`1%` ضريبة الخصم والتحصيل)
  13. `Penalty / Liquidated Damages` (غرامات التأخير — cash deduction, not a VAT reversal)
  14. `Commercial Adjustment` (تسويات تجارية)
  15. `Other Deductions / Additions` (خصومات / إضافات أخرى)
  16. `Tax Adjustment / Reference` (تسوية / مرجع ضريبي)
  17. `Approved Net Payable` (صافي المستحق المعتمد للدفع)
- **D12 Negative & Adjustment Governance Panel:** displays Case 1 negative line count, Case 2 negative-net reconciliation stamp status (`QS`, `Comm`, `Fin`), Case 3 `Zero-Net / FD-12 Status`, any active **`FD-06` block notice**, **`Record QS Stamp` / `Record Commercial Stamp` / `Record Finance Stamp`** buttons (when `Pending Reconciliation`), and clickable Case 4 links to related `IPC Adjustment` documents.

---

## 7. Official Bilingual Print Packages & Audit Appendix
## 7. حزمة الطباعة الرسمية ثنائية اللغة وملحق التدقيق

Both print formats render full **English & Arabic RTL (`dir="auto"` / `.ar-rtl`)** layout formatted for A4 landscape:
- Single-header certificates use **`Construction Bilingual IPC Calculation`** (`IPC Calculation`).
- Multi-header contract certificates use **`Construction Bilingual IPC Contract Certificate`** (`IPC Contract Certificate`).

### Print Package Sections / أقسام الشهادة المطبوعة

1. **Cover Sheet & KPI Strip (`ملخص المستخلص` / Cover Sheet):** Bilingual Company, Customer, Employer Authority, Project, BOQ Headers, Certificate Period & Cutoff Date, Currency & VAT/WHT Regimes, `Sales Invoice` link status, `Owner IPC Ref & Date`, and 5 KPI boxes (`Prior Cum. Net Work`, `Current Cum. Net Work`, `Period Certified Work`, `Gross Invoice Due (Incl. VAT)`, `Approved Net Payable (Cash Due)`).
2. **Financial Summary Bridge & Running Policy Balances:** Full component breakdown (`Cumulative Previous`, `Period Approved`, `Cumulative Current`), running balances (`Remaining Advance Balance`, `Initial Retention Held`, `Final Retention Held`), and **Amount in Words (`المبلغ كتابةً (فقط لا غير)`)** in both English and Arabic.
3. **Multi-Party Signatures Block:** Prepared By, Submitted By, Consultant / Owner Cert (`Ref`, `Date`, `By`), Commercial Approval, Finance / Linked Invoice.
4. **Owner Certificate Schedule (Columns `A–R`) per BOQ Header:**
   - `A` (`#`), `B` (`Ref`), `C` (`Description` EN + AR, with `VO Attention Required` & `Committee Cap` badges), `D` (`UOM` EN/AR), `E` (`Unit Qty`), `F` (`Contract Qty`), `G` (`Rate`), `H` (`Contract Val`), `I` (`Prior Qty`), `J` (`Period Qty`), `K` (`Curr Cum Qty`), `L` (`Gross Val`), `M` (`Ded %` / نسبة الاستقطاع), `N` (`Ded Val`), `O` (`Note`), `P` (`Net Val`), `Q` (`Book`), `R` (`Page`), plus BOQ Header subtotals (`L`, `N`, `P`).
5. **Measurement Evidence Index (`فهرس مستندات الحصر والقياس`):** Stage/Node, Location/WBS, Cum. Accepted, Retention %, linked `Progress Measurement` IDs, line count, and `BOQ Quantity Revision` IDs.

### Enabling the Internal Reconciliation & Audit Appendix / تفعيل ملحق التدقيق الداخلي

By default, **`Print Bilingual Certificate` (`طباعة الشهادة ثنائية اللغة`)** prints the external Owner/Customer-facing package (`include_audit_appendix = 0`).

To append the internal **Reconciliation & Override Audit Appendix** (System vs. Owner vs. Approved Net Payable, reason codes, SHA-256 digests for `Evidence`, `Approved Snapshot`, and `Owner IPC Doc`, Engine B/C `Uncapped B` / `Capped B` / `Cap Artifact` / `Rate Mix` decomposition, and `Sales Invoice Link Audit Trail`), append **`&include_audit_appendix=1`** to the Frappe `/printview` URL (for example: `/printview?doctype=IPC+Contract+Certificate&name=<CERT_NAME>&format=Construction+Bilingual+IPC+Contract+Certificate&include_audit_appendix=1`) or pass `include_audit_appendix=1` when requesting print context.

---

## 8. Finance Invoicing & AR Settlement (`Sales Invoice` & `Payment Entry`)
## 8. الفوترة المالية والتحصيل المحاسبي (`Sales Invoice` و `Payment Entry`)

**No Automatic Invoice Generation (`DEC-10`):** Commercial approval never creates a `Sales Invoice` automatically. Finance always creates and verifies the invoice manually in Desk.
**لا يتم إنشاء فواتير تلقائيًا (`DEC-10`):** يقوم المحاسب أو مدير الحسابات بإنشاء الفاتورة ومراجعتها يدويًا عبر الواجهة:

### Step-by-Step Invoicing Flow / خطوات إنشاء وربط فاتورة المبيعات

1. Open **Accounting → Sales Invoice → New (`فاتورة مبيعات جديدة`)** *(authorized roles: `Accountant`, `Accounts Manager`)*.
2. Set **`Company`**, **`Project`**, **`Customer`**, and **`Currency`** to match the approved certificate.
3. Check **`Is IPC Invoice`** (`is_ipc_invoice = 1`).
   - The system automatically checks **`Disable Rounded Total`** (`disable_rounded_total = 1`, required by `DEC-03` so Egyptian tax/gross tie-out is never altered by ERPNext rounding).
   - **Summary-Only Rule (`DEC-04`):** Any construction BOQ/Progress-Billing detail fields (`boq_header`, `boq_structure`, `boq_item`, `boq_item_stage`, `is_progress_billing`) on `Sales Invoice Item` rows are forbidden and automatically cleared with an orange alert.
4. Click **`Link Approved IPC` (`ربط مستخلص معتمد`)** on the form toolbar.
   - Only `Commercial Approved` certificates matching that `Company`, `Project`, `Customer`, and `Currency` that have not already been linked are listed.
   - Click **`Link Certificate`** beside the target certificate (if **`FD-06 Blocked`** badge is displayed on a negative-net certificate, invoicing is blocked until `FD-06` is unlocked).
   - The system populates the 1-row **`IPC Summary`** table (`Sales Invoice IPC Summary`) and refreshes the live tie-out banner at the top of the invoice.
5. Add **at least one summary income line** in the **`Items`** table (e.g., a generic Contract Works / Summary Income item) with `Amount` = **`Gross Certified Value` (Ex-VAT net before VAT, or VAT-inclusive gross when `prices_include_vat = 1`)** and apply the contract's **`Taxes and Charges`** template matching `VAT Added Summary`.
   - **Important (`FD-07` Option-1 Rule):** Put gross certified billing & VAT on the `Sales Invoice` so **`Grand Total`** equals **`Expected Invoice Gross Due (Incl. VAT)`**; Advance Recovery, Retention, `20%` Direct VAT Remittance, `1%` WHT, Social Insurance, and Penalties are accounted at settlement (`Payment Entry` / Journal allocations), **not** deducted from the ETA taxable invoice total.
6. Check the **Live Tie-Out Banner** at the top of the `Sales Invoice`:
   - **Green Banner (`role="status"`):** **`Reconciled — IPC <IPC_NUMBER> ties to Sales Invoice`** — confirms `Disable Rounded Total = 1`, `Grand Total == Gross Due incl. VAT`, `Net Total == Ex-VAT Certified Work`, `Taxes Total == VAT Added`, and `Reconciled Cash Due == Approved Net Payable`. Includes an **`Inspect IPC Evidence & Signed PDF`** button opening the certificate in a new tab.
   - **Red Banner (`role="alert"`):** **`Variance Detected — Server Submit Will Block Until Reconciled`** — lists exact field-by-field variances (`Grand Total`, `Net Total`, `Taxes Total`, `Reconciled Cash Due`, or unchecked `Disable Rounded Total`). Server-side submit is fail-closed and blocks until reconciled within the profile's `Rounding Tolerance`.
7. **Save Draft (`مسودة فاتورة مرتبطة` / `Draft Invoice Linked`):** Once saved in Draft, the certificate shows `Draft Invoice Linked` (contributing **`0.00`** to `Total Invoiced Gross` and `Total Open AR Outstanding` in the `IPC Register` until submitted).
8. **Submit (`إرسال / اعتماد الفاتورة`):** Submitting enforces the `1:1` unique invoice lock (`active_ipc_lock`), transitions certificate `Invoicing Status` → **`Invoiced`**, and writes an **`IPC Invoice Link Audit`** entry.
9. **AR Settlement (`Payment Entry`):** Record customer receipts (`Payment Entry`) against the submitted `Sales Invoice`. Live ERPNext `outstanding_amount` updates the **`IPC Register and Contract Financial Status`** automatically (`Unpaid` → `Partially Paid` → `Paid`).
10. **Cancelling & Re-Issuing an IPC `Sales Invoice` / إلغاء الفاتورة وإعادة الإصدار:**
    - Only `Accountant` or `Accounts Manager` may cancel a submitted IPC `Sales Invoice`.
    - **Mandatory Step:** Fill in the **`IPC Cancellation Reason`** (`ipc_cancellation_reason`) field on the submitted invoice **before** clicking Cancel.
    - Cancellation releases the `1:1` lock, logs the cancellation in `IPC Invoice Link Audit`, transitions the certificate's `Invoicing Status` → **`Invoice Cancelled — Re-issue Required` (`الفاتورة ملغاة — يلزم إعادة الإصدار`)**, and preserves `Commercial Approved` so Finance can link a fresh replacement `Sales Invoice`.

### Special Invoicing Cases (`FD-12` vs. `Zero-Net Closed`) / الحالات الخاصة للفوترة

- **`FD-12` Zero-Cash Tax Invoice:** When `Expected Invoice Gross Due > 0` (taxable work / materials / VAT exists) even though `Approved Cash Due = 0.00` (fully offset by Advance Recovery / Retention / Deductions), a `Sales Invoice` **still ties out** for the positive tax/invoice gross while `Reconciled Cash Due` equals `0.00`.
- **`Zero-Net Closed` (`مغلق بصافي صفري`):** When **both** `Expected Invoice Gross Due == 0.00` and `Approved Net Payable == 0.00`, no `Sales Invoice` is needed and the certificate closes cleanly as **`Zero-Net Closed`**.

---

## 9. Post-Approval Corrections (`IPC Adjustment`) & Governed Supersession
## 9. التسويات بعد الاعتماد (`IPC Adjustment`) والإحلال المحكوم

Once a certificate is **`Commercial Approved`** or **`Opening Locked`**, its frozen figures and snapshots are permanently immutable — never edit or delete approved certificates. Instead, use **`IPC Adjustment`**:

### 9.1 Creating & Processing an `IPC Adjustment` / إنشاء ومراجعة تسوية مستخلص

1. On any eligible `Commercial Approved` (standalone or Contract Certificate) record, click **`Create IPC Adjustment` (`إنشاء تسوية مستخلص`)**, or create a new **`IPC Adjustment`** selecting `Source Certificate Type` (`IPC Calculation` or `IPC Contract Certificate`) and target certificate.
2. Select **`Adjustment Type`** & **`Financial Effect`**:
   - **`Adjustment Type`:**
     - `Item Qty/Value Correction` — adjust quantities/values on affected `BOQ Item` rows (`Affected BOQ Items`).
     - `Financial Deduction/Retention Adjustment` — adjust `Advance Recovery Delta`, `Initial Retention Delta`, `Final Retention Delta`, or `Adjusted Net Payable`.
     - `Item Reversal` — reverse previously approved item quantities/values.
     - `Full Certificate Supersession` — governed replacement of an un-invoiced (or cancelled-invoice) certificate.
   - **`Financial Effect`:**
     - `Carry Into Next IPC` — layers the approved adjustment onto the effective baseline used by the next certificate (e.g., stacked adjustments `100 → 90 → 80` chain cleanly).
     - `Issue Supplementary/Credit Invoice` — flags supplementary billing / credit handling (note: negative supplementary/credit invoices display the orange **`FD-06 notice`** banner and stay blocked when `negative_ipc_invoicing_enabled = 0`).
     - `Supersede Prior Unsettled Invoice` — valid for Full Certificate Supersession when no active submitted/draft invoice blocks replacement.
3. Attach **`Supporting Evidence (Private PDF)`** (`%PDF-`, validated SHA-256) and enter mandatory **`Reason`**.
4. **Manual vs. Auto-Stacked Net Payable (`Adjusted Net Payable`):**
   - Checking **`Manual Adjusted Net Payable`** locks an explicitly entered cash-due figure.
   - Unchecking **`Manual Adjusted Net Payable`** clears manual entry and recalculates net payable automatically from the active effective baseline plus deltas.
5. **Desk Toolbar Workflow (SoD Enforced):**
   - **`Verify Finance` (`تحقق المالية`):** Clicked by an independent `Accountant` or `Accounts Manager` to lock `Finance Verified Snapshot SHA-256` against the reviewed PDF and figures. **Caution:** editing `affected_boq_items`, policy deltas, `adjusted_net_payable`, or `supporting_evidence` after Finance verification **invalidates** the Finance verification hash and requires fresh Finance verification before approval.
   - **`Approve Adjustment` (`اعتماد التسوية`):** Clicked by an independent `Contracts Manager` or `Construction Owner` (must differ from both preparer and Finance Verifier). Freezes snapshots and updates effective baseline / policy balances (or executes atomic Full Certificate Supersession).
   - **`Reject Adjustment` (`رفض التسوية`):** Prompts for a mandatory **`Rejection Reason`** and closes the adjustment as `Rejected`.

### 9.2 Governed Supersession Rules / قواعد الإحلال المحكوم

- Allowed **only** when the original certificate has **no active `Sales Invoice`** (`Pending Invoice` or `Invoice Cancelled — Re-issue Required`).
- Atomically creates the replacement certificate, sets `Supersedes` / `Superseded By` links, preserves the prior certificate as **`Superseded` (`مُستبدل بالإحلال`)** with all historical hashes intact, and updates BOQ rollups cleanly without double counting.

---

## 10. Reading & Reconciling `IPC Register and Contract Financial Status`
## 10. قراءة ومطابقة تقرير «سجل المستخلصات والحالة المالية للعقود»

Open Desk → **`IPC Register and Contract Financial Status` (`سجل المستخلصات والحالة المالية للعقود`)**. The report runs live (`prepared_report = 0`), enforces whole-IPC `User Scope Context`, and computes all amounts using exact `Decimal` arithmetic.

### 10.1 Filters / عوامل التصفية (10 مرشحات)

| Filter / المرشح | Type & Default | Purpose / الغرض |
|---|---|---|
| `Company` | Link (defaults to user's default Company) | Restrict to one Company (also enables currency KPI cards). |
| `Project` | Link (filtered by Company) | Restrict to one Project. |
| `Customer` | Link | Restrict to one Customer. |
| `BOQ Header` | Link (filtered by Project) | Inspect certificates covering a specific BOQ Header. |
| `Contract Type` | Select (`All` or 4 contract types) | Filter by `Contract Commercial Profile.contract_type`. |
| `IPC Status` | Select (`All` or 9 workflow statuses) | Isolate Draft, Pending Reconciliation, Commercial Approved, Superseded, etc. |
| `Invoicing Status` | Select (`All` or 6 invoicing statuses) | Find `Pending Invoice`, `Draft Invoice Linked`, `Invoiced`, or `Invoice Cancelled — Re-issue Required`. |
| `From Cutoff Date` / `To Cutoff Date` | Date range | Filter by certificate `Cutoff Date`. |
| `Certificate Scope` | Select (Default: **`Top-Level Certificates` / `الشهادات الرئيسية فقط`**) | **`Top-Level Certificates`** shows Contract Certificates + standalone IPCs while hiding member rows to prevent double-counting. Also choose `Contract Certificates Only` (`شهادات العقود فقط`), `Standalone IPCs Only` (`المستخلصات المنفردة فقط`), or `Include Member IPCs` (`تضمين المستخلصات الأعضاء`, member rows suppress duplicate policy balances with `—`). |

### 10.2 Summary KPI Cards & Multi-Currency / Draft Rules / البطاقات الإجمالية

| KPI Card (EN) | Arabic (`ar.po`) | Calculation & Important Rules / طريقة الحساب والقواعد |
|---|---|---|
| `Certificates Shown` | **`الشهادات المعروضة`** | Count of rows currently displayed in the grid. |
| `Active Approved Certificates` | **`الشهادات المعتمدة النشطة`** | Non-member, non-opening rows in `Commercial Approved` / `Opening Locked`. |
| `Reconciliation Mismatches` | **`حالات عدم التطابق`** | Count of rows with any mismatch (Green `0` = healthy; Red `> 0` = inspect `Reconciliation Notes`). |
| `Total Period Approved Gross` | **`إجمالي الأعمال المعتمدة للفترات`** | Shown when active approved rows share a single invoice currency (otherwise `Mixed Currencies` prompt). |
| `Total Approved Net Payable` | **`إجمالي صافي المستحق المعتمد للدفع`** | Sum of `Approved Net Payable` for active single-currency certificates. |
| `Total Invoiced Gross` | **`إجمالي الفواتير المصدرة`** | Sums **`Invoice Total`** strictly across **submitted (`docstatus = 1`)** `Sales Invoice`s (**Draft linked invoices contribute `0.00`** until submitted, and revert to `0.00` if cancelled). |
| `Total Open AR Outstanding` | **`إجمالي الأرصدة المفتوحة بالذمم المدينة`** | Sums live ERPNext `outstanding_amount` in AR currency for submitted invoices (`Mixed AR Currencies` prompt if receivable accounts span multiple AR currencies). |

### 10.3 Complete 44-Column Reference / دليل أعمدة التقرير (44 عمودًا)

1. **Contract & Identity (9 cols):** `Company`, `Project`, `Contract Reference`, `BOQ Header(s)`, `Contract Type`, `Customer`, `Currency`, `Original Contract Value` *(frozen snapshot)*, `Revised Contract Value` *(frozen snapshot)*.
2. **Certificate Scope & Lifecycle (9 cols):** `Certificate Scope`, `Seq`, `Certificate Doc`, `IPC Number`, `Period Start`, `Period End`, `Cutoff Date`, `Workflow Status`, `Invoicing Status`.
3. **Cumulative Valuation & Diagnostics (6 cols):** `Cum. Accepted Measured Value`, `Cum. System Calculated Gross`, `Cum. Approved Gross`, `% of Revised Contract`, `Uncertified WIP Value`, `Override Variance Total`.
4. **Period Financial Bridge & Running Policy Balances (9 cols):** `Period Approved Gross`, `Period Advance Recovery`, `Period Initial Retention`, `Period Final Retention`, `Period Other / Tax Summary`, `Approved Net Payable`, `Remaining Advance Balance`, `Cum. Initial Retention Held`, `Cum. Final Retention Held`.
   - Note on **`Unavailable (not snapshotted)` (`غير متاح (لم تُحفظ اللقطة)`)**: appears on older terminal certificates created before closing balance snapshots existed — the register never substitutes live mutable policy balances onto frozen history.
5. **Linked Invoice & Tie-Out (5 cols):** `Linked Sales Invoice`, `Invoice Posting Date`, `Expected Invoice Total`, `Invoice Total`, `Invoice Variance`.
6. **Common-Currency AR & Reconciliation (6 cols):**
   - `AR Currency`, `Invoice Total (AR Currency)`, `Paid Amount (AR Currency)`, `ERPNext AR Outstanding (AR Currency)`: shows live receivable balances in the customer receivable account's currency (`party_account_currency`), supporting foreign-currency billing booked against a Company-currency receivable account.
   - `AR Reconciliation Status` & `Reconciliation Notes`: color-coded live tie-out status and exact diagnostic explanation.

### 10.4 Reading `AR Reconciliation Status` & Fixing Mismatches / حالات المطابقة وإجراءاتها

| Displayed Status (EN / AR) | Color | Meaning & Required Action / المعنى والإجراء |
|---|---|---|
| `Draft Linked (Reconciled)` / `مسودة مرتبطة (متطابقة)` | Green | Linked Draft `Sales Invoice` ties out; submit invoice to recognize `Total Invoiced Gross` & AR. |
| `Invoiced — Unpaid (Reconciled)` / `مفوترة — غير مسددة (متطابقة)` | Green | Submitted invoice reconciles cleanly; awaiting `Payment Entry`. |
| `Invoiced — Partially Paid (Reconciled)` / `مفوترة — مسددة جزئياً (متطابقة)` | Green | Partial receipt recorded via `Payment Entry`; monitor remaining `ERPNext AR Outstanding`. |
| `Invoiced — Paid (Reconciled)` / `مفوترة — مسددة (متطابقة)` | Green | Fully settled; zero AR remaining. |
| `Zero-Net Closed (Reconciled)` | Green | Zero gross & zero cash due (`FD-12`); closed without invoice. |
| `Pending Invoice` | Default | Approved and ready for Finance to link via `Link Approved IPC`. |
| `Opening Baseline (Not Invoiced)` / `Pending Commercial Approval` / `Superseded (Historical)` / `Rejected (No Invoice)` | Default | Expected non-invoiced lifecycle state. |
| `Invoice Cancelled — Re-issue Required` / `الفاتورة ملغاة — يلزم إعادة الإصدار` | **Amber** | Prior linked `Sales Invoice` was cancelled; Finance should create & link a replacement `Sales Invoice`. |
| `Permission Required` | Default | Caller can view the commercial certificate but lacks `Sales Invoice` read permission; linked invoice & AR amounts are redacted (`restricted`) — have `Accountant` / `Accounts Manager` inspect invoice tie-out. |
| `Mismatch — Invoice / AR Discrepancy` / `عدم تطابق — فرق في الفاتورة أو الذمم المدينة` | **Red** | Read `Reconciliation Notes`: fix `Disable Rounded Total`, summary line/tax amounts (`Invoice Variance`), Company/Customer/Currency mismatch, `active_ipc_lock`, or out-of-bounds AR. |
| `Mismatch — Missing Linked Sales Invoice` | **Red** | Certificate points to a missing invoice record — audit `IPC Invoice Link Audit` and restore link/status. |
| `Mismatch — Unexpected Invoice Lock` | **Red** | Status is `Pending Invoice` or `Re-issue Required`, yet a lock/link remains on a `Sales Invoice` — clear orphaned Draft or contact admin. |
| `Mismatch — Opening IPC Linked` / `Active Invoice on Non-Approved IPC` / `Zero-Net Closed Conflict` / `Invalid Invoicing Status` | **Red** | Governance integrity conflict (`DEC-11`, `FD-12`, or non-approved certificate linked) — freeze billing and escalate to Finance & Administrator. |

---

## 11. Common Messages & Troubleshooting (EN ↔ AR)
## 11. الأخطاء الشائعة وحلها

| What You See / الرسالة أو الحالة | Cause & Resolution / السبب والإجراء المطلوب |
|---|---|
| `Enable IPC Certification in Construction Settings...` | Ask Administrator to enable `Construction Settings.enable_ipc_certification` after verifying Phase 1 prerequisites (`§3`). |
| **`FD-06 Blocked`** badge in Picker / **`FD-06 notice`** on `IPC Adjustment` | Certificate has negative net payable or negative credit effect while `negative_ipc_invoicing_enabled = 0`. Use 3-party reconciliation (`Pending Reconciliation`) and `Carry Into Next IPC` unless Tax Advisor + Finance authorize unlocking `FD-06`. |
| `Disable Rounded Total must be checked on an IPC Sales Invoice (FD-07 / DEC-03)` | Ensure `Disable Rounded Total` (`disable_rounded_total`) stays checked (`1`) on the `Sales Invoice`. |
| `DEC-04: Construction BOQ/Progress Billing detail cannot be entered...` | Remove per-BOQ item links (`boq_header`, `boq_item`, `boq_item_stage`, `is_progress_billing`) from `Sales Invoice Item`; link the certificate only through `Link Approved IPC` (`IPC Summary` table). |
| `Segregation of Duties violation...` | A different user with the required explicit role must perform Verification / Commercial Approval / Negative Stamp (`Administrator` cannot bypass SoD). |
| `IPC Adjustment` approval asks for Finance re-verification | Editing quantities, financial deltas, manual net payable, or supporting PDF after **`Verify Finance`** clears the SHA-256 seal — an independent Accountant/Accounts Manager must click **`Verify Finance`** again. |
| `IPC Cancellation Reason is required when cancelling an IPC Sales Invoice` | Enter text in **`IPC Cancellation Reason`** on the submitted `Sales Invoice` before cancelling. |
| `Not permitted` / empty register for restricted user | Active `User Scope Context` is missing or partial-WBS (`§2.3`); whole-BOQ scope is required for IPCs and the Register report. |
| `Mixed Currencies — Filter by Company or Currency` | Filter the `IPC Register` by a single `Company` or `Customer` to display currency totals in KPI cards. |

---

## 12. Bilingual Quick Glossary (EN ↔ AR)
## 12. مسرد المصطلحات ثنائي اللغة

| English Term | Arabic Term (`ar.po` / Domain) | Meaning / الشرح |
|---|---|---|
| `IPC Calculation` | **`شهادة المستخلص`** | Single-BOQ-Header Interim Payment Certificate. |
| `IPC Contract Certificate` | **`شهادة مستخلص العقد`** | Multi-header consolidated Contract Certificate. |
| `Commercial Reconciliation Workbench` | **`منصة المطابقة التجارية`** | Interactive Desk review dashboard on every certificate. |
| `IPC Register and Contract Financial Status` | **`سجل المستخلصات والحالة المالية للعقود`** | Cross-contract valuation, invoicing, and live AR report. |
| `Advance Recovery Policy` | **`سياسة استرداد الدفعة المقدمة`** | Contract advance balance and recovery configuration. |
| `VO Attention Required` | **`يتطلب مراجعة أمر تغيير`** | Quantity exceeded contractual tolerance without approved VO. |
| `Uncertified WIP` | أعمال منفذة غير معتمدة (`حصر مقبول غير مفوتر`) | Accepted L2 measured work minus certified quantities. |
| `Stockpiled Materials (تشوينات)` | **`تشوينات المواد بالموقع`** | Contract-governed stockpiled materials on site (`FD-22`). |
| `Materials Price Differences` | **`فروق الأسعار`** | Price escalation adjustments (`FD-23`, e.g., Law 84/2017). |
| `Progress Deduction % (تعلية)` | **`نسبة الاستقطاع للأعمال غير المكتملة`** | Technical deduction percentage (`M`) applied to incomplete stages/items. |
| `Link Approved IPC` | **`ربط مستخلص معتمد`** | Finance Desk button binding an invoice to a certificate. |
| `Invoice Cancelled — Re-issue Required` | **`الفاتورة ملغاة — يلزم إعادة الإصدار`** | Invoicing state allowing clean re-issue after cancellation. |
| `Unavailable (not snapshotted)` | **`غير متاح (لم تُحفظ اللقطة)`** | Historical record predating closing balance snapshots. |

---

## Appendix A — Evidence & Verification

| Evidence | Location | Result |
|---|---|---|
| IPC & app offline suite (`tests_offline`) | `tests_offline/test_ipc_engine_rules.py`, `test_ipc_service_contracts.py`, `test_ipc_workflow_offline.py`, `test_ipc_slice_2b_offline.py` … `2d_offline.py`, `test_audit_remediation_2026_12_07.py` | 449 passed, 94 subtests passed (`tests_offline` full suite at `f9d05ef`; prior `c8a2cf2`: 436 passed + 90 subtests) |
| IPC live regression on `v16.localhost` | `construction/tests/test_ipc_slice_2a.py` … `test_ipc_slice_2d.py`, `test_hook_regression.py` | 29/29 passed (Slice 2D live acceptance suite at `c8a2cf2` baseline; `test_ipc_slice_2d.py` AR assertions updated for `F-12` at `f9d05ef`, pending next site run) |
| IPC Register report UI | `construction/tests/test_ipc_register_report_ui.js` | `node --test` pass (`232` JS tests across 15 files) |
| IPC Workbench / Sales Invoice UI | `construction/tests/test_ipc_workbench_ui.js`, `test_ipc_sales_invoice_ui.js` | `node --test` pass (`9` passed across both IPC UI files at `c8a2cf2`) |
| Synthetic 6-surface browser acceptance | `PHASE2_IPC_PLAN.md` §26.2C | Saved workbench, both bilingual prints, contract certificate, Draft invoice summary/picker, register report — 0 JS errors |
| Schema/deployment verification | `PHASE2_IPC_PLAN.md` §26.2 | All three unique lock indexes present; both print formats deployed |

> Counts are the record at their date. Re-run on the current candidate before quoting them as a fresh pass. Closure Pack `Q1–Q6` is Owner-approved operationally (`0f52ade`; final Regime B ETA XML tag choice deferred until ETA integration), Step 2 CI localization gates pass, and security/functional audit findings `SEC-01`–`SEC-11` / `F-02`..`F-13` are remediated at `f9d05ef`; this appendix does not close `FD-11` or `BOQ-01`–`BOQ-20`.
