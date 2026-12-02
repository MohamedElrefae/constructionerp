"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const PM_JS_PATH = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"progress_measurement",
	"progress_measurement.js"
);

function loadProgressMeasurementForm(callHandler) {
	const handlers = {};
	const alerts = [];
	const msgprints = [];
	const calls = [];
	const dialogs = [];
	const linkTitles = [];

	class FakeDialog {
		constructor(cfg) {
			this.cfg = cfg;
			this.shown = false;
			this.hidden = false;
			dialogs.push(this);
		}
		show() {
			this.shown = true;
		}
		hide() {
			this.hidden = true;
		}
	}

	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
			Dialog: FakeDialog,
		},
		utils: {
			escape_html(str) {
				return String(str)
					.replace(/&/g, "&amp;")
					.replace(/</g, "&lt;")
					.replace(/>/g, "&gt;")
					.replace(/"/g, "&quot;");
			},
			add_link_title(dt, dn, title) {
				linkTitles.push({ doctype: dt, docname: dn, title });
			},
		},
		call(opts) {
			calls.push(opts);
			if (typeof callHandler === "function") {
				return callHandler(opts);
			}
		},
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
		__: __,
		locals: {},
		console,
	};
	const src = fs.readFileSync(PM_JS_PATH, "utf8");
	vm.runInNewContext(src, sandbox, { filename: PM_JS_PATH });

	return {
		handler: handlers["Progress Measurement"],
		alerts,
		msgprints,
		calls,
		dialogs,
		linkTitles,
	};
}

function makeFakeFrm(docOverrides = {}, { isNew = false, isDirty = false } = {}) {
	const buttons = {};
	const queries = {};
	const dfProps = {};
	let refreshedFields = [];
	let readOnly = false;
	let dirtyCalls = 0;
	const doc = {
		name: isNew ? "new-pm-1" : "PM-BOQ-1-00001",
		project: "PROJ-001",
		boq_header: "BOQ-001",
		measurement_type: "Regular Period",
		status: "Draft",
		execution_node_filter: "EBN-0001",
		lines: [],
		...docOverrides,
	};

	return {
		doc,
		buttons,
		queries,
		dfProps,
		refreshedFields,
		get readOnly() {
			return readOnly;
		},
		get dirtyCalls() {
			return dirtyCalls;
		},
		is_new: () => isNew,
		is_dirty: () => isDirty || dirtyCalls > 0,
		dirty() {
			dirtyCalls += 1;
		},
		set_read_only() {
			readOnly = true;
		},
		set_df_property(fieldname, prop, val) {
			dfProps[`${fieldname}.${prop}`] = val;
		},
		set_value(fieldname, val) {
			doc[fieldname] = val;
			return Promise.resolve(val);
		},
		add_custom_button(label, fn) {
			buttons[label] = fn;
			return {
				addClass() {
					return this;
				},
			};
		},
		set_query(field, childOrFn, maybeFn) {
			const key = maybeFn ? `${childOrFn}.${field}` : field;
			queries[key] = maybeFn || childOrFn;
		},
		clear_table(tableField) {
			doc[tableField] = [];
		},
		add_child(tableField, rowData) {
			if (!Array.isArray(doc[tableField])) {
				doc[tableField] = [];
			}
			const child = { ...rowData };
			doc[tableField].push(child);
			return child;
		},
		refresh_field(field) {
			refreshedFields.push(field);
		},
		reload_doc() {},
	};
}

test("Draft Regular Period exposes Load Stages for Location and populates stages via GET", () => {
	const { handler, calls, alerts } = loadProgressMeasurementForm((opts) => {
		if (
			opts.method ===
			"construction.api.progress_measurement_api.get_stages_for_execution_location"
		) {
			opts.callback({
				message: {
					boq_header: "BOQ-001",
					execution_node: "EBN-0001",
					stages: [
						{
							boq_item: "BOQI-1",
							boq_structure: "BS-1",
							boq_item_stage: "STG-1",
							execution_node: "EBN-0002",
							uom: "m3",
							planned_qty: 60,
							stage_planned_qty_snapshot: 60,
							previous_accepted_qty: 10,
							source_drawing_revision: "BQR-1",
							pricing_revision_snapshot: "BQR-1",
							entry_mode: "Incremental",
						},
						{
							boq_item: "BOQI-2",
							boq_structure: "BS-2",
							boq_item_stage: "STG-2",
							execution_node: "EBN-0003",
							uom: "m2",
							planned_qty: 40,
							stage_planned_qty_snapshot: 40,
							previous_accepted_qty: 0,
							source_drawing_revision: null,
							pricing_revision_snapshot: "BQR-2",
							entry_mode: "Incremental",
						},
					],
				},
			});
		}
	});

	const frm = makeFakeFrm({}, { isNew: true });
	handler.refresh(frm);

	assert.ok(
		frm.buttons["Load Stages for Location"],
		"Button must be present on Draft Regular Period"
	);
	frm.buttons["Load Stages for Location"]();

	assert.equal(calls.length, 1);
	assert.equal(calls[0].type, "GET");
	assert.deepEqual(JSON.parse(JSON.stringify(calls[0].args)), {
		boq_header: "BOQ-001",
		execution_node: "EBN-0001",
	});
	assert.equal(frm.doc.lines.length, 2);
	assert.equal(frm.doc.lines[0].boq_item_stage, "STG-1");
	assert.equal(frm.doc.lines[0].previous_accepted_qty, 10);
	assert.equal(frm.doc.lines[0].stage_planned_qty_snapshot, 60);
	assert.equal(frm.doc.lines[0].entered_value, 0);
	assert.equal(frm.doc.lines[1].boq_item_stage, "STG-2");
	assert.deepEqual(frm.refreshedFields, ["lines"]);
	assert.equal(alerts[0].indicator, "green");
	assert.match(alerts[0].message, /Loaded 2 stage\(s\) for location\./);
});

test("Reloading location preserves already-entered rows and appends only missing stages", () => {
	const { handler, alerts } = loadProgressMeasurementForm((opts) => {
		opts.callback({
			message: {
				stages: [
					{
						boq_item: "BOQI-1",
						boq_structure: "BS-1",
						boq_item_stage: "STG-1",
						execution_node: "EBN-0002",
						uom: "m3",
						planned_qty: 60,
						previous_accepted_qty: 10,
					},
					{
						boq_item: "BOQI-2",
						boq_structure: "BS-2",
						boq_item_stage: "STG-2",
						execution_node: "EBN-0003",
						uom: "m2",
						planned_qty: 40,
						previous_accepted_qty: 5,
					},
				],
			},
		});
	});

	const frm = makeFakeFrm({
		lines: [
			{
				boq_item: "BOQI-1",
				boq_structure: "BS-1",
				boq_item_stage: "STG-1",
				execution_node: "EBN-0002",
				entry_mode: "Cumulative",
				entered_value: 25,
				remarks: "Pour #1 verified",
			},
		],
	});
	handler.refresh(frm);

	// First reload: STG-1 must be preserved intact, STG-2 appended
	frm.buttons["Load Stages for Location"]();
	assert.equal(frm.doc.lines.length, 2);
	assert.equal(frm.doc.lines[0].entry_mode, "Cumulative");
	assert.equal(frm.doc.lines[0].entered_value, 25);
	assert.equal(frm.doc.lines[0].remarks, "Pour #1 verified");
	assert.equal(frm.doc.lines[1].boq_item_stage, "STG-2");
	assert.equal(frm.doc.lines[1].entered_value, 0);
	assert.match(
		alerts[0].message,
		/Loaded 1 new stage\(s\) for location; preserved 1 existing row\(s\)\./
	);

	// Second reload: nothing duplicated, both existing entries preserved
	frm.doc.lines[1].entered_value = 12;
	frm.buttons["Load Stages for Location"]();
	assert.equal(frm.doc.lines.length, 2);
	assert.equal(frm.doc.lines[0].entered_value, 25);
	assert.equal(frm.doc.lines[1].entered_value, 12);
	assert.match(alerts[1].message, /All 2 stage\(s\) for this location are already loaded/);
});

test("Load Stages for Location validates missing header/filter and is hidden on non-Draft or Adjustment", () => {
	const { handler, calls, msgprints } = loadProgressMeasurementForm();

	const missingFilterFrm = makeFakeFrm({ execution_node_filter: "" });
	handler.refresh(missingFilterFrm);
	missingFilterFrm.buttons["Load Stages for Location"]();
	assert.equal(calls.length, 0);
	assert.equal(msgprints.length, 1);

	const correctionFrm = makeFakeFrm({ measurement_type: "Dated Adjustment / Correction" });
	handler.refresh(correctionFrm);
	assert.equal(correctionFrm.buttons["Load Stages for Location"], undefined);

	const acceptedFrm = makeFakeFrm({ status: "Accepted" });
	handler.refresh(acceptedFrm);
	assert.equal(acceptedFrm.buttons["Load Stages for Location"], undefined);
	assert.equal(acceptedFrm.readOnly, true);

	// Query filter uses permission-checked search_execution_location_filter for active project nodes
	const q = missingFilterFrm.queries["execution_node_filter"]();
	assert.deepEqual(JSON.parse(JSON.stringify(q)), {
		query: "construction.api.progress_measurement_api.search_execution_location_filter",
		filters: { project: "PROJ-001", boq_header: "BOQ-001" },
	});
	assert.equal(missingFilterFrm.dfProps["execution_node_filter.read_only"], 1);
	assert.ok(
		missingFilterFrm.buttons["Select Execution Location"],
		"Select Execution Location button must be registered on Draft Regular Period"
	);
});

test("Blank starter row is pruned on Load Stages and Select Execution Location picker sets execution_node_filter", async () => {
	const { handler, calls, dialogs, linkTitles, alerts } = loadProgressMeasurementForm((opts) => {
		if (
			opts.method ===
			"construction.api.progress_measurement_api.get_execution_locations_for_filter"
		) {
			opts.callback({
				message: [
					{
						name: "EBN-0001",
						title: "Desk Bldg 1",
						ebs_code: "EBS-0001",
						path: "Desk Bldg 1",
					},
					{
						name: "EBN-0002",
						title: "Desk Floor 1",
						ebs_code: "EBS-0002",
						path: "Desk Bldg 1 / Desk Floor 1",
					},
				],
			});
		} else if (
			opts.method ===
			"construction.api.progress_measurement_api.get_stages_for_execution_location"
		) {
			opts.callback({
				message: {
					stages: [
						{
							boq_item: "BOQI-1",
							boq_structure: "BS-1",
							boq_item_stage: "STG-1",
							execution_node: "EBN-0002",
							uom: "Nos",
							planned_qty: 60,
							previous_accepted_qty: 0,
						},
						{
							boq_item: "BOQI-1",
							boq_structure: "BS-1",
							boq_item_stage: "STG-2",
							execution_node: "EBN-0002",
							uom: "Nos",
							planned_qty: 40,
							previous_accepted_qty: 0,
						},
					],
				},
			});
		}
	});

	// Frappe new form pre-populates 1 untouched blank starter row in reqd child table `lines`
	const frm = makeFakeFrm(
		{
			execution_node_filter: "",
			lines: [{ idx: 1, entered_value: 0 }],
		},
		{ isNew: true }
	);
	handler.refresh(frm);

	// 1) Pick location via governed Select dialog
	frm.buttons["Select Execution Location"]();
	assert.equal(
		calls[0].method,
		"construction.api.progress_measurement_api.get_execution_locations_for_filter"
	);
	assert.equal(calls[0].type, "GET");
	assert.equal(dialogs.length, 1);
	assert.equal(dialogs[0].shown, true);
	assert.equal(dialogs[0].cfg.fields[0].fieldtype, "Select");
	assert.equal(dialogs[0].cfg.fields[0].options[2].value, "EBN-0002");

	dialogs[0].cfg.primary_action({ execution_node: "EBN-0002" });
	await Promise.resolve();
	assert.equal(dialogs[0].hidden, true);
	assert.equal(frm.doc.execution_node_filter, "EBN-0002");
	assert.equal(linkTitles[0].docname, "EBN-0002");
	assert.equal(linkTitles[0].title, "Desk Floor 1");

	// 2) Load stages prunes the untouched blank starter row so only 2 real stage rows exist
	frm.buttons["Load Stages for Location"]();
	assert.equal(frm.doc.lines.length, 2);
	assert.equal(frm.doc.lines[0].boq_item_stage, "STG-1");
	assert.equal(frm.doc.lines[1].boq_item_stage, "STG-2");
	assert.ok(frm.dirtyCalls >= 1);
	assert.match(alerts[0].message, /Loaded 2 stage\(s\) for location\./);
});
