"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPORT_JS = path.resolve(__dirname, "../public/js/location_progress_report.js");
const LIST_JS = path.resolve(__dirname, "../public/js/project_location_list.js");

function makeTranslation() {
	const map = {
		"Location Progress Report": "تقرير تقدم المواقع",
		"Location Quantity Audit": "تدقيق كميات المواقع",
		"Legacy Location Cutover Dry Run": "تشغيل تجريبي لتحويل المواقع القديمة",
		"Visible subtotal": "الإجمالي الظاهر",
		"Visible subtotal only": "الإجمالي الظاهر فقط",
		"Complete view": "عرض كامل",
		"Title (English)": "العنوان (إنجليزي)",
		"Title (Arabic)": "العنوان (عربي)",
		"Accepted Qty": "الكمية المعتمدة",
		"Effective Plan Qty": "الكمية المخططة الفعلية",
		"Executed %": "نسبة التنفيذ %",
		Project: "المشروع",
		"BOQ Header": "ترويسة المقايسة",
		"BOQ Item": "بند المقايسة",
		"BOQ Item Stage": "مرحلة التنفيذ",
		"Measurement Date": "تاريخ القياس",
		Unit: "الوحدة",
		"Page Size": "حجم الصفحة",
		Search: "بحث",
		"Execution breakdown": "توزيع التنفيذ",
		"Villa / unit": "الفيلة / الوحدة",
		"As-of Date": "تاريخ الاعتبار",
		"Location Code": "رمز الموقع",
		Discrepancies: "الفروقات",
		"Precision Exceptions": "استثناءات الدقة",
		"Precision exception": "استثناء دقة",
		"No discrepancies.": "لا توجد فروقات.",
		"Read Only": "للقراءة فقط",
		"Rollback Guidance": "إرشادات التراجع",
		"Approved history lines": "أسطر التاريخ المعتمدة",
		"Legacy location_ref groups": "مجموعات مرجع الموقع القديم",
		"Human confirmation and separately signed unit splits are required.":
			"مطلوب التأكيد البشري وتقسيمات الوحدات الموقعة",
		"Read-only dry run. No cutover or data mutation was performed.":
			"تشغيل تجريبي للقراءة فقط. لم يتم إجراء تحويل أو تعديل",
		"Matrix rows cannot be summed across different UOMs.":
			"لا يمكن جمع الصفوف عبر وحدات قياس مختلفة",
		"Export refused.": "تم رفض التصدير.",
		"Export request failed.": "فشل طلب التصدير.",
		"Location progress report exported.": "تم تصدير تقرير تقدم المواقع.",
		"Select a Project first.": "اختر مشروعاً أولاً.",
		"Select a Project and BOQ Header first.": "اختر مشروعاً وترويسة مقايسة أولاً.",
		"Page {0}: {1} of {2} rows.": "الصفحة {0}: {1} من {2} صفوف.",
		"Progress Measurement": "حصر الأعمال",
		"New 2dp violations": "مخالفات المنزلتين الجديدة",
		"Legacy 3dp read-only rows": "صفوف 3 منازل القديمة للقراءة فقط",
		"Invalid JSON input.": "مدخل JSON غير صالح.",
		View: "عرض",
		Export: "تصدير",
		"Run Audit": "تشغيل التدقيق",
		"Run Dry Run": "تشغيل تجريبي",
		No: "لا",
		Yes: "نعم",
	};
	return function translate(text, args) {
		let value = map[text] || text;
		if (Array.isArray(args)) {
			value = value.replace(/\{(\d+)\}/g, (_m, idx) => String(args[Number(idx)]));
		}
		return value;
	};
}

function loadHarness(frappeStub) {
	const __ = makeTranslation();
	const windowObj = {
		frappe: frappeStub,
		__,
		console,
		open(url) {
			windowObj.opened = url;
		},
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;
	const ctx = vm.createContext(windowObj);
	vm.runInContext(fs.readFileSync(REPORT_JS, "utf8"), ctx, { filename: REPORT_JS });
	return { api: windowObj.ConstructionLocationReport, windowObj, frappeStub };
}

class FakeDialog {
	constructor(opts) {
		this.opts = opts;
		this.fields_dict = {};
		this.shown = false;
		(opts.fields || []).forEach((field) => {
			const input = { value: field.default == null ? "" : String(field.default) };
			this.fields_dict[field.fieldname] = {
				input,
				$wrapper: [{ innerHTML: "", value: input.value }],
				get_value: () => input.value,
				set_value: (value) => {
					input.value = String(value == null ? "" : value);
				},
			};
		});
		this.$wrapper = { find: () => [] };
	}
	show() {
		this.shown = true;
	}
	hide() {
		this.shown = false;
	}
	get_primary_btn() {
		return { prop: () => {} };
	}
}

function makeDialogHarness() {
	const calls = [];
	const alerts = [];
	const messages = [];
	const frappeStub = {
		ui: { Dialog: FakeDialog },
		utils: {
			escape_html(value) {
				return String(value == null ? "" : value)
					.replace(/&/g, "&amp;")
					.replace(/</g, "&lt;")
					.replace(/>/g, "&gt;")
					.replace(/"/g, "&quot;")
					.replace(/'/g, "&#39;");
			},
		},
		call(options) {
			calls.push(options);
			const handler = frappeStub.handlers[options.method];
			if (typeof handler === "function") return handler(options);
			return Promise.resolve({ message: {} });
		},
		handlers: {},
		show_alert(opts) {
			alerts.push(opts);
		},
		msgprint(message) {
			messages.push(message);
		},
	};
	return { frappeStub, calls, alerts, messages };
}

function makeReportPayload() {
	return {
		project: "PRJ-1",
		project_name: "Project One",
		measurement_date: "2026-12-14",
		uom: null,
		complete: false,
		visible_subtotal: true,
		cross_uom_sum_blocked: true,
		page: 1,
		row_count: 2,
		subtotal: {
			label: "Visible subtotal",
			complete: false,
			by_uom: {
				m2: {
					accepted_total_qty: "3.00",
					effective_plan_total_qty: "30.00",
					executed_percent: "10.00%",
				},
				m3: {
					accepted_total_qty: "15.00",
					effective_plan_total_qty: "144.00",
					executed_percent: "10.42%",
				},
			},
		},
		rows: [
			{
				name: "PLOC-SA-001",
				location_code: "SA-001",
				title_en: '=HYPERLINK("http://evil","x")',
				title_ar: "فيلا 1",
				boq_header: "SA",
				uom: "m3",
				accepted_total_qty: "5.00",
				effective_plan_total_qty: "2.00",
				executed_percent: "250.00%",
				totals_by_uom: {
					m3: { accepted_total_qty: "5.00", effective_plan_total_qty: "2.00" },
				},
				items: [
					{
						boq_item: "ITEM-SA",
						boq_item_title: "Concrete",
						stages: [
							{
								stage_name: "Stage A",
								accepted_qty: "5.00",
								effective_plan_qty: "2.00",
								audit_trail: [
									{
										progress_measurement: "PM-SA-REG",
										measurement_line: "PML-1",
										period_qty_delta: "5.00",
									},
								],
							},
						],
					},
				],
			},
			{
				name: "PLOC-TB-001",
				location_code: "TB-001",
				title_en: "Villa TB",
				title_ar: "فيلا TB",
				boq_header: "TB",
				uom: null,
				accepted_total_qty: null,
				effective_plan_total_qty: null,
				executed_percent: null,
				totals_by_uom: {
					m2: { accepted_total_qty: "3.00", effective_plan_total_qty: "30.00" },
					m3: { accepted_total_qty: "15.00", effective_plan_total_qty: "144.00" },
				},
				items: [],
			},
		],
	};
}

test("F5 report renders bilingual labels, Visible subtotal, UOM-safe totals, drilldown and escapes cells", () => {
	const { frappeStub } = makeDialogHarness();
	const { api } = loadHarness(frappeStub);
	const html = api.renderReport(makeReportPayload());
	assert.ok(html.includes("تقرير تقدم المواقع"));
	assert.ok(html.includes("الإجمالي الظاهر"));
	assert.ok(html.includes("العنوان (عربي)"));
	assert.ok(html.includes("فيلا 1"));
	assert.ok(html.includes("لا يمكن جمع الصفوف عبر وحدات قياس مختلفة"));
	assert.ok(html.includes("m2: 3.00 / 30.00"));
	assert.ok(html.includes("m3: 15.00 / 144.00"));
	assert.ok(html.includes("PM-SA-REG/PML-1 5.00"));
	assert.ok(html.includes("الصفحة 1: 2 من 2 صفوف"));
	assert.ok(!html.includes("<script>"));
	assert.ok(html.includes("=HYPERLINK"), "expected title text present escaped");
	assert.ok(html.includes("&quot;http://evil&quot;"));
});

test("F5 report and audit render empty and read-only states with safe escaping", () => {
	const { frappeStub } = makeDialogHarness();
	const { api } = loadHarness(frappeStub);
	const empty = api.renderReport(null);
	assert.ok(empty.includes("No data."));
	const auditHtml = api.renderAudit({
		as_of_date: "2026-12-14",
		summary: { discrepancy_count: 1, precision_exception_count: 1 },
		discrepancies: [
			{
				discrepancy_type: "boq_item_quantity",
				boq_item: "<img src=x onerror=alert(1)>",
				stored_qty: "70.01",
				independent_qty: "70.00",
				variance: "-0.01",
			},
		],
		precision_exceptions: [{ field: "entered_value_raw" }],
	});
	assert.ok(auditHtml.includes("تدقيق كميات المواقع"));
	assert.ok(auditHtml.includes("&lt;img src=x onerror=alert(1)&gt;"));
	assert.ok(!auditHtml.includes("<img"));
	assert.ok(auditHtml.includes("الفروقات"));
	assert.ok(auditHtml.includes("استثناءات الدقة"));
	assert.ok(auditHtml.includes("للقراءة فقط"));
	const cutoverHtml = api.renderCutoverDryRun({
		inventory: { groups: [{}, {}], approved_history_line_count: 3 },
		precision_audit: { precision_exceptions: [{}] },
		blocking_reasons: ["Human-confirmed location_ref mapping is missing."],
		rollback_guidance: {
			steps: [
				"Preserve a verified database and files backup before any cutover activation.",
				"Never delete accepted Progress Measurement rows, frozen IPC snapshots, approved certificates or posted vouchers to restore a display.",
			],
		},
	});
	assert.ok(cutoverHtml.includes("تشغيل تجريبي لتحويل المواقع القديمة"));
	assert.ok(cutoverHtml.includes("تشغيل تجريبي للقراءة فقط"));
	assert.ok(cutoverHtml.includes("Human-confirmed location_ref mapping is missing."));
	assert.ok(cutoverHtml.includes("إرشادات التراجع"));
	assert.ok(cutoverHtml.includes("Never delete accepted Progress Measurement rows"));
	const precisionHtml = api.renderLegacyPrecisionAudit({
		legacy_3dp_read_only: [{ measurement_line: "PML-1", field: "raw", raw_value: "30.000" }],
		new_precision_violations: [
			{ measurement_line: "PML-2", field: "raw", raw_value: "10.005" },
		],
	});
	assert.ok(precisionHtml.includes("صفوف 3 منازل القديمة للقراءة فقط"));
	assert.ok(precisionHtml.includes("10.005"));
});

test("F5 Desk report dialog calls the real scoped report/export APIs and handles refusal", async () => {
	const ctx = makeDialogHarness();
	const { api, windowObj } = loadHarness(ctx.frappeStub);
	const payload = makeReportPayload();
	ctx.frappeStub.handlers["construction.api.location_matrix_api.get_location_progress_report"] =
		(options) => {
			assert.equal(options.type, "GET");
			assert.equal(options.args.project, "PRJ-1");
			assert.equal(options.args.boq_header, "SA");
			assert.equal(options.args.measurement_date, "2026-12-14");
			return Promise.resolve({ message: payload });
		};
	const dialog = api.openReportDialog({ project: "PRJ-1" });
	assert.ok(dialog && dialog.dialog.shown);
	dialog.dialog.fields_dict.boq_header.set_value("SA");
	dialog.dialog.fields_dict.measurement_date.set_value("2026-12-14");
	const result = await dialog.run();
	assert.equal(result.row_count, 2);
	assert.ok(
		dialog.dialog.fields_dict.report_html.$wrapper[0].innerHTML.includes("تقرير تقدم المواقع")
	);

	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.export_location_progress_report"
	] = (options) => {
		assert.equal(options.type, "POST");
		assert.equal(
			options.method,
			"construction.api.location_matrix_api.export_location_progress_report"
		);
		assert.equal(options.args.boq_header, "SA");
		return Promise.resolve({
			message: {
				success: true,
				persistent_file: false,
				file_url:
					"/api/method/construction.api.location_matrix_api.download_location_export?kind=REPORT&project=PRJ-1&boq_header=SA",
			},
		});
	};
	const exported = await dialog.exportReport();
	assert.ok(exported.success);
	assert.equal(exported.persistent_file, false);
	assert.equal(
		windowObj.opened,
		"/api/method/construction.api.location_matrix_api.download_location_export?kind=REPORT&project=PRJ-1&boq_header=SA"
	);
	assert.ok(!windowObj.opened.includes("/private/files/"));
	assert.ok(ctx.alerts.some((a) => a.message === "تم تصدير تقرير تقدم المواقع."));

	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.export_location_progress_report"
	] = () => Promise.resolve({ message: { success: false } });
	await dialog.exportReport();
	assert.ok(ctx.messages.includes("تم رفض التصدير."));

	// Missing project is refused client-side without calling the API.
	const emptyDialog = api.openReportDialog({});
	const callsBefore = ctx.calls.length;
	await emptyDialog.run();
	assert.equal(ctx.calls.length, callsBefore);
	assert.ok(
		emptyDialog.dialog.fields_dict.report_html.$wrapper[0].innerHTML.includes(
			"اختر مشروعاً أولاً."
		)
	);
});

test("F5 Desk audit and cutover dialogs call scoped APIs and render read-only guidance", async () => {
	const ctx = makeDialogHarness();
	const { api } = loadHarness(ctx.frappeStub);
	let calledAudit = null;
	ctx.frappeStub.handlers["construction.api.location_matrix_api.get_location_quantity_audit"] = (
		options
	) => {
		assert.equal(options.type, "GET");
		calledAudit = options.args;
		return Promise.resolve({
			message: {
				as_of_date: "2026-12-14",
				summary: { clean: true, discrepancy_count: 0, precision_exception_count: 0 },
				discrepancies: [],
				precision_exceptions: [],
			},
		});
	};
	const audit = api.openAuditDialog({ project: "PRJ-1", boq_header: "SA" });
	const auditPayload = await audit.run();
	assert.equal(calledAudit.boq_header, "SA");
	assert.equal(auditPayload.summary.clean, true);
	assert.ok(
		audit.dialog.fields_dict.audit_html.$wrapper[0].innerHTML.includes("لا توجد فروقات.")
	);

	let calledCutover = null;
	ctx.frappeStub.handlers["construction.api.location_matrix_api.run_location_cutover_dry_run"] =
		(options) => {
			assert.equal(options.type, "POST");
			calledCutover = options.args;
			return Promise.resolve({
				message: {
					dry_run: true,
					read_only: true,
					blocking_reasons: [],
					inventory: { groups: [], approved_history_line_count: 0 },
					precision_audit: { precision_exceptions: [] },
					rollback_guidance: {
						steps: [
							"Preserve a verified database and files backup before any cutover activation.",
						],
					},
				},
			});
		};
	const cutover = api.openCutoverDialog({ project: "PRJ-1", boq_header: "SA" });
	cutover.dialog.fields_dict.mapping_confirmation.set_value('{"confirmed":true}');
	const cutoverPayload = await cutover.run();
	assert.equal(cutoverPayload.read_only, true);
	assert.equal(
		JSON.stringify(calledCutover.mapping_confirmation),
		JSON.stringify({ confirmed: true })
	);
	assert.ok(
		cutover.dialog.fields_dict.cutover_html.$wrapper[0].innerHTML.includes(
			"تشغيل تجريبي للقراءة فقط"
		)
	);

	// Exported validation entry points call the expected endpoints.
	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.validate_location_cutover_confirmation"
	] = (options) => Promise.resolve({ message: { validated: true, args: options.args } });
	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.validate_location_cutover_split"
	] = (options) => Promise.resolve({ message: { validated: true, args: options.args } });
	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.validate_location_cutover_precision_exceptions"
	] = (options) => Promise.resolve({ message: { validated: true, args: options.args } });
	ctx.frappeStub.handlers[
		"construction.api.location_matrix_api.compare_location_cutover_periods"
	] = (options) => {
		assert.equal(options.type, "POST");
		return Promise.resolve({ message: { passed: true, args: options.args } });
	};
	assert.equal(
		(await api.validateConfirmation("PRJ-1", "SA", { confirmed: true })).validated,
		true
	);
	assert.equal((await api.validateSplit("PRJ-1", "SA", { splits: [] })).validated, true);
	assert.equal((await api.validatePrecisionExceptions("PRJ-1", "SA", [])).validated, true);
	assert.equal(
		(await api.comparePeriods("PRJ-1", "SA", { periods: [] }, "2026-12-15")).passed,
		true
	);
});

test("F5 Project Location list exposes the Desk report, audit and cutover entry points", () => {
	const buttons = [];
	const frappeStub = {
		listview_settings: {},
		ui: { form: { on: () => {} } },
		utils: { escape_html: (value) => String(value) },
	};
	const windowObj = {
		frappe: frappeStub,
		__: (text) => text,
		ConstructionLocationReport: {
			openReportDialog: () => buttons.push("report"),
			openAuditDialog: () => buttons.push("audit"),
			openCutoverDialog: () => buttons.push("cutover"),
		},
		open_generate_dialog: null,
		open_import_dialog: null,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;
	const ctx = vm.createContext(windowObj);
	vm.runInContext(fs.readFileSync(LIST_JS, "utf8"), ctx, { filename: LIST_JS });
	const settings = frappeStub.listview_settings["Project Location"];
	const handlers = {};
	settings.onload({
		page: {
			add_inner_button(label, handler) {
				buttons.push(label);
				handlers[label] = handler;
			},
		},
	});
	assert.ok(buttons.includes("Location Progress Report"));
	assert.ok(buttons.includes("Location Quantity Audit"));
	assert.ok(buttons.includes("Legacy Location Cutover Dry Run"));
	handlers["Location Progress Report"]();
	handlers["Location Quantity Audit"]();
	handlers["Legacy Location Cutover Dry Run"]();
	assert.ok(
		buttons.includes("report") && buttons.includes("audit") && buttons.includes("cutover")
	);
});
