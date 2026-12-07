# أدلة المهام / Task Guides (Arabic / English)

Core tasks in both languages, using the reviewed Arabic terminology shipped in the app.
Tested behavior on the rehearsal site; internal engineering evidence is tracked separately.

---

## 1. استيراد جدول الكميات من Excel / Importing a BOQ from Excel

**EN:** Open a Draft BOQ Header → Actions → **Import Excel** → attach the workbook → **Validate**.
The preview shows row, section, item and warning counts and nothing is saved yet. Check the
detected layout (Structured / Semi-Structured / Flat), confirm the mode, then choose
**Confirm Import**. The dialog closes on success; the items appear under the header.
Re-importing the same file is refused with "already exists" — no duplicates are created.

**AR:** افتح رأس جدول كميات بحالة مسودة ← الإجراءات ← **استيراد من Excel** ← أرفق المصنف ←
**تحقَّق**. تعرض المعاينة أعداد الصفوف والأقسام والبنود والتحذيرات ولا يُحفظ أي شيء بعد.
تحقق من التخطيط المكتشف (منظَّم / شبه منظَّم / مسطَّح)، وأكِّد الطريقة، ثم اختر **تأكيد
الاستيراد**. يُغلق الحوار عند النجاح وتظهر البنود تحت الرأس. إعادة استيراد الملف نفسه
مرفوضة برسالة وجود مسبق — لا تُنشأ أي تكرارات.

## 2. إدخال القياسات والاعتماد / Recording measurements and certification

**EN:** A site engineer records executed quantities on a BOQ Item Stage (measurement only).
Certification (`certified_qty`) is limited to Project Manager roles — the field is disabled
for everyone else, and the server enforces the same rule. Certified records are permanent:
corrections go through an adjustment stage, never by editing the certified record.

**AR:** يُدخل مهندس الموقع الكميات المنفذة في مرحلة بند جدول الكميات (قياس فقط). الاعتماد
(كمية معتمدة) مقتصر على أدوار مدير المشروع — الحقل معطَّل لغيرهم ويفرض الخادم القاعدة
نفسها. السجلات المعتمدة دائمة: التصحيحات تتم عبر مرحلة تعديل، وليس بتحرير السجل المعتمد
أبدًا.

## 3. أوامر التغيير / Variation orders

**EN:** Draft → Submitted (Project Manager) → Approved by Engineer (Site Engineer) →
Approved by Client (Construction Owner, with the signed client approval PDF attached).
Each step records who approved it. An approved order projects revised quantities; further
corrections need a new order.

**AR:** مسودة ← مُرسل (مدير المشروع) ← معتمَد من المهندس (مهندس الموقع) ← معتمَد من العميل
(مالك الإنشاء، مع إرفاق ملف موافقة العميل الموقّع). تسجَّل هوية كل معتمِد في كل خطوة. أمر
التغيير المعتمد يُسقط الكميات المعدّلة؛ أي تصحيحات لاحقة تحتاج أمرًا جديدًا.

## 4. التقارير / Reports

**EN:** Open the Construction Report Viewer, set the Company filter first — the view runs
only inside your permitted company. Cost-data reports additionally require cost-database
rights; without them you get zero rows, never someone else's rates. Exports carry at most
2,000 rows into a private file attached to the BOQ Header.

**AR:** افتح عارض تقارير الإنشاءات، وحدد مرشح الشركة أولًا — يعمل العرض فقط داخل شركتك
المصرَّح بها. تقارير بيانات التكلفة تتطلب صلاحيات قاعدة بيانات التكلفة أيضًا؛ بدونها تحصل
على صفر صفوف، وليس على أسعار غيرك أبدًا. تحمل الصادرات ٢٠٠٠ صف كحد أقصى إلى ملف خاص
مرفق برأس جدول الكميات.

## 5. استكشاف الأخطاء / Troubleshooting

| What you see / ما تراه | What it means / معناه | What to do / الإجراء |
|---|---|---|
| يرجى تعبئة الحقول الإلزامية قبل الحفظ / Please fill the mandatory fields | A required field is empty | Fill the marked field and save again / املأ الحقل المحدد واحفظ مجددًا |
| WBS code already exists / رمز WBS موجود مسبقًا | The file (or rows) were already imported | Do not re-import; check the existing items / لا تعِد الاستيراد؛ تحقق من البنود الموجودة |
| Not authorized / غير مسموح | Your role, company permission or scope does not cover this | Ask your administrator — do not share passwords / راجع المسؤول ولا تشارك كلمات المرور |
| Quantity must be non-negative / الكمية يجب ألا تكون سالبة | The entered value is invalid | Correct the value; the saved record is unchanged / صحح القيمة؛ السجل المحفوظ لم يتغير |
| Unsaved changes / تغييرات غير محفوظة (form layout panel) | Visibility edits are staged until Apply & Save | Press Apply & Save, or close and confirm discarding / اضغط تطبيق وحفظ، أو أغلق وأكِّد التجاهل |

## 6. دورة المستخلصات والفوترة والتقارير / Interim Payment Certificates (IPC), Invoicing & Register

**EN:** After Phase 1 measurements (`Progress Measurement`) are accepted by an independent QS Engineer and prerequisites (`Construction Settings`, locked BOQ Headers, Active `Contract Commercial Profile`, and policies) plus the locked `IPC-000` baseline are in place:
1. Open a saved **`IPC Calculation`** or **`IPC Contract Certificate`** to inspect the **Commercial Reconciliation Workbench** (KPI cards, item filters, `Evidence` / `Rate Bands` / `Override` dialogs, 17-row Financial Summary, and 3-party D12 stamps when `Approved Net Payable < 0`). Use **`Print Bilingual Certificate`** for the official EN/AR RTL package (append `&include_audit_appendix=1` on `/printview` for internal variance & SHA-256 audit details).
2. In Accounting, open a new **`Sales Invoice`**, check **`Is IPC Invoice`** (`Disable Rounded Total` enables automatically and BOQ detail fields stay forbidden), click **`Link Approved IPC`**, select the certificate (`Link Certificate`), add summary income & tax lines until the live banner turns **Green (`Reconciled`)**, then Submit and record **`Payment Entry`** receipts. When cancelling a submitted IPC invoice, fill **`IPC Cancellation Reason`** first so Finance can cleanly re-issue.
3. For post-approval corrections on immutable approved certificates, click **`Create IPC Adjustment`**, attach the private signed PDF, click **`Verify Finance`** (Accountant / Accounts Manager) and then **`Approve Adjustment`** (independent Contracts Manager / Construction Owner).
4. Open **`IPC Register and Contract Financial Status`** (default `Top-Level Certificates` scope avoids double-counting members) to verify zero **`Reconciliation Mismatches`**, live common-currency AR balances, and Draft-vs-Submitted invoice totals. For the full role-by-role guide, see `PHASE2_IPC_USER_GUIDE.md`.

**AR:** بعد اعتماد قياسات التقدم (`Progress Measurement`) من مهندس كميات مستقل واستيفاء المتطلبات المسبقة (`Construction Settings`، ومقايسات مقفلة، وملف تجاري `Active` وسياسات العقد) وإقفال شهادة الرصيد الافتتاحي `IPC-000`:
1. افتح أي **`شهادة المستخلص`** (`IPC Calculation`) أو **`شهادة مستخلص العقد`** (`IPC Contract Certificate`) لاستخدام **منصة المطابقة التجارية** (بطاقات المؤشرات، أزرار التصفية، نوافذ الأدلة وشرائح الأسعار والتعديل، جدول التسوية المالية المكون من 17 بندًا، وأختام المطابقة الثلاثية لصافي المستخلص السالب). اضغط **`طباعة الشهادة ثنائية اللغة`** لإصدار الشهادة الرسمية باللغتين (وأضف `&include_audit_appendix=1` لعرض ملحق التدقيق الداخلي).
2. في الحسابات، أنشئ **فاتورة مبيعات جديدة**، وفعِّل **`Is IPC Invoice`** (يُفعَّل منع التقريب تلقائيًا وتُمنع بنود المقايسة التفصيلية)، واضغط **`ربط مستخلص معتمد` (`Link Approved IPC`)** لاختيار الشهادة، ثم أضف بند الإيراد الإجمالي والضريبة حتى يظهر الشريط **الأخضر (`Reconciled`)** قبل الإرسال وتسجيل سندات القبض (`Payment Entry`). عند إلغاء فاتورة معتمدة، أدخل **`IPC Cancellation Reason`** أولًا لإعادة الإصدار بنظافة.
3. لتصحيح شهادة معتمدة دون تعديل سجلها المجمد، اضغط **`إنشاء تسوية مستخلص`** (`Create IPC Adjustment`)، وأرفق ملف PDF الموقَّع، ثم نفِّذ **`تحقق المالية`** (المحاسب/مدير الحسابات) يليه **`اعتماد التسوية`** (مدير العقود/المالك المستقل).
4. افتح تقرير **`سجل المستخلصات والحالة المالية للعقود`** (بنطاق **`الشهادات الرئيسية فقط`** الافتراضي لتفادي التكرار) لمراجعة صفوف المطابقة وأرصدة الذمم المدينة الحيّة والتأكد من عدم وجود حالات عدم تطابق (`0`). للتفاصيل الكاملة راجع دليل المستخدم `PHASE2_IPC_USER_GUIDE.md`.
