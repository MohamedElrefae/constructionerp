"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const MATRIX_JS = path.resolve(__dirname, "../public/js/location_progress_matrix.js");
const PM_JS = path.resolve(
	__dirname,
	"../construction/doctype/progress_measurement/progress_measurement.js"
);
const POLICY_JS = path.resolve(__dirname, "../public/js/location_measurement_policy.js");

function makeTranslation() {
	const map = {
		"Visible subtotal": "الإجمالي الظاهر",
		"Visible subtotal only": "الإجمالي الظاهر فقط",
		"Villa / unit": "الفيلا / الوحدة",
		"Execution breakdown": "توزيع التنفيذ",
		"BOQ Header": "ترويسة المقايسة",
		"BOQ Item": "بند المقايسة",
		"BOQ Item Stage": "مرحلة التنفيذ",
		"Blank = unchanged": "فارغ = بدون تغيير",
		"Blank — unchanged": "فارغ — بدون تغيير",
		"Explicit 0.00": "صفر صريح 0.00",
		"Evidence Only — reference only": "دليل فقط — مرجعي فقط",
		"Evidence Only": "دليل فقط",
		"Location Based": "قائم على الموقع",
		Aggregate: "إجمالي",
		"Aggregate — not unit entry": "إجمالي — ليس إدخال وحدة",
		"No effective policy": "لا توجد سياسة سارية",
		"No effective policy — villa claims are not editable":
			"لا توجد سياسة سارية — لا يمكن تعديل مطالبات الفيلا",
		"Site Progress Matrix": "مصفوفة تقدم الموقع",
		"Save Matrix Draft": "حفظ مسودة المصفوفة",
		"At least one non-blank matrix entry is required.": "مطلوب إدخال غير فارغ",
		"Matrix rows cannot be summed across different UOMs.":
			"لا يمكن جمع الصفوف عبر وحدات قياس مختلفة",
		"Matrix UOM is required before summing quantities.": "وحدة القياس مطلوبة",
		"Frappe is unavailable.": "Frappe غير متاح",
		Exception: "استثناء",
		"Plan exception": "استثناء الخطة",
		"Latest Prior": "أحدث سابق",
		"Actual New Delta": "الفرق الجديد الفعلي",
		"Plan / Source": "الخطة / المصدر",
		"Exception Status": "حالة الاستثناء",
		"Explicit Zero": "صفر صريح",
		Yes: "نعم",
		No: "لا",
		"Entry Mode": "وضع الإدخال",
		Incremental: "تراكمي جزئي",
		Cumulative: "تراكمي",
		"Percent of Unit Stage Plan": "نسبة من خطة مرحلة الوحدة",
		"Percent of Stage Planned": "نسبة من المرحلة المخططة",
		"Discard unsaved matrix edits?": "تجاهل تعديلات المصفوفة غير المحفوظة؟",
		"Matrix filters changed; refreshed the matrix for the selected filters.":
			"تغيرت عوامل تصفية المصفوفة؛ تم تحديثها",
		"Matrix refreshed for the selected filters. Review entries before saving.":
			"تم تحديث المصفوفة لعوامل التصفية المحددة",
		"Select a BOQ Item to load the matrix.": "اختر بند مقايسة لتحميل المصفوفة",
		"Select a Project, BOQ Header and BOQ Item first.":
			"اختر مشروعاً وترويسة مقايسة وبند مقايسة أولاً",
		"Add Raw Measurement Entry": "إضافة إدخال قياس خام",
		"Add Entry": "إضافة إدخال",
		"Entered Value Raw": "القيمة المدخلة الخام",
		"Exact decimal text (maximum 2 decimal places)": "نص عشري دقيق بحد أقصى منزلتين",
		"Please enter a BOQ Item and a raw entered value.": "أدخل بند المقايسة والقيمة الخام",
		"Select a valid Entry Mode.": "اختر وضع إدخال صالحاً",
		"Added raw measurement entry.": "تمت إضافة إدخال القياس الخام",
		"Progress Deduction % (تعلية)": "نسبة الخصم (تعلية) %",
		"QS Note Ref": "مرجع ملاحظة حصر الكميات",
		Remarks: "ملاحظات",
		Project: "المشروع",
		"Progress Measurement Line": "سطر حصر الأعمال",
	};
	return function __(text, args) {
		let value = map[text] || text;
		if (Array.isArray(args)) {
			value = value.replace(/\{(\d+)\}/g, (_m, idx) => String(args[Number(idx)]));
		}
		return value;
	};
}

function matchesClass(el, selector) {
	if (!el) return false;
	const cls = selector.startsWith(".") ? selector.slice(1) : selector;
	const className = String(el.className || "").split(/\s+/);
	return className.indexOf(cls) !== -1;
}

class FakeNode {
	constructor(tag = "div", attrs = {}, classes = [], value = "") {
		this.nodeType = 1;
		this.tagName = String(tag).toUpperCase();
		this.attrs = {};
		this.children = [];
		this.parentNode = null;
		this.listeners = {};
		this._innerHTML = "";
		this.value = value == null ? "" : String(value);
		this.className = classes.join(" ");
		Object.entries(attrs || {}).forEach(([key, val]) => {
			this.setAttribute(key, val);
		});
	}
	getAttribute(name) {
		return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
	}
	setAttribute(name, val) {
		this.attrs[name] = String(val);
		if (name === "value") this.value = String(val);
	}
	appendChild(child) {
		child.parentNode = this;
		this.children.push(child);
		return child;
	}
	addEventListener(type, fn) {
		if (!this.listeners[type]) this.listeners[type] = [];
		this.listeners[type].push(fn);
	}
	dispatchEvent(event) {
		const ev = event || {};
		ev.target = ev.target || this;
		let node = this;
		while (node) {
			ev.currentTarget = node;
			for (const fn of node.listeners[ev.type] || []) {
				fn.call(node, ev);
			}
			node = node.parentNode;
		}
		return true;
	}
	matches(selector) {
		if (selector.startsWith(".")) return matchesClass(this, selector);
		return this.tagName === selector.toUpperCase();
	}
	closest(selector) {
		let current = this;
		while (current) {
			if (typeof current.matches === "function" && current.matches(selector)) {
				return current;
			}
			current = current.parentNode;
		}
		return null;
	}
	querySelector(selector) {
		if (selector === ".ct-lm-inspector") return this.inspector || null;
		if (selector === ".ct-lm-mode") return this.modeNode || null;
		if (selector === ".ct-lm-input") return this.inputNode || null;
		const match = (node) => {
			if (selector.startsWith(".")) return matchesClass(node, selector);
			return node.tagName === selector.toUpperCase();
		};
		const visit = (node) => {
			for (const child of node.children || []) {
				if (match(child)) return child;
				const found = visit(child);
				if (found) return found;
			}
			return null;
		};
		return visit(this);
	}
	get innerHTML() {
		return this._innerHTML;
	}
	set innerHTML(value) {
		this._innerHTML = String(value);
		if (typeof this.onHtml === "function") this.onHtml(this._innerHTML);
	}
	html(value) {
		this.innerHTML = value;
		return this;
	}
}

function makePayload(overrides = {}) {
	const payload = {
		project: "PRJ-1",
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		boq_item_title: "Linear Item",
		uom: "m",
		measurement_date: "2026-12-14",
		complete: false,
		visible_subtotal: true,
		boq_item_stage: "",
		execution_breakdown: "EBS-1",
		project_location_filter: "",
		headers: [{ name: "SA", label: "SA" }],
		items: [{ name: "ITEM-LINE", title: "Linear Item", uom: "m" }],
		execution_breakdowns: [
			{ name: "EBS-1", title: "Linear Works", ebs_code: "EB-01" },
			{ name: "EBS-2", title: "Finishes", ebs_code: "EB-02" },
		],
		units: [
			{
				name: "PLOC-001",
				location_code: "SA-001",
				title_en: "Villa 1",
				title_ar: "فيلا 1",
				actual_villa_no: "1",
			},
			{
				name: "PLOC-002",
				location_code: "SA-002",
				title_en: "Villa 2",
				title_ar: "فيلا 2",
				actual_villa_no: "2",
			},
		],
		stages: [
			{
				name: "STG-1",
				stage_code: "S1",
				stage_name: "Linear Stage",
				execution_node: "EBS-1",
				policy_mode: "Location Based",
				policy_version: 1,
				policy_state: "active",
				policy_effective_date: "2026-12-01",
				entry_modes: ["Cumulative", "Incremental", "Percent of Unit Stage Plan"],
				financial_contribution: 1,
			},
			{
				name: "STG-2",
				stage_code: "S2",
				stage_name: "Evidence Stage",
				policy_mode: "Evidence Only",
				policy_version: 2,
				policy_state: "active",
				entry_modes: ["Cumulative", "Incremental"],
				financial_contribution: 0,
			},
		],
		rows: [
			{
				name: "PLOC-001",
				location_code: "SA-001",
				title_en: "Villa 1",
				title_ar: "فيلا 1",
				accepted_total_qty: "40.00",
				effective_plan_total_qty: "200.00",
				executed_percent: "20.00%",
				cells: {
					"STG-1": {
						boq_item_stage: "STG-1",
						project_location: "PLOC-001",
						policy_mode: "Location Based",
						policy_version: 1,
						editable: true,
						entry_modes: ["Cumulative", "Incremental", "Percent of Unit Stage Plan"],
						expected_prior_accepted_qty: "40.00",
						expected_policy_version: 1,
						expected_basis_qty: "215.00",
						prior_accepted_qty: "40.00",
						latest_prior_accepted_qty: "40.00",
						entered_value_raw: "0.00",
						entered_value: "0.00",
						latest_delta_qty: "-2.00",
						actual_new_delta: "-2.00",
						resulting_cumulative_qty: "0.00",
						effective_plan_qty: "215.00",
						standard_qty: "200.00",
						exception_qty: "15.00",
						exception_badge: true,
						plan_source: {
							standard_name: "LPS-001",
							standard_qty: "200.00",
							exception_qty: "15.00",
							applicable: true,
							reason: "applicable",
						},
						qs_note: { percent_retention: "10.00", retention_note_ref: "QS-1" },
						has_entry: true,
						blank: false,
						is_explicit_zero: true,
						financial_contribution_qty: "40.00",
						uom: "m",
					},
					"STG-2": {
						boq_item_stage: "STG-2",
						project_location: "PLOC-001",
						policy_mode: "Evidence Only",
						policy_version: 2,
						editable: false,
						entry_modes: ["Cumulative", "Incremental"],
						expected_prior_accepted_qty: "0.00",
						expected_policy_version: 2,
						expected_basis_qty: "20.00",
						prior_accepted_qty: "0.00",
						entered_value_raw: "",
						effective_plan_qty: "20.00",
						exception_qty: "0.00",
						exception_badge: false,
						qs_note: {},
						has_entry: false,
						blank: true,
						is_explicit_zero: false,
						financial_contribution_qty: "0.00",
						uom: "m",
					},
				},
			},
			{
				name: "PLOC-002",
				location_code: "SA-002",
				title_en: "Villa 2",
				title_ar: "فيلا 2",
				accepted_total_qty: "0.00",
				effective_plan_total_qty: "200.00",
				executed_percent: "0.00%",
				cells: {
					"STG-1": {
						boq_item_stage: "STG-1",
						project_location: "PLOC-002",
						policy_mode: "Location Based",
						policy_version: 1,
						editable: true,
						entry_modes: ["Cumulative", "Incremental", "Percent of Unit Stage Plan"],
						expected_prior_accepted_qty: "0.00",
						expected_policy_version: 1,
						expected_basis_qty: "200.00",
						prior_accepted_qty: "0.00",
						entered_value_raw: "",
						effective_plan_qty: "200.00",
						standard_qty: "200.00",
						exception_qty: "0.00",
						exception_badge: false,
						plan_source: {
							standard_name: "LPS-001",
							standard_qty: "200.00",
							exception_qty: "0.00",
							applicable: true,
							reason: "applicable",
						},
						qs_note: {},
						has_entry: false,
						blank: true,
						is_explicit_zero: false,
						financial_contribution_qty: "0.00",
						uom: "m",
					},
					"STG-2": {
						boq_item_stage: "STG-2",
						project_location: "PLOC-002",
						policy_mode: "Evidence Only",
						policy_version: 2,
						editable: false,
						entry_modes: ["Cumulative", "Incremental"],
						expected_prior_accepted_qty: "0.00",
						expected_policy_version: 2,
						expected_basis_qty: "20.00",
						prior_accepted_qty: "0.00",
						entered_value_raw: "",
						effective_plan_qty: "20.00",
						exception_qty: "0.00",
						exception_badge: false,
						qs_note: {},
						has_entry: false,
						blank: true,
						is_explicit_zero: false,
						financial_contribution_qty: "0.00",
						uom: "m",
					},
				},
			},
		],
		subtotal: {
			label: "Visible subtotal",
			visible_subtotal: true,
			complete: false,
			reason: "visible_subtotal",
			accepted_total_qty: "40.00",
			effective_plan_total_qty: "400.00",
			executed_percent: "10.00%",
			by_stage: {
				"STG-1": {
					accepted_qty: "40.00",
					effective_plan_qty: "415.00",
					executed_percent: "9.64%",
				},
				"STG-2": {
					accepted_qty: "0.00",
					effective_plan_qty: "40.00",
					executed_percent: "0.00%",
				},
			},
		},
	};
	return Object.assign(payload, overrides);
}

function loadMatrixModule({ frappeStub = null } = {}) {
	const sandbox = {
		console,
		__: makeTranslation(),
		frappe: frappeStub || {
			utils: {
				escape_html(value) {
					return String(value)
						.replace(/&/g, "&amp;")
						.replace(/</g, "&lt;")
						.replace(/>/g, "&gt;")
						.replace(/"/g, "&quot;");
				},
			},
		},
	};
	sandbox.window = sandbox;
	sandbox.globalThis = sandbox;
	vm.runInNewContext(fs.readFileSync(MATRIX_JS, "utf8"), sandbox, { filename: MATRIX_JS });
	return { api: sandbox.ConstructionLocationMatrix, sandbox };
}

function makeFakeFrappe({ matrixResponses = [], filtersResponse = null } = {}) {
	const calls = [];
	const dialogs = [];
	const msgprints = [];
	const confirms = [];
	let filterImpl = filtersResponse;
	let matrixIndex = 0;
	const saveResponse = { progress_measurement: "PM-SA-00042", status: "Draft", line_count: 1 };
	let deferMatrix = false;
	let saveError = null;
	const pendingMatrix = [];

	class FakeDialog {
		constructor(cfg) {
			this.cfg = cfg;
			this.shown = false;
			this.hidden = false;
			this.dfpOptions = {};
			this.fieldNodes = {};
			this.fields_dict = {};
			this.$wrapper = new FakeNode("div");
			(cfg.fields || []).forEach((fieldDef) => {
				const field = {
					df: { ...fieldDef },
					get_value: () =>
						this.fieldNodes[fieldDef.fieldname]
							? this.fieldNodes[fieldDef.fieldname].value
							: fieldDef.default || "",
				};
				if (fieldDef.fieldname === "matrix_html") {
					const wrapper = new FakeNode("div");
					wrapper.addEventListener = FakeNode.prototype.addEventListener;
					field.$wrapper = wrapper;
					field.wrapper = wrapper;
				} else if (fieldDef.fieldname !== "matrix_html") {
					const node = new FakeNode(
						fieldDef.fieldtype === "Date" ? "input" : "select",
						{ "data-fieldname": fieldDef.fieldname },
						["form-control"],
						fieldDef.default || ""
					);
					field.$input = node;
					this.fieldNodes[fieldDef.fieldname] = node;
				}
				this.fields_dict[fieldDef.fieldname] = field;
			});
			dialogs.push(this);
		}
		show() {
			this.shown = true;
		}
		hide() {
			this.hidden = true;
		}
		get_value(fieldname) {
			const node = this.fieldNodes[fieldname];
			return node ? node.value : "";
		}
		set_value(fieldname, value) {
			const node = this.fieldNodes[fieldname];
			if (node) node.value = value == null ? "" : String(value);
		}
		set_df_property(fieldname, prop, value) {
			this.dfpOptions[fieldname + "." + prop] = value;
			const field = this.fields_dict[fieldname];
			if (field && field.df) field.df[prop] = value;
		}
		set_query() {}
	}

	const frappeStub = {
		utils: {
			escape_html(value) {
				return String(value);
			},
		},
		ui: { Dialog: FakeDialog },
		msgprint(msg) {
			msgprints.push(msg);
		},
		show_alert() {},
		confirm(message, callback) {
			confirms.push(message);
			callback(true);
		},
		call(opts) {
			calls.push(opts);
			if (
				opts.method === "construction.api.location_matrix_api.get_location_matrix_filters"
			) {
				const response =
					typeof filterImpl === "function"
						? filterImpl(opts.args)
						: filterImpl ||
						  makePayload({ boq_item_stage: opts.args.boq_item_stage || "" });
				if (response) opts.callback({ message: response });
				return Promise.resolve();
			}
			if (opts.method === "construction.api.location_matrix_api.get_location_matrix") {
				const respond = () => {
					let response;
					if (matrixResponses.length) {
						response =
							matrixResponses[Math.min(matrixIndex, matrixResponses.length - 1)];
						matrixIndex += 1;
					} else if (typeof filterImpl === "function" && opts._response) {
						response = opts._response;
					} else {
						response = makePayload({
							boq_item: opts.args.boq_item,
							boq_header: opts.args.boq_header,
							boq_item_stage: opts.args.boq_item_stage || "",
							measurement_date: opts.args.measurement_date || "2026-12-14",
							execution_breakdown: opts.args.execution_breakdown || "",
							project_location_filter: opts.args.project_location || "",
						});
					}
					if (Array.isArray(response)) {
						response = response[0];
					}
					if (typeof response === "function") response = response(opts.args);
					opts.callback({ message: response });
				};
				if (deferMatrix) {
					pendingMatrix.push(respond);
				} else {
					respond();
				}
				return Promise.resolve();
			}
			if (
				opts.method === "construction.api.location_matrix_api.save_location_matrix_draft"
			) {
				if (saveError) {
					if (typeof opts.error === "function") opts.error(saveError);
					return Promise.resolve();
				}
				opts.callback({ message: saveResponse });
				return Promise.resolve();
			}
			return Promise.resolve();
		},
	};
	return {
		frappeStub,
		calls,
		dialogs,
		msgprints,
		confirms,
		pendingMatrix,
		setFilterImpl(fn) {
			filterImpl = fn;
		},
		setDeferMatrix(value) {
			deferMatrix = value;
		},
		setSaveError(value) {
			saveError = value;
		},
		saveResponse,
		FakeDialog,
		FakeNode,
	};
}

test("matrix renders data attributes, selectors, bilingual labels and non-editable aggregate/no-policy stages", () => {
	const { api } = loadMatrixModule();
	const payload = makePayload();
	payload.stages.push({
		name: "STG-AGG",
		stage_code: "S3",
		stage_name: "Aggregate Stage",
		policy_mode: "Aggregate",
		policy_version: 3,
		entry_modes: ["Cumulative", "Incremental", "Percent of Stage Planned"],
	});
	payload.stages.push({
		name: "STG-NONE",
		stage_code: "S4",
		stage_name: "No Policy Stage",
		policy_mode: null,
		policy_version: 0,
		entry_modes: [],
	});
	payload.rows.forEach((row) => {
		row.cells["STG-AGG"] = {
			boq_item_stage: "STG-AGG",
			project_location: row.name,
			policy_mode: "Aggregate",
			policy_version: 3,
			editable: false,
			entry_modes: ["Cumulative", "Incremental", "Percent of Stage Planned"],
			prior_accepted_qty: "0.00",
			entered_value_raw: "",
			effective_plan_qty: "50.00",
			exception_qty: "0.00",
			exception_badge: false,
			qs_note: {},
			blank: true,
			financial_contribution_qty: "0.00",
			uom: "m",
		};
		row.cells["STG-NONE"] = {
			boq_item_stage: "STG-NONE",
			project_location: row.name,
			policy_mode: null,
			policy_version: 0,
			editable: false,
			entry_modes: [],
			prior_accepted_qty: "0.00",
			entered_value_raw: "",
			effective_plan_qty: "0.00",
			exception_qty: "0.00",
			exception_badge: false,
			qs_note: {},
			blank: true,
			financial_contribution_qty: "0.00",
			uom: "m",
		};
	});
	const html = api.renderMatrix(payload);
	assert.match(html, /data-visible-subtotal="true"/);
	assert.match(html, /data-uom="m"/);
	assert.match(html, /data-boq-header="SA"/);
	assert.match(html, /data-boq-item="ITEM-LINE"/);
	assert.match(html, /data-measurement-date="2026-12-14"/);
	assert.match(html, /الإجمالي الظاهر/);
	assert.match(
		html,
		/data-stage="STG-1" data-project-location="PLOC-001" data-policy-mode="Location Based"/
	);
	assert.match(html, /data-editable="true"/);
	assert.match(html, /data-prior-accepted="40.00"/);
	assert.match(html, /data-effective-plan="215.00"/);
	assert.match(html, /data-basis-qty="215.00"/);
	assert.match(html, /data-entered-value-raw="0.00"/);
	assert.match(html, /data-explicit-zero="true"/);
	assert.match(html, /data-blank="true"/);
	assert.match(html, /data-financial-contribution="0.00"/);
	assert.match(html, /data-policy-mode="Evidence Only"/);
	assert.match(html, /Evidence Only — reference only|دليل فقط — مرجعي فقط/);
	assert.match(html, /Aggregate — not unit entry|إجمالي — ليس إدخال وحدة/);
	assert.match(
		html,
		/No effective policy — villa claims are not editable|لا توجد سياسة سارية — لا يمكن تعديل مطالبات الفيلا/
	);
	// No editable input/select inside aggregate or no-policy cells.
	const aggregateCell = html.slice(
		html.indexOf('data-stage="STG-AGG" data-project-location="PLOC-001"'),
		html.indexOf('data-stage="STG-NONE" data-project-location="PLOC-001"')
	);
	assert.doesNotMatch(aggregateCell, /<input|<select/);
	const noPolicyCell = html.slice(
		html.indexOf('data-stage="STG-NONE" data-project-location="PLOC-001"'),
		html.indexOf('data-stage="STG-1" data-project-location="PLOC-002"')
	);
	assert.doesNotMatch(noPolicyCell, /<input|<select/);
	assert.match(html, /<select class="ct-lm-mode"/);
	assert.match(html, /تراكمي جزئي|Incremental/);
	const fields = api.buildSelectorFields(payload);
	const byName = Object.fromEntries(fields.map((f) => [f.fieldname, f]));
	assert.equal(byName.boq_header.label, "ترويسة المقايسة");
	assert.equal(byName.boq_item.label, "بند المقايسة");
	assert.equal(byName.boq_item_stage.label, "مرحلة التنفيذ");
	assert.equal(byName.execution_breakdown.label, "توزيع التنفيذ");
	assert.equal(byName.project_location.label, "الفيلا / الوحدة");
	assert.notEqual(byName.execution_breakdown.fieldname, byName.project_location.fieldname);
	assert.equal(byName.boq_header.options[0].value, "SA");
	assert.equal(byName.execution_breakdown.options[1].value, "EBS-1");
	assert.equal(byName.project_location.options[1].value, "PLOC-001");
	assert.equal(byName.boq_item_stage.options[1].value, "STG-1");
});

test("cell inspector shows entered value, actual new delta, latest prior, plan/source, note, exception, explicit zero and subtotal", () => {
	const { api } = loadMatrixModule();
	const payload = makePayload();
	const explicit = api.getCellInspector(payload, "STG-1", "PLOC-001");
	assert.equal(explicit.prior_accepted_qty, "40.00");
	assert.equal(explicit.latest_prior_accepted_qty, "40.00");
	assert.equal(explicit.entered_value_raw, "0.00");
	assert.equal(explicit.latest_delta_qty, "-2.00");
	assert.equal(explicit.actual_new_delta, "-2.00");
	assert.equal(explicit.effective_plan_qty, "215.00");
	assert.equal(explicit.exception_badge, true);
	assert.equal(explicit.exception_status.includes("15.00"), true);
	assert.equal(explicit.explicit_zero, true);
	assert.equal(explicit.plan_source.includes("LPS-001"), true);
	assert.equal(explicit.qs_note.percent_retention, "10.00");
	const explicitHtml = api.renderCellInspector(payload, "STG-1", "PLOC-001");
	assert.match(explicitHtml, /صفر صريح 0\.00|Explicit 0\.00/);
	assert.match(explicitHtml, /215\.00/);
	assert.match(explicitHtml, /10\.00/);
	assert.match(explicitHtml, /QS-1/);
	assert.match(explicitHtml, /Latest Prior|أحدث سابق/);
	assert.match(explicitHtml, /Actual New Delta|الفرق الجديد الفعلي/);
	assert.match(explicitHtml, /Plan \/ Source|الخطة \/ المصدر/);
	assert.match(explicitHtml, /Exception Status|حالة الاستثناء/);
	assert.match(explicitHtml, /LPS-001/);
	const blank = api.getCellInspector(payload, "STG-1", "PLOC-002");
	assert.equal(blank.blank, true);
	assert.equal(blank.explicit_zero, false);
	const blankHtml = api.renderCellInspector(payload, "STG-1", "PLOC-002");
	assert.match(blankHtml, /فارغ — بدون تغيير|Blank — unchanged/);
	const evidence = api.getCellInspector(payload, "STG-2", "PLOC-001");
	assert.equal(evidence.blank, true);
	assert.equal(evidence.financial_contribution_qty, "0.00");
	const pending = api.getCellInspector(payload, "STG-1", "PLOC-002", {
		entry_mode: "Cumulative",
		entered_value_raw: "25.00",
	});
	assert.equal(pending.actual_new_delta, "25.00");
	assert.equal(pending.entered_value_raw, "25.00");
	const e03 = makePayload({
		subtotal: {
			label: "Visible subtotal",
			complete: false,
			accepted_total_qty: "430.00",
			effective_plan_total_qty: "700.00",
			executed_percent: "61.43%",
			by_stage: {
				"STG-1": {
					accepted_qty: "200.00",
					effective_plan_qty: "400.00",
					executed_percent: "50.00%",
				},
				"STG-2": {
					accepted_qty: "230.00",
					effective_plan_qty: "300.00",
					executed_percent: "76.67%",
				},
			},
		},
	});
	const e03Html = api.renderMatrix(e03);
	assert.match(e03Html, /430\.00/);
	assert.match(e03Html, /700\.00/);
	assert.match(e03Html, /61\.43%/);
	assert.match(e03Html, /data-accepted-total="430.00"/);
	assert.match(e03Html, /data-plan-total="700.00"/);
	assert.match(e03Html, /data-executed-percent="61.43%"/);
});

test("UOM guard blocks cross-UOM summation and collect serializes explicit entry modes, raw strings and expected baselines", () => {
	const { api } = loadMatrixModule();
	const payload = makePayload();
	assert.equal(api.assertUomGuard(payload), "m");
	assert.throws(
		() => api.assertUomGuard(makePayload({ uom: "m", stages: [{ name: "S", uom: "m3" }] })),
		/different UOMs|وحدات قياس/
	);
	const mixedCell = makePayload();
	mixedCell.rows[0].cells["STG-1"].uom = "m3";
	assert.throws(() => api.renderMatrix(mixedCell), /different UOMs|وحدات قياس/);
	assert.throws(
		() => api.assertUomGuard(makePayload({ uom: "" })),
		/UOM is required|وحدة القياس مطلوبة/
	);
	const rows = api.collectMatrixRows(
		{
			"PLOC-001::STG-1": {
				boq_item_stage: "STG-1",
				project_location: "PLOC-001",
				entry_mode: "Percent of Unit Stage Plan",
				entered_value_raw: "40.005",
				percent_retention: "5.00",
				expected_prior_accepted_qty: "40.00",
				expected_policy_version: 1,
				expected_basis_qty: "215.00",
				contextKey: "ctx-a",
			},
			"PLOC-002::STG-1": {
				boq_item_stage: "STG-1",
				project_location: "PLOC-002",
				entered_value_raw: "   ",
				contextKey: "ctx-a",
			},
			"PLOC-001::STG-2": {
				boq_item_stage: "STG-2",
				project_location: "PLOC-001",
				entered_value_raw: "0.00",
				entry_mode: "Cumulative",
				expected_prior_accepted_qty: "0.00",
				expected_policy_version: 2,
				contextKey: "ctx-a",
			},
			"PLOC-001::STG-1-old": {
				boq_item_stage: "STG-1",
				project_location: "PLOC-001",
				entered_value_raw: "99.00",
				contextKey: "ctx-old",
			},
		},
		{ "STG-1": "Cumulative" },
		"ctx-a"
	);
	assert.equal(rows.length, 2);
	assert.equal(rows[0].entered_value_raw, "40.005");
	assert.equal(typeof rows[0].entered_value_raw, "string");
	assert.equal(rows[0].entry_mode, "Percent of Unit Stage Plan");
	assert.equal(rows[0].percent_retention, "5.00");
	assert.equal(rows[0].expected_prior_accepted_qty, "40.00");
	assert.equal(rows[0].expected_policy_version, 1);
	assert.equal(rows[0].expected_basis_qty, "215.00");
	assert.equal(rows[1].entered_value_raw, "0.00");
	assert.equal(rows[1].entry_mode, "Cumulative");
	assert.equal(rows[1].expected_policy_version, 2);
	const serialized = JSON.parse(JSON.stringify(rows));
	assert.equal(serialized[0].entered_value_raw, "40.005");
	assert.equal(api.isExplicitZeroCell(payload.rows[0].cells["STG-1"]), true);
	assert.equal(api.isBlankCell(payload.rows[1].cells["STG-1"]), true);
});

function findCellNode(wrapper, stageId, locationName) {
	const cell = new FakeNode(
		"td",
		{ "data-stage": stageId, "data-project-location": locationName },
		["ct-lm-cell"]
	);
	const input = new FakeNode(
		"input",
		{ "data-stage": stageId, "data-project-location": locationName },
		["ct-lm-input"]
	);
	const mode = new FakeNode(
		"select",
		{ "data-stage": stageId, "data-project-location": locationName },
		["ct-lm-mode"]
	);
	mode.value = "Cumulative";
	cell.appendChild(input);
	cell.appendChild(mode);
	cell.inputNode = input;
	cell.modeNode = mode;
	wrapper.appendChild(cell);
	return { cell, input, mode };
}

test("Desk matrix dialog binds DOM input/click events, real filters reloads, invalidates stale loads and saves current filters without frappe.$", () => {
	const harness = makeFakeFrappe();
	assert.equal(harness.frappeStub.$, undefined, "frappe.$ must not be required");
	const { api } = loadMatrixModule({ frappeStub: harness.frappeStub });
	const handle = api.open({
		project: "PRJ-1",
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		measurement_date: "2026-12-14",
		on_saved(saved) {
			handle.saved = saved;
		},
	});
	assert.equal(harness.dialogs.length, 1);
	const dialog = harness.dialogs[0];
	const fieldNames = dialog.cfg.fields.map((f) => f.fieldname);
	for (const required of [
		"boq_header",
		"boq_item",
		"boq_item_stage",
		"execution_breakdown",
		"project_location",
		"measurement_date",
		"matrix_html",
	]) {
		assert.ok(fieldNames.includes(required), "missing selector " + required);
	}
	const wrapper = dialog.fields_dict.matrix_html.$wrapper;
	const inspector = new FakeNode("div", {}, ["ct-lm-inspector"]);
	wrapper.inspector = inspector;
	assert.match(wrapper.innerHTML, /الإجمالي الظاهر/);
	assert.match(wrapper.innerHTML, /data-editable="true"/);
	assert.equal(
		harness.calls[0].method,
		"construction.api.location_matrix_api.get_location_matrix_filters"
	);
	assert.equal(
		harness.calls[1].method,
		"construction.api.location_matrix_api.get_location_matrix"
	);
	assert.deepEqual(JSON.parse(JSON.stringify(harness.calls[1].args)), {
		project: "PRJ-1",
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		boq_item_stage: "",
		measurement_date: "2026-12-14",
		execution_breakdown: "",
		project_location: "",
		uom: "",
	});

	// Real DOM input event records edit and updates the selected-cell inspector.
	const { cell, input, mode } = findCellNode(wrapper, "STG-1", "PLOC-002");
	input.value = "25.00";
	input.dispatchEvent({ type: "input" });
	assert.equal(handle.edits["PLOC-002::STG-1"].entered_value_raw, "25.00");
	assert.equal(handle.edits["PLOC-002::STG-1"].entry_mode, "Cumulative");
	assert.equal(handle.edits["PLOC-002::STG-1"].expected_prior_accepted_qty, "0.00");
	assert.equal(handle.edits["PLOC-002::STG-1"].expected_policy_version, 1);
	assert.equal(handle.edits["PLOC-002::STG-1"].expected_basis_qty, "200.00");
	mode.value = "Percent of Unit Stage Plan";
	mode.dispatchEvent({ type: "change" });
	assert.equal(handle.edits["PLOC-002::STG-1"].entry_mode, "Percent of Unit Stage Plan");
	cell.dispatchEvent({ type: "click", target: cell });
	assert.match(inspector.innerHTML, /PLOC-002/);
	assert.match(inspector.innerHTML, /Percent of Unit Stage Plan|نسبة من خطة مرحلة الوحدة/);
	assert.match(inspector.innerHTML, /25\.00/);

	// Changing the stage selector reloads through the server with all filters and
	// clears old-context edits (with a confirm prompt).
	const callsBeforeStage = harness.calls.length;
	const stageField = dialog.fields_dict.boq_item_stage;
	stageField.$input.value = "STG-1";
	stageField.$input.dispatchEvent({ type: "change" });
	assert.equal(harness.confirms.length, 1);
	assert.equal(harness.calls.length, callsBeforeStage + 1);
	assert.equal(harness.calls[harness.calls.length - 1].args.boq_item_stage, "STG-1");
	assert.equal(Object.keys(handle.edits).length, 0);

	// Date and villa/EBS changes each reload with their filter values.
	const dateNode = dialog.fields_dict.measurement_date.$input;
	dateNode.value = "2026-12-16";
	dateNode.dispatchEvent({ type: "change" });
	assert.equal(harness.calls[harness.calls.length - 1].args.measurement_date, "2026-12-16");
	const ebField = dialog.fields_dict.execution_breakdown;
	ebField.$input.value = "EBS-2";
	ebField.$input.dispatchEvent({ type: "change" });
	assert.equal(harness.calls[harness.calls.length - 1].args.execution_breakdown, "EBS-2");
	const unitField = dialog.fields_dict.project_location;
	unitField.$input.value = "PLOC-001";
	unitField.$input.dispatchEvent({ type: "change" });
	assert.equal(harness.calls[harness.calls.length - 1].args.project_location, "PLOC-001");

	// Stale response invalidation: older request callback must not overwrite newer.
	harness.setDeferMatrix(true);
	const startIndex = harness.calls.length;
	const itemField = dialog.fields_dict.boq_item;
	itemField.$input.value = "ITEM-OTHER";
	itemField.$input.dispatchEvent({ type: "change" });
	// Item change also refreshes stage filters first.
	const lastFilterCall = harness.calls.find(
		(c, idx) =>
			idx >= startIndex &&
			c.method === "construction.api.location_matrix_api.get_location_matrix_filters" &&
			c.args.boq_item === "ITEM-OTHER"
	);
	assert.ok(lastFilterCall, "BOQ item change must refresh filters for the new item");
	harness.setFilterImpl((args) =>
		makePayload({
			boq_header: args.boq_header,
			boq_item: args.boq_item,
			items: [{ name: args.boq_item, title: args.boq_item, uom: "m" }],
			boq_item_stage: args.boq_item_stage || "",
			measurement_date: args.measurement_date || "2026-12-14",
		})
	);
	// Trigger two filter changes while matrix callbacks are deferred.
	dateNode.value = "2026-12-17";
	dateNode.dispatchEvent({ type: "change" });
	const staleCallIndex = harness.calls.length - 1;
	dateNode.value = "2026-12-18";
	dateNode.dispatchEvent({ type: "change" });
	const freshCallIndex = harness.calls.length - 1;
	assert.equal(harness.calls[staleCallIndex].args.measurement_date, "2026-12-17");
	assert.equal(harness.calls[freshCallIndex].args.measurement_date, "2026-12-18");
	const pending = harness.pendingMatrix.slice();
	pending.forEach((respond) => respond());
	assert.equal(handle.payload.measurement_date, "2026-12-18");
	assert.equal(handle.context.measurement_date, "2026-12-18");

	// Primary action saves the current filter context and clears edits on real callback.
	harness.setDeferMatrix(false);
	const stageNodeAfter = dialog.fields_dict.boq_item_stage.$input;
	stageNodeAfter.value = "STG-1";
	stageNodeAfter.dispatchEvent({ type: "change" });
	assert.ok(handle.payload, "matrix must be loaded for the current context");
	assert.equal(handle.context.boq_item_stage, "STG-1");
	const editCell = findCellNode(wrapper, "STG-1", "PLOC-001");
	editCell.input.value = "30.00";
	editCell.input.dispatchEvent({ type: "input" });
	assert.ok(Object.keys(handle.edits).length >= 1);
	const saveCallsBefore = harness.calls.filter(
		(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
	).length;
	dialog.cfg.primary_action({
		boq_header: "SA",
		boq_item: "ITEM-OTHER",
		boq_item_stage: "STG-1",
		execution_breakdown: "EBS-2",
		project_location: "PLOC-001",
		measurement_date: "2026-12-18",
	});
	const saveCalls = harness.calls.filter(
		(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
	);
	assert.equal(saveCalls.length, saveCallsBefore + 1);
	const saveCall = saveCalls[saveCalls.length - 1];
	assert.equal(saveCall.type, "POST");
	assert.equal(saveCall.args.project, "PRJ-1");
	assert.equal(saveCall.args.boq_header, "SA");
	assert.equal(saveCall.args.boq_item, "ITEM-OTHER");
	assert.equal(saveCall.args.measurement_date, "2026-12-18");
	assert.equal(saveCall.args.boq_item_stage, "STG-1");
	assert.equal(saveCall.args.execution_breakdown, "EBS-2");
	assert.equal(saveCall.args.project_location, "PLOC-001");
	assert.equal(saveCall.args.rows.length, 1);
	assert.equal(saveCall.args.rows[0].boq_item_stage, "STG-1");
	assert.equal(saveCall.args.rows[0].project_location, "PLOC-001");
	assert.equal(saveCall.args.rows[0].entry_mode, "Cumulative");
	assert.equal(saveCall.args.rows[0].entered_value_raw, "30.00");
	assert.equal(saveCall.args.rows[0].expected_prior_accepted_qty, "40.00");
	assert.equal(typeof saveCall.args.rows[0].entered_value_raw, "string");
	assert.equal(JSON.parse(JSON.stringify(saveCall.args.rows[0])).entered_value_raw, "30.00");
	assert.deepEqual(JSON.parse(JSON.stringify(handle.saved)), harness.saveResponse);
	assert.equal(dialog.hidden, true);
	assert.equal(Object.keys(handle.edits).length, 0);
});

test("Failed matrix save releases the saving guard so a corrected retry can succeed", () => {
	const harness = makeFakeFrappe();
	const { api } = loadMatrixModule({ frappeStub: harness.frappeStub });
	const handle = api.open({
		project: "PRJ-1",
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		measurement_date: "2026-12-14",
		on_saved(saved) {
			handle.saved = saved;
		},
	});
	const dialog = harness.dialogs[0];
	const wrapper = dialog.fields_dict.matrix_html.$wrapper;
	const { input } = findCellNode(wrapper, "STG-1", "PLOC-001");
	input.value = "30.005";
	input.dispatchEvent({ type: "input" });
	harness.setSaveError({ exc_type: "ValidationError", exc: "two decimal places" });
	dialog.cfg.primary_action({
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		boq_item_stage: "",
		execution_breakdown: "",
		project_location: "",
		measurement_date: "2026-12-14",
	});
	const failedSaveCalls = harness.calls.filter(
		(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
	);
	assert.equal(failedSaveCalls.length, 1);
	assert.equal(dialog.hidden, false, "dialog must stay open after validation error");
	assert.ok(Object.keys(handle.edits).length >= 1, "edits must remain for correction");
	assert.equal(handle.saved, undefined);

	// Correct the raw value and retry the same dialog; the guard must be released.
	harness.setSaveError(null);
	input.value = "30.00";
	input.dispatchEvent({ type: "input" });
	dialog.cfg.primary_action({
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		boq_item_stage: "",
		execution_breakdown: "",
		project_location: "",
		measurement_date: "2026-12-14",
	});
	const saveCalls = harness.calls.filter(
		(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
	);
	assert.equal(saveCalls.length, 2, "corrected retry must call save again");
	assert.equal(saveCalls[1].args.rows[0].entered_value_raw, "30.00");
	assert.deepEqual(JSON.parse(JSON.stringify(handle.saved)), harness.saveResponse);
	assert.equal(dialog.hidden, true);
	assert.equal(Object.keys(handle.edits).length, 0);
});

test("Primary action with changed filters refreshes instead of saving old edits under the wrong date/item", () => {
	const harness = makeFakeFrappe();
	const { api } = loadMatrixModule({ frappeStub: harness.frappeStub });
	const handle = api.open({
		project: "PRJ-1",
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		measurement_date: "2026-12-14",
	});
	const dialog = harness.dialogs[0];
	const wrapper = dialog.fields_dict.matrix_html.$wrapper;
	const { input } = findCellNode(wrapper, "STG-1", "PLOC-002");
	input.value = "10.00";
	input.dispatchEvent({ type: "input" });
	assert.equal(Object.keys(handle.edits).length, 1);
	const saveCountBefore = harness.calls.filter(
		(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
	).length;
	dialog.cfg.primary_action({
		boq_header: "SA",
		boq_item: "ITEM-LINE",
		boq_item_stage: "",
		execution_breakdown: "",
		project_location: "",
		measurement_date: "2026-12-15",
	});
	assert.equal(
		harness.calls.filter(
			(c) => c.method === "construction.api.location_matrix_api.save_location_matrix_draft"
		).length,
		saveCountBefore
	);
	assert.equal(Object.keys(handle.edits).length, 0);
	assert.match(harness.msgprints[harness.msgprints.length - 1], /refreshed|تحديث/);
	assert.equal(handle.filterState.measurement_date, "2026-12-15");
});

test("Progress Measurement form provides explicit entry mode and raw text path for direct, aggregate and staged modes", () => {
	const handlers = {};
	const dialogs = [];
	const alerts = [];
	const msgprints = [];
	const materialized = [];

	class RawDialog {
		constructor(cfg) {
			this.cfg = cfg;
			this.hidden = false;
			dialogs.push(this);
		}
		show() {
			this.shown = true;
		}
		hide() {
			this.hidden = true;
		}
		set_query(fieldname, fn) {
			this.queries = this.queries || {};
			this.queries[fieldname] = fn;
		}
	}

	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
			Dialog: RawDialog,
		},
		utils: {
			escape_html: (s) => String(s),
			add_link_title() {},
		},
		model: {
			set_value(cdt, cdn, field, value) {
				materialized.push({ cdt, cdn, field, value });
				if (sandbox.locals[cdt] && sandbox.locals[cdt][cdn]) {
					sandbox.locals[cdt][cdn][field] = value;
				}
			},
		},
		call() {},
		show_alert(arg) {
			alerts.push(arg);
		},
		msgprint(msg) {
			msgprints.push(msg);
		},
		prompt() {},
	};
	const __ = (str, args) => {
		if (!Array.isArray(args)) return str;
		return str.replace(/\{(\d+)\}/g, (_m, idx) => String(args[Number(idx)]));
	};
	const sandbox = {
		frappe: frappeStub,
		__,
		locals: {},
		console,
	};
	vm.runInNewContext(fs.readFileSync(PM_JS, "utf8"), sandbox, { filename: PM_JS });
	assert.ok(handlers["Progress Measurement"]);
	assert.ok(handlers["Progress Measurement Line"]);

	const gridListeners = {};
	const gridWrapper = {
		addEventListener(type, fn, capture) {
			gridListeners[type] = { fn, capture };
		},
	};
	const added = [];
	const frm = {
		doc: {
			name: "new-pm-raw",
			project: "PRJ-1",
			boq_header: "SA",
			measurement_type: "Regular Period",
			status: "Draft",
			measurement_date: "2026-12-14",
			lines: [],
		},
		fields_dict: { lines: { grid: { wrapper: gridWrapper } } },
		is_new: () => true,
		is_dirty: () => false,
		set_read_only() {},
		set_df_property() {},
		set_query() {},
		add_custom_button(label, fn) {
			this.buttons = this.buttons || {};
			this.buttons[label] = fn;
			return {
				addClass() {
					return this;
				},
			};
		},
		add_child(table, row) {
			const child = { ...row };
			this.doc[table].push(child);
			added.push(child);
			return child;
		},
		refresh_field() {},
		dirty() {},
		reload_doc() {},
	};
	handlers["Progress Measurement"].refresh(frm);
	assert.equal(gridListeners.change.capture, true);
	assert.ok(frm.buttons["Add Raw Measurement Entry"]);
	frm.buttons["Add Raw Measurement Entry"]();
	assert.equal(dialogs.length, 1);
	const dialog = dialogs[0];
	const fields = Object.fromEntries(dialog.cfg.fields.map((f) => [f.fieldname, f]));
	assert.equal(fields.entry_mode.fieldtype, "Select");
	assert.equal(fields.entry_mode.options.split("\n").length, 6);
	assert.equal(fields.entered_value_raw.fieldtype, "Data");
	assert.equal(fields.boq_item.fieldtype, "Link");
	assert.equal(fields.boq_item_stage.fieldtype, "Link");
	assert.equal(fields.project_location.fieldtype, "Link");
	assert.ok(dialog.queries.boq_item().filters.boq_header === "SA");
	assert.ok(dialog.queries.project_location().filters.boq_header === "SA");

	dialog.cfg.primary_action({
		boq_item: "ITEM-AGG",
		entry_mode: "Percent of Item Planned",
		entered_value_raw: "25.00",
		percent_retention: "5.00",
	});
	assert.equal(added.length, 1);
	assert.equal(added[0].boq_item, "ITEM-AGG");
	assert.equal(added[0].boq_item_stage, null);
	assert.equal(added[0].project_location, null);
	assert.equal(added[0].entry_mode, "Percent of Item Planned");
	assert.equal(added[0].entered_value_raw, "25.00");
	assert.equal(typeof added[0].entered_value_raw, "string");
	assert.equal(added[0].entered_value, 25);
	assert.equal(added[0].percent_retention, "5.00");
	assert.equal(dialog.hidden, true);
	assert.match(alerts[0].message, /Added raw measurement entry/);

	dialog.cfg.primary_action({
		boq_item: "ITEM-LINE",
		boq_item_stage: "STG-1",
		project_location: "PLOC-001",
		entry_mode: "Cumulative",
		entered_value_raw: "40.005",
		remarks: "raw precision check",
	});
	assert.equal(added.length, 2);
	assert.equal(added[1].entry_mode, "Cumulative");
	assert.equal(added[1].entered_value_raw, "40.005");
	assert.equal(added[1].project_location, "PLOC-001");
	assert.equal(added[1].boq_item_stage, "STG-1");
	assert.equal(added[1].remarks, "raw precision check");

	// Blank is rejected; trailing-zero 40.000 and explicit 0.00 raw text are
	// preserved verbatim without numeric coercion of the raw field.
	const beforeBlank = added.length;
	dialog.cfg.primary_action({
		boq_item: "ITEM-AGG",
		entry_mode: "Cumulative",
		entered_value_raw: "   ",
	});
	assert.equal(added.length, beforeBlank);
	assert.match(String(msgprints[msgprints.length - 1]), /raw entered value/i);
	dialog.cfg.primary_action({
		boq_item: "ITEM-LINE",
		boq_item_stage: "STG-1",
		project_location: "PLOC-001",
		entry_mode: "Cumulative",
		entered_value_raw: "40.000",
	});
	assert.equal(added.length, 3);
	assert.equal(added[2].entered_value_raw, "40.000");
	assert.equal(added[2].entered_value, 40);
	dialog.cfg.primary_action({
		boq_item: "ITEM-LINE",
		boq_item_stage: "STG-1",
		project_location: "PLOC-002",
		entry_mode: "Cumulative",
		entered_value_raw: "0.00",
	});
	assert.equal(added.length, 4);
	assert.equal(added[3].entered_value_raw, "0.00");
	assert.equal(added[3].entered_value, 0);

	// Actual grid change capture preserves operator text before Frappe's
	// Float control coerces it (precision 2 would otherwise turn 40.005 into
	// 40.01 and 40.000 into 40).
	function domNode(attrs, classes, parent, value) {
		return {
			value,
			parentNode: parent,
			getAttribute(name) {
				return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
			},
			classList: {
				contains(className) {
					return classes.indexOf(className) !== -1;
				},
			},
		};
	}
	const rowNode = domNode({ "data-name": "row-1" }, ["grid-row"], null);
	const controlNode = domNode(
		{ "data-fieldname": "entered_value", "data-fieldtype": "Float" },
		[],
		rowNode
	);
	const inputNode = domNode({}, [], controlNode, "40.005");
	sandbox.locals["Progress Measurement Line"] = {
		"row-1": { entered_value: 0, entered_value_raw: "" },
	};
	const lineRow = sandbox.locals["Progress Measurement Line"]["row-1"];
	gridListeners.change.fn({ target: inputNode });
	lineRow.entered_value = 40.01; // simulated Frappe precision-2 coercion
	handlers["Progress Measurement Line"].entered_value(frm, "Progress Measurement Line", "row-1");
	assert.equal(lineRow.entered_value_raw, "40.005");
	assert.equal(materialized[materialized.length - 1].value, "40.005");

	inputNode.value = "40.000";
	gridListeners.change.fn({ target: inputNode });
	lineRow.entered_value = 40;
	handlers["Progress Measurement Line"].entered_value(frm, "Progress Measurement Line", "row-1");
	assert.equal(lineRow.entered_value_raw, "40.000");
	assert.equal(materialized[materialized.length - 1].value, "40.000");

	inputNode.value = "0.00";
	gridListeners.change.fn({ target: inputNode });
	lineRow.entered_value = 0;
	handlers["Progress Measurement Line"].entered_value(frm, "Progress Measurement Line", "row-1");
	assert.equal(lineRow.entered_value_raw, "0.00");

	inputNode.value = "";
	gridListeners.change.fn({ target: inputNode });
	lineRow.entered_value = null;
	handlers["Progress Measurement Line"].entered_value(frm, "Progress Measurement Line", "row-1");
	assert.equal(lineRow.entered_value_raw, "");
	assert.notEqual(lineRow.entered_value_raw, "0");

	// Programmatic/legacy fallback still mirrors a plain float string.
	sandbox.locals["Progress Measurement Line"]["row-2"] = {
		entered_value: 40.5,
		entered_value_raw: "",
	};
	handlers["Progress Measurement Line"].entered_value(frm, "Progress Measurement Line", "row-2");
	assert.equal(sandbox.locals["Progress Measurement Line"]["row-2"].entered_value_raw, "40.5");
	assert.equal(materialized[materialized.length - 1].field, "entered_value_raw");
	assert.equal(materialized[materialized.length - 1].value, "40.5");
});

test("Progress Measurement Desk form opens the Site Matrix and policy form wires governed actions", () => {
	const handlers = {};
	const matrixCalls = [];
	const msgprints = [];
	const sandbox = {
		console,
		__: (text) => text,
		locals: {},
		window: {
			ConstructionLocationMatrix: {
				open(opts) {
					matrixCalls.push(opts);
				},
			},
		},
		frappe: {
			ui: {
				form: {
					on(doctype, cfg) {
						handlers[doctype] = cfg;
					},
				},
			},
			utils: { escape_html: (s) => String(s) },
			show_alert() {},
			msgprint(msg) {
				msgprints.push(msg);
			},
			set_route() {
				matrixCalls.push({ route: Array.from(arguments) });
			},
			call() {},
		},
	};
	sandbox.globalThis = sandbox;
	vm.runInNewContext(fs.readFileSync(PM_JS, "utf8"), sandbox, { filename: PM_JS });
	const buttons = {};
	const frm = {
		doc: {
			name: "PM-SA-1",
			project: "PRJ-1",
			boq_header: "SA",
			measurement_type: "Regular Period",
			status: "Draft",
			lines: [],
			measurement_date: "2026-12-14",
		},
		fields_dict: {},
		is_new: () => false,
		set_read_only() {},
		set_df_property() {},
		set_query() {},
		add_custom_button(label, fn) {
			buttons[label] = fn;
			return {
				addClass() {
					return this;
				},
			};
		},
	};
	handlers["Progress Measurement"].refresh(frm);
	assert.ok(buttons["Open Site Matrix"]);
	buttons["Open Site Matrix"]();
	assert.equal(matrixCalls.length, 1);
	assert.equal(matrixCalls[0].project, "PRJ-1");
	assert.equal(matrixCalls[0].boq_header, "SA");
	assert.equal(typeof matrixCalls[0].on_saved, "function");
	matrixCalls[0].on_saved({ progress_measurement: "PM-SA-999" });

	const policyHandlers = {};
	const policyButtons = {};
	const policyCalls = [];
	const policySandbox = {
		console,
		__: (text) => text,
		frappe: {
			ui: {
				form: {
					on(doctype, cfg) {
						policyHandlers[doctype] = cfg;
					},
				},
			},
			confirm(_msg, fn) {
				fn();
			},
			call(opts) {
				policyCalls.push(opts);
				if (opts.callback) opts.callback();
			},
		},
	};
	vm.runInNewContext(fs.readFileSync(POLICY_JS, "utf8"), policySandbox, { filename: POLICY_JS });
	const policyFrm = {
		doc: { name: "LMP-001", status: "Draft" },
		is_new: () => false,
		add_custom_button(label, fn) {
			policyButtons[label] = fn;
			return {
				addClass() {
					return this;
				},
			};
		},
		reload_doc() {},
	};
	policyHandlers["Location Measurement Policy"].refresh(policyFrm);
	assert.ok(policyButtons["Approve Policy"]);
	policyButtons["Approve Policy"]();
	assert.equal(
		policyCalls[0].method,
		"construction.api.location_matrix_api.approve_location_measurement_policy"
	);
	const activeFrm = {
		doc: { name: "LMP-001", status: "Active" },
		is_new: () => false,
		add_custom_button(label, fn) {
			policyButtons[label] = fn;
			return {
				addClass() {
					return this;
				},
			};
		},
		reload_doc() {},
	};
	policyHandlers["Location Measurement Policy"].refresh(activeFrm);
	assert.ok(policyButtons["Withdraw Policy"]);
	policyButtons["Withdraw Policy"]();
	assert.equal(
		policyCalls[1].method,
		"construction.api.location_matrix_api.withdraw_location_measurement_policy"
	);
});
