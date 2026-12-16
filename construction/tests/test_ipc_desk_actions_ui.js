"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const PROFILE_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_commercial_profile",
	"contract_commercial_profile.js"
);
const BOQ_HEADER_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"boq_header",
	"boq_header.js"
);
const IPC_CALC_LIST_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_calculation",
	"ipc_calculation_list.js"
);
const IPC_CERT_LIST_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_contract_certificate",
	"ipc_contract_certificate_list.js"
);
const IPC_CALC_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_calculation",
	"ipc_calculation.js"
);

function createHarness(options) {
	const opts = options || {};
	const formHandlers = {};
	const listviewSettings = {};
	const calls = [];
	const alerts = [];
	const msgs = [];
	const routes = [];
	const confirms = [];
	const dialogs = [];

	const __ = (text, args) => {
		if (!Array.isArray(args)) return text;
		return String(text).replace(/\{(\d+)\}/g, (_m, idx) => String(args[Number(idx)]));
	};

	class FakeDialog {
		constructor(cfg) {
			this.cfg = cfg || {};
			this.hidden = false;
			this.shown = false;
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
		__: __,
		session: { user: opts.user || "comm@example.test" },
		user_roles: opts.roles || ["Contracts Manager"],
		listview_settings: listviewSettings,
		datetime: {
			get_today: () => "2026-12-16",
		},
		defaults: {
			get_default: () => "EGP",
		},
		utils: {
			escape_html: (v) =>
				String(v == null ? "" : v)
					.replace(/&/g, "&amp;")
					.replace(/</g, "&lt;")
					.replace(/>/g, "&gt;")
					.replace(/"/g, "&quot;")
					.replace(/'/g, "&#39;"),
		},
		ui: {
			Dialog: FakeDialog,
			form: {
				on: (doctype, handlers) => {
					formHandlers[doctype] = handlers;
				},
			},
		},
		show_alert: (payload) => alerts.push(payload),
		msgprint: (payload) => msgs.push(payload),
		set_route: (...args) => routes.push(args),
		confirm: (message, onYes) => {
			confirms.push({ message, onYes });
			if (opts.autoConfirm !== false && typeof onYes === "function") {
				onYes();
			}
		},
		call: (req) => {
			calls.push(req);
			if (req.method === "construction.api.ipc_api.get_ipc_feature_flags") {
				if (opts.flagError) {
					if (typeof req.error === "function") req.error({ status: 500 });
					return;
				}
				if (typeof req.callback === "function") {
					req.callback({
						message: {
							enable_ipc_certification:
								opts.enable_ipc_certification !== undefined
									? opts.enable_ipc_certification
									: true,
							enable_progress_measurement_ledger: true,
						},
					});
				}
				return;
			}
			if (
				opts.responses &&
				Object.prototype.hasOwnProperty.call(opts.responses, req.method)
			) {
				const resp = opts.responses[req.method];
				if (typeof req.callback === "function") {
					req.callback({ message: resp });
				}
			}
		},
	};

	const windowObj = {
		__: __,
		frappe: frappeStub,
		$: () => ({ off: () => ({ on: () => {} }) }),
		setTimeout: () => {},
		flt: (v) => Number(v || 0),
		format_currency: (v) => String(v),
		format_number: (v) => String(v),
		ConstructionViewMenu: function () {},
		ConstructionExportMenu: function () {},
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;

	const ctx = vm.createContext(windowObj);
	for (const file of [
		PROFILE_JS,
		BOQ_HEADER_JS,
		IPC_CALC_LIST_JS,
		IPC_CERT_LIST_JS,
		IPC_CALC_JS,
	]) {
		vm.runInContext(fs.readFileSync(file, "utf8"), ctx, { filename: file });
	}

	function makeFrm(doctype, doc, extra) {
		const buttons = {};
		const ex = extra || {};
		return {
			doctype,
			doc: doc || {},
			_buttons: buttons,
			_reloaded: 0,
			dashboard: { add_indicator: () => {} },
			is_new: () => Boolean(ex.is_new),
			is_dirty: () => Boolean(ex.is_dirty),
			reload_doc() {
				this._reloaded += 1;
			},
			add_custom_button: (label, fn, group) => {
				buttons[label] = { fn, group };
			},
			set_value: () => {},
			get_field: () => null,
		};
	}

	function makeListview() {
		const buttons = {};
		return {
			_buttons: buttons,
			page: {
				add_inner_button: (label, fn) => {
					buttons[label] = fn;
				},
			},
		};
	}

	return {
		formHandlers,
		listviewSettings,
		calls,
		alerts,
		msgs,
		routes,
		confirms,
		dialogs,
		makeFrm,
		makeListview,
	};
}

test("Activate Profile appears only on Draft for authorized roles when flag is on, defaults finance_review=0, and blocks dirty forms", () => {
	// Authorized Contracts Manager on Draft
	const h = createHarness({
		user: "comm@example.test",
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.ipc_api.activate_commercial_profile": {
				name: "CCP-BOQ-1",
				approval_state: "Active",
			},
		},
	});
	const frm = h.makeFrm("Contract Commercial Profile", {
		name: "CCP-BOQ-1",
		boq_header: "BOQ-1",
		approval_state: "Draft",
		drafted_by: "comm@example.test",
		contract_type: "Government Direct (Indicative BOQ)",
		customer: "Cust-1",
		currency: "EGP",
		vat_regime: "Law 157/2025 General (14%)",
	});
	h.formHandlers["Contract Commercial Profile"].refresh(frm);
	assert.ok(frm._buttons["Activate Profile"]);
	assert.equal(frm._buttons["Create Opening IPC-000"], undefined);

	frm._buttons["Activate Profile"].fn();
	assert.equal(h.dialogs.length, 1);
	const dlg = h.dialogs[0];
	const summaryHtml = dlg.cfg.fields[0].options;
	assert.ok(summaryHtml.includes("BOQ-1"));
	assert.ok(summaryHtml.includes("Segregation of Duties notice"));
	assert.equal(dlg.cfg.fields[1].fieldname, "finance_review");
	assert.equal(dlg.cfg.fields[1].default, 0);

	// Confirm with default finance_review=0
	dlg.cfg.primary_action({});
	const call0 = h.calls.at(-1);
	assert.equal(call0.method, "construction.api.ipc_api.activate_commercial_profile");
	assert.deepEqual(Object.assign({}, call0.args), {
		profile_name: "CCP-BOQ-1",
		finance_review: 0,
	});
	assert.equal(dlg.hidden, true);
	assert.equal(frm._reloaded, 1);

	// Dirty form blocks dialog
	const dirtyFrm = h.makeFrm(
		"Contract Commercial Profile",
		{ name: "CCP-BOQ-1", approval_state: "Draft" },
		{ is_dirty: true }
	);
	h.formHandlers["Contract Commercial Profile"].refresh(dirtyFrm);
	dirtyFrm._buttons["Activate Profile"].fn();
	assert.equal(h.dialogs.length, 1);
	assert.equal(h.msgs.at(-1).title, "Unsaved Changes");

	// Active profile shows Create Opening IPC-000 shortcut
	const activeFrm = h.makeFrm("Contract Commercial Profile", {
		name: "CCP-BOQ-1",
		boq_header: "BOQ-1",
		approval_state: "Active",
	});
	h.formHandlers["Contract Commercial Profile"].refresh(activeFrm);
	assert.equal(activeFrm._buttons["Activate Profile"], undefined);
	assert.equal(activeFrm._buttons["Create Opening IPC-000"].group, "IPC");

	// Flag off / flag error / unauthorized role -> hidden
	const offH = createHarness({ enable_ipc_certification: false, roles: ["Contracts Manager"] });
	const offFrm = offH.makeFrm("Contract Commercial Profile", {
		name: "CCP-1",
		approval_state: "Draft",
	});
	offH.formHandlers["Contract Commercial Profile"].refresh(offFrm);
	assert.equal(offFrm._buttons["Activate Profile"], undefined);

	const errH = createHarness({ flagError: true, roles: ["Contracts Manager"] });
	const errFrm = errH.makeFrm("Contract Commercial Profile", {
		name: "CCP-1",
		approval_state: "Draft",
	});
	errH.formHandlers["Contract Commercial Profile"].refresh(errFrm);
	assert.equal(errFrm._buttons["Activate Profile"], undefined);

	const siteH = createHarness({ roles: ["Site Engineer"] });
	const siteFrm = siteH.makeFrm("Contract Commercial Profile", {
		name: "CCP-1",
		approval_state: "Draft",
	});
	siteH.formHandlers["Contract Commercial Profile"].refresh(siteFrm);
	assert.equal(siteFrm._buttons["Activate Profile"], undefined);
});

test("BOQ Header and IPC Calculation List expose Create Opening IPC-000 & Prepare IPC Calculation with JSON validation and routing", () => {
	const h = createHarness({
		roles: ["QS Engineer"],
		responses: {
			"construction.api.ipc_api.create_opening_baseline_ipc": { name: "IPC-BOQ-1-000" },
			"construction.api.ipc_api.prepare_ipc_calculation": { name: "IPC-BOQ-1-001" },
		},
	});

	// Draft BOQ Header -> no IPC actions
	const draftHdr = h.makeFrm("BOQ Header", { name: "BOQ-DRAFT", status: "Draft" });
	h.formHandlers["BOQ Header"].refresh(draftHdr);
	assert.equal(draftHdr._buttons["Create Opening IPC-000"], undefined);
	assert.equal(draftHdr._buttons["Prepare IPC Calculation"], undefined);

	// Locked BOQ Header -> both IPC actions
	const lockedHdr = h.makeFrm("BOQ Header", { name: "BOQ-1", status: "Locked" });
	h.formHandlers["BOQ Header"].refresh(lockedHdr);
	assert.equal(lockedHdr._buttons["Create Opening IPC-000"].group, "IPC");
	assert.equal(lockedHdr._buttons["Prepare IPC Calculation"].group, "IPC");

	// Invalid JSON rejected on Historical Opening
	lockedHdr._buttons["Create Opening IPC-000"].fn();
	const openDlg = h.dialogs.at(-1);
	openDlg.cfg.primary_action({
		boq_header: "BOQ-1",
		opening_date: "2026-12-16",
		opening_mode: "Historical Opening",
		items_payload: "{bad json",
	});
	assert.equal(h.msgs.at(-1).title, "Invalid JSON");
	assert.equal(openDlg.hidden, false);

	// Valid Historical Opening creates and routes
	openDlg.cfg.primary_action({
		boq_header: "BOQ-1",
		opening_date: "2026-12-16",
		opening_mode: "Historical Opening",
		opening_reference: "OPEN-REF-1",
		items_payload: '[{"boq_item":"ITEM-1","current_certified_cum_qty":10}]',
		financial_summary_payload: '[{"component_type":"Advance Recovery","approved_amount":500}]',
	});
	const openCall = h.calls.at(-1);
	assert.equal(openCall.method, "construction.api.ipc_api.create_opening_baseline_ipc");
	assert.equal(openCall.args.boq_header, "BOQ-1");
	assert.equal(openCall.args.opening_reference, "OPEN-REF-1");
	assert.equal(openDlg.hidden, true);
	assert.deepEqual(h.routes.at(-1), ["Form", "IPC Calculation", "IPC-BOQ-1-000"]);

	// Prepare IPC Calculation from List View
	const lv = h.makeListview();
	h.listviewSettings["IPC Calculation"].onload(lv);
	assert.ok(lv._buttons["Create Opening IPC-000"]);
	assert.ok(lv._buttons["Prepare IPC Calculation"]);
	lv._buttons["Prepare IPC Calculation"]();
	const prepDlg = h.dialogs.at(-1);
	prepDlg.cfg.primary_action({
		boq_header: "BOQ-1",
		ipc_period_start: "2026-12-01",
		ipc_period_end: "2026-12-16",
		cutoff_date: "2026-12-15",
		cap_at_contract_qty: 1,
	});
	const prepCall = h.calls.at(-1);
	assert.equal(prepCall.method, "construction.api.ipc_api.prepare_ipc_calculation");
	assert.deepEqual(Object.assign({}, prepCall.args), {
		boq_header: "BOQ-1",
		ipc_period_start: "2026-12-01",
		ipc_period_end: "2026-12-16",
		cutoff_date: "2026-12-15",
		cap_at_contract_qty: 1,
	});
	assert.deepEqual(h.routes.at(-1), ["Form", "IPC Calculation", "IPC-BOQ-1-001"]);

	// Unauthorized role on List View sees neither button
	const siteH = createHarness({ roles: ["Site Engineer"] });
	const siteLv = siteH.makeListview();
	siteH.listviewSettings["IPC Calculation"].onload(siteLv);
	assert.equal(siteLv._buttons["Create Opening IPC-000"], undefined);
	assert.equal(siteLv._buttons["Prepare IPC Calculation"], undefined);
});

test("IPC Contract Certificate List exposes multi-header opening and prepare dialogs with header validation", () => {
	const h = createHarness({
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.ipc_api.create_contract_opening_certificate": { name: "IPCC-000" },
			"construction.api.ipc_api.prepare_contract_certificate": { name: "IPCC-001" },
		},
	});
	const lv = h.makeListview();
	h.listviewSettings["IPC Contract Certificate"].onload(lv);
	assert.ok(lv._buttons["Create Contract Opening Certificate"]);
	assert.ok(lv._buttons["Prepare Contract Certificate"]);

	// Empty headers rejected
	lv._buttons["Create Contract Opening Certificate"]();
	const openDlg = h.dialogs.at(-1);
	openDlg.cfg.primary_action({ boq_headers: [], opening_date: "2026-12-16" });
	assert.equal(h.msgs.at(-1).title, "Missing BOQ Headers");

	// Valid multi-header opening deduplicates and calls API
	openDlg.cfg.primary_action({
		boq_headers: [
			{ boq_header: "BOQ-SA" },
			{ boq_header: "BOQ-TA" },
			{ boq_header: "BOQ-SA" },
		],
		lead_boq_header: "BOQ-SA",
		contract_reference: "CREF-01",
		opening_date: "2026-12-16",
		opening_mode: "Zero Opening",
	});
	const openCall = h.calls.at(-1);
	assert.equal(openCall.method, "construction.api.ipc_api.create_contract_opening_certificate");
	assert.equal(openCall.args.boq_headers, '["BOQ-SA","BOQ-TA"]');
	assert.equal(openCall.args.lead_boq_header, "BOQ-SA");
	assert.equal(openCall.args.contract_reference, "CREF-01");
	assert.deepEqual(h.routes.at(-1), ["Form", "IPC Contract Certificate", "IPCC-000"]);

	// Prepare Contract Certificate
	lv._buttons["Prepare Contract Certificate"]();
	const prepDlg = h.dialogs.at(-1);
	prepDlg.cfg.primary_action({
		boq_headers: [{ boq_header: "BOQ-SA" }, { boq_header: "BOQ-TA" }],
		ipc_period_start: "2026-12-01",
		ipc_period_end: "2026-12-16",
		cap_at_contract_qty: 0,
	});
	const prepCall = h.calls.at(-1);
	assert.equal(prepCall.method, "construction.api.ipc_api.prepare_contract_certificate");
	assert.equal(prepCall.args.boq_headers, '["BOQ-SA","BOQ-TA"]');
	assert.deepEqual(h.routes.at(-1), ["Form", "IPC Contract Certificate", "IPCC-001"]);
});

test("Refresh from Approved Measurements appears only on saved standalone regular Draft IPC Calculation and reports delta", () => {
	const h = createHarness({
		roles: ["QS Engineer"],
		responses: {
			"construction.api.ipc_api.refresh_draft_ipc": {
				name: "IPC-001",
				approved_net_payable: 125000,
				items: [{ name: "r1" }, { name: "r2" }],
				evidence_manifest_hash: "hash-new",
			},
		},
	});

	// Excluded states/shapes
	const excluded = [
		h.makeFrm("IPC Calculation", { name: "NEW", status: "Draft" }, { is_new: true }),
		h.makeFrm("IPC Calculation", { name: "IPC-000", status: "Draft", is_opening_baseline: 1 }),
		h.makeFrm("IPC Calculation", {
			name: "IPC-MEM",
			status: "Draft",
			is_opening_baseline: 0,
			contract_certificate: "IPCC-001",
		}),
		h.makeFrm("IPC Calculation", {
			name: "IPC-RET",
			status: "Returned",
			is_opening_baseline: 0,
		}),
		h.makeFrm("IPC Calculation", {
			name: "IPC-SUB",
			status: "Submitted for Certification",
			is_opening_baseline: 0,
		}),
		h.makeFrm("IPC Calculation", {
			name: "IPC-APP",
			status: "Commercial Approved",
			is_opening_baseline: 0,
		}),
	];
	for (const exFrm of excluded) {
		h.formHandlers["IPC Calculation"].refresh(exFrm);
		assert.equal(exFrm._buttons["Refresh from Approved Measurements"], undefined);
	}

	// Dirty standalone Draft blocks refresh
	const dirtyDraft = h.makeFrm(
		"IPC Calculation",
		{ name: "IPC-001", status: "Draft", is_opening_baseline: 0 },
		{ is_dirty: true }
	);
	h.formHandlers["IPC Calculation"].refresh(dirtyDraft);
	assert.ok(dirtyDraft._buttons["Refresh from Approved Measurements"]);
	dirtyDraft._buttons["Refresh from Approved Measurements"].fn();
	assert.equal(h.msgs.at(-1).title, "Unsaved Changes");

	// Clean standalone Draft confirms, refreshes, reloads, and shows delta alert
	const cleanDraft = h.makeFrm("IPC Calculation", {
		name: "IPC-001",
		status: "Draft",
		is_opening_baseline: 0,
		approved_net_payable: 100000,
		items: [{ name: "r1" }],
		evidence_manifest_hash: "hash-old",
	});
	h.formHandlers["IPC Calculation"].refresh(cleanDraft);
	assert.equal(cleanDraft._buttons["Refresh from Approved Measurements"].group, "Workflow");
	cleanDraft._buttons["Refresh from Approved Measurements"].fn();
	assert.equal(h.confirms.length, 1);
	const refreshCall = h.calls.at(-1);
	assert.equal(refreshCall.method, "construction.api.ipc_api.refresh_draft_ipc");
	assert.deepEqual(Object.assign({}, refreshCall.args), { ipc_name: "IPC-001" });
	assert.equal(cleanDraft._reloaded, 1);
	assert.ok(h.alerts.at(-1).message.includes("100000.00 -> 125000.00"));
	assert.ok(h.alerts.at(-1).message.includes("1 -> 2"));
});

test("PR 1 fail-closed gating hides actions when flag is off, lookup fails, or role mismatches server semantics", () => {
	// Administrator without explicit activator role does NOT show Activate Profile
	const hAdmin = createHarness({ user: "Administrator", roles: ["Administrator"] });
	const frmAdmin = hAdmin.makeFrm("Contract Commercial Profile", {
		name: "CCP-1",
		approval_state: "Draft",
	});
	hAdmin.formHandlers["Contract Commercial Profile"].refresh(frmAdmin);
	assert.equal(frmAdmin._buttons["Activate Profile"], undefined);

	// Flag OFF & Lookup Error hide BOQ Header, List Views, and Refresh Draft IPC actions
	for (const opts of [
		{ enable_ipc_certification: false, roles: ["Contracts Manager", "QS Engineer"] },
		{ flagError: true, roles: ["Contracts Manager", "QS Engineer"] },
	]) {
		const h = createHarness(opts);
		const boqFrm = h.makeFrm("BOQ Header", { name: "BOQ-SA", status: "Locked" });
		h.formHandlers["BOQ Header"].refresh(boqFrm);
		assert.equal(boqFrm._buttons["Create Opening IPC-000"], undefined);
		assert.equal(boqFrm._buttons["Prepare IPC Calculation"], undefined);

		const calcLv = h.makeListview();
		h.listviewSettings["IPC Calculation"].onload(calcLv);
		assert.equal(calcLv._buttons["Create Opening IPC-000"], undefined);
		assert.equal(calcLv._buttons["Prepare IPC Calculation"], undefined);

		const certLv = h.makeListview();
		h.listviewSettings["IPC Contract Certificate"].onload(certLv);
		assert.equal(certLv._buttons["Create Contract Opening Certificate"], undefined);
		assert.equal(certLv._buttons["Prepare Contract Certificate"], undefined);

		const draftCalc = h.makeFrm("IPC Calculation", {
			name: "IPC-001",
			status: "Draft",
			is_opening_baseline: 0,
		});
		h.formHandlers["IPC Calculation"].refresh(draftCalc);
		assert.equal(draftCalc._buttons["Refresh from Approved Measurements"], undefined);
	}
});
