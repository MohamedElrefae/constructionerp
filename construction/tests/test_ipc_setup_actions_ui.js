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
const CUTOVER_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_deduction_cutover",
	"contract_deduction_cutover.js"
);
const POOL_LIST_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_held_fund_pool",
	"contract_held_fund_pool_list.js"
);
const POOL_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_held_fund_pool",
	"contract_held_fund_pool.js"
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
			this.values = Object.assign({}, opts.dialogValues || {});
			dialogs.push(this);
		}
		get_value(fieldname) {
			return this.values[fieldname];
		}
		set_value(fieldname, val) {
			this.values[fieldname] = val;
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
		prompt: () => {},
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
					if (typeof req.error === "function") req.error({ exc: "Network error" });
					return;
				}
				if (typeof req.callback === "function") {
					req.callback({
						message: {
							enable_ipc_certification:
								opts.enableIpc !== undefined ? opts.enableIpc : true,
							enable_progress_measurement_ledger: false,
						},
					});
				}
				return;
			}
			const resp = opts.responses && opts.responses[req.method];
			if (resp !== undefined && typeof req.callback === "function") {
				req.callback({ message: resp });
			}
		},
	};

	const windowObj = {
		__: __,
		frappe: frappeStub,
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;
	const ctx = vm.createContext(windowObj);

	for (const file of [PROFILE_JS, CUTOVER_JS, POOL_LIST_JS, POOL_JS]) {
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
			is_new: () => Boolean(ex.is_new),
			is_dirty: () => Boolean(ex.is_dirty),
			reload_doc() {
				this._reloaded += 1;
			},
			add_custom_button: (label, fn, group) => {
				buttons[label] = { fn, group };
			},
		};
	}

	function makeListview() {
		const buttons = {};
		let refreshed = 0;
		return {
			_buttons: buttons,
			getRefreshCount: () => refreshed,
			refresh: () => {
				refreshed += 1;
			},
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

test("Contract Commercial Profile: Clone Deduction Template & Record Deduction Cutover visibility and APIs", () => {
	// 1. Draft manual profile -> Clone Deduction Template & Record Deduction Cutover visible; Assisted actions hidden
	const h = createHarness({
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.ipc_api.clone_deduction_template": { name: "CCP-1" },
			"construction.api.ipc_api.record_deduction_cutover": { name: "CDC-0001" },
		},
	});
	const frmDraft = h.makeFrm("Contract Commercial Profile", {
		name: "CCP-1",
		approval_state: "Draft",
		deduction_calculation_mode: "Manual Verified Summary",
	});
	h.formHandlers["Contract Commercial Profile"].refresh(frmDraft);
	assert.equal(frmDraft._buttons["Clone Deduction Template"].group, "Deductions");
	assert.equal(frmDraft._buttons["Record Deduction Cutover"].group, "Deductions");
	assert.equal(frmDraft._buttons["Attempt Assisted Activation"], undefined);
	assert.equal(frmDraft._buttons["Recover to Manual Mode"], undefined);
	assert.equal(frmDraft._buttons["Create Held-Fund Pools"], undefined);

	// Clone Deduction Template -> confirm + POST + reload
	frmDraft._buttons["Clone Deduction Template"].fn();
	const cloneDlg = h.dialogs.at(-1);
	cloneDlg.cfg.primary_action({ template_name: "TPL-STD-01" });
	assert.equal(h.confirms.length, 1);
	const cloneCall = h.calls.at(-1);
	assert.equal(cloneCall.method, "construction.api.ipc_api.clone_deduction_template");
	assert.deepEqual(Object.assign({}, cloneCall.args), {
		profile_name: "CCP-1",
		template_name: "TPL-STD-01",
	});
	assert.equal(cloneDlg.hidden, true);
	assert.equal(frmDraft._reloaded, 1);

	// Record Deduction Cutover -> invalid JSON rejected without API call
	frmDraft._buttons["Record Deduction Cutover"].fn();
	const cutDlg = h.dialogs.at(-1);
	const beforeInvalid = h.calls.length;
	cutDlg.cfg.primary_action({
		cutover_reference: "CUT-REF-1",
		cutover_date: "2026-12-16",
		source_mode: "Manual",
		openings: "{bad json",
	});
	assert.equal(h.calls.length, beforeInvalid);
	assert.equal(h.msgs.at(-1).title, "Invalid JSON");

	// Record Deduction Cutover -> valid submit posts and routes
	cutDlg.cfg.primary_action({
		cutover_reference: "CUT-REF-1",
		cutover_date: "2026-12-16",
		source_mode: "Legacy Summary",
		legacy_total: 15000,
		openings: JSON.stringify([{ rule_code: "RET-1", opening_cum_amount: "15000" }]),
	});
	const cutCall = h.calls.at(-1);
	assert.equal(cutCall.method, "construction.api.ipc_api.record_deduction_cutover");
	assert.deepEqual(Object.assign({}, cutCall.args), {
		profile_name: "CCP-1",
		cutover_reference: "CUT-REF-1",
		cutover_date: "2026-12-16",
		source_mode: "Legacy Summary",
		legacy_total: "15000",
		openings: JSON.stringify([{ rule_code: "RET-1", opening_cum_amount: "15000" }]),
	});
	assert.deepEqual(Array.from(h.routes.at(-1)), [
		"Form",
		"Contract Deduction Cutover",
		"CDC-0001",
	]);

	// 2. Active Assisted profile -> Clone Deduction Template is hidden, Assisted & Recover & Create Pools (for Accounts Manager) show
	const hAccMgr = createHarness({ roles: ["Accounts Manager"] });
	const frmActiveAssisted = hAccMgr.makeFrm("Contract Commercial Profile", {
		name: "CCP-2",
		approval_state: "Active",
		deduction_calculation_mode: "Policy Assisted",
		deduction_activation_cutover: "CDC-0002",
	});
	hAccMgr.formHandlers["Contract Commercial Profile"].refresh(frmActiveAssisted);
	assert.equal(frmActiveAssisted._buttons["Clone Deduction Template"], undefined);
	assert.equal(frmActiveAssisted._buttons["Attempt Assisted Activation"].group, "Deductions");
	assert.equal(frmActiveAssisted._buttons["Recover to Manual Mode"].group, "Deductions");
	assert.equal(frmActiveAssisted._buttons["Create Held-Fund Pools"].group, "Held Funds");

	// 3. Flag off / error / QS Engineer -> deduction setup buttons hidden
	const hQs = createHarness({ roles: ["QS Engineer"] });
	const frmQs = hQs.makeFrm("Contract Commercial Profile", {
		name: "CCP-3",
		approval_state: "Active",
		deduction_calculation_mode: "Policy Assisted",
		deduction_activation_cutover: "CDC-0002",
	});
	hQs.formHandlers["Contract Commercial Profile"].refresh(frmQs);
	assert.equal(frmQs._buttons["Clone Deduction Template"], undefined);
	assert.equal(frmQs._buttons["Record Deduction Cutover"], undefined);
	assert.equal(frmQs._buttons["Attempt Assisted Activation"], undefined);
	assert.equal(frmQs._buttons["Recover to Manual Mode"], undefined);
	assert.equal(frmQs._buttons["Create Held-Fund Pools"], undefined);
});

test("Contract Commercial Profile: Attempt Assisted Activation parity pass/fail, Recover to Manual, and Create Pools", () => {
	// Parity passed -> green alert + reload
	const hPass = createHarness({
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.ipc_api.attempt_assisted_deduction_activation": {
				activated: true,
				profile: "CCP-ASSIST",
				parity: { passed: true, checked: 2, mismatches: [] },
			},
			"construction.api.ipc_api.recover_to_manual_mode": { name: "CCP-ASSIST" },
		},
	});
	const frmPass = hPass.makeFrm("Contract Commercial Profile", {
		name: "CCP-ASSIST",
		approval_state: "Draft",
		deduction_calculation_mode: "Policy Assisted",
	});
	hPass.formHandlers["Contract Commercial Profile"].refresh(frmPass);
	frmPass._buttons["Attempt Assisted Activation"].fn();
	const actDlg = hPass.dialogs.at(-1);
	const cutField = actDlg.cfg.fields.find((fld) => fld.fieldname === "cutover_name");
	assert.deepEqual(cutField.get_query().filters.commercial_profile, "CCP-ASSIST");
	actDlg.cfg.primary_action({ cutover_name: "CDC-10" });
	assert.equal(
		hPass.calls.at(-1).method,
		"construction.api.ipc_api.attempt_assisted_deduction_activation"
	);
	assert.deepEqual(Object.assign({}, hPass.calls.at(-1).args), {
		profile_name: "CCP-ASSIST",
		cutover_name: "CDC-10",
	});
	assert.equal(hPass.alerts.at(-1).indicator, "green");
	assert.equal(frmPass._reloaded, 1);

	// Recover to Manual Mode
	frmPass._buttons["Recover to Manual Mode"].fn();
	const recDlg = hPass.dialogs.at(-1);
	recDlg.cfg.primary_action({ reason: "Revert to manual summary for contract revision" });
	assert.equal(hPass.calls.at(-1).method, "construction.api.ipc_api.recover_to_manual_mode");
	assert.deepEqual(Object.assign({}, hPass.calls.at(-1).args), {
		profile_name: "CCP-ASSIST",
		reason: "Revert to manual summary for contract revision",
	});
	assert.equal(frmPass._reloaded, 2);

	// Parity failed -> orange alert + reload (not green)
	const hFail = createHarness({
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.ipc_api.attempt_assisted_deduction_activation": {
				activated: false,
				profile: "CCP-ASSIST",
				parity: { passed: false, checked: 1, mismatches: [{ component: "Retention" }] },
			},
		},
	});
	const frmFail = hFail.makeFrm("Contract Commercial Profile", {
		name: "CCP-ASSIST",
		approval_state: "Draft",
		deduction_calculation_mode: "Policy Assisted",
	});
	hFail.formHandlers["Contract Commercial Profile"].refresh(frmFail);
	frmFail._buttons["Attempt Assisted Activation"].fn();
	hFail.dialogs.at(-1).cfg.primary_action({});
	assert.equal(hFail.alerts.at(-1).indicator, "orange");
	assert.equal(frmFail._reloaded, 1);
});

test("Contract Deduction Cutover: Verify Deduction Cutover visibility, SoD notice, dirty guard & API", () => {
	// Draft + Accountant + flag ON -> visible; SoD notice when user == recorded_by
	const h = createHarness({
		user: "acc@example.test",
		roles: ["Accountant"],
		responses: {
			"construction.api.ipc_api.verify_deduction_cutover": {
				name: "CDC-0001",
				status: "Finance Verified",
			},
		},
	});
	const frmDraft = h.makeFrm("Contract Deduction Cutover", {
		name: "CDC-0001",
		status: "Draft",
		recorded_by: "acc@example.test",
	});
	h.formHandlers["Contract Deduction Cutover"].refresh(frmDraft);
	assert.equal(frmDraft._buttons["Verify Deduction Cutover"].group, "Finance");

	frmDraft._buttons["Verify Deduction Cutover"].fn();
	const dlg = h.dialogs.at(-1);
	assert.ok(dlg.cfg.fields[0].options.includes("Segregation of Duties notice"));

	// Invalid shadow JSON rejected
	const callsBeforeBad = h.calls.length;
	dlg.cfg.primary_action({ reference_shadow: "[broken" });
	assert.equal(h.calls.length, callsBeforeBad);
	assert.equal(h.msgs.at(-1).title, "Invalid JSON");

	// Valid verify call
	dlg.cfg.primary_action({
		reference_shadow: JSON.stringify([{ sequence_no: 1, component: "Net" }]),
	});
	assert.equal(h.calls.at(-1).method, "construction.api.ipc_api.verify_deduction_cutover");
	assert.deepEqual(Object.assign({}, h.calls.at(-1).args), {
		cutover_name: "CDC-0001",
		reference_shadow: JSON.stringify([{ sequence_no: 1, component: "Net" }]),
	});
	assert.equal(frmDraft._reloaded, 1);

	// Non-Draft, non-Finance, flag OFF, flag error -> hidden
	const frmVerified = h.makeFrm("Contract Deduction Cutover", {
		name: "CDC-0002",
		status: "Finance Verified",
	});
	h.formHandlers["Contract Deduction Cutover"].refresh(frmVerified);
	assert.equal(frmVerified._buttons["Verify Deduction Cutover"], undefined);

	const hComm = createHarness({ roles: ["Contracts Manager"] });
	const frmComm = hComm.makeFrm("Contract Deduction Cutover", {
		name: "CDC-0001",
		status: "Draft",
	});
	hComm.formHandlers["Contract Deduction Cutover"].refresh(frmComm);
	assert.equal(frmComm._buttons["Verify Deduction Cutover"], undefined);

	const hOff = createHarness({ roles: ["Accounts Manager"], enableIpc: false });
	const frmOff = hOff.makeFrm("Contract Deduction Cutover", {
		name: "CDC-0001",
		status: "Draft",
	});
	hOff.formHandlers["Contract Deduction Cutover"].refresh(frmOff);
	assert.equal(frmOff._buttons["Verify Deduction Cutover"], undefined);

	const hErr = createHarness({ roles: ["Accounts Manager"], flagError: true });
	const frmErr = hErr.makeFrm("Contract Deduction Cutover", {
		name: "CDC-0001",
		status: "Draft",
	});
	hErr.formHandlers["Contract Deduction Cutover"].refresh(frmErr);
	assert.equal(frmErr._buttons["Verify Deduction Cutover"], undefined);
});

test("Contract Held-Fund Pool List & Form: Preserve existing actions, Create Pools & Create Release", () => {
	// 1. List View: Accounts Manager sees Create Held-Fund Pools; Accountant does not; flag OFF hides
	const hList = createHarness({
		roles: ["Accounts Manager"],
		dialogValues: { profile_name: "CCP-2" },
		responses: {
			"construction.api.held_fund_api.create_held_fund_pools": [
				{ name: "CHFP-00001" },
				{ name: "CHFP-00002" },
			],
		},
	});
	const lv = hList.makeListview();
	hList.listviewSettings["Contract Held-Fund Pool"].onload(lv);
	assert.ok(lv._buttons["Create Held-Fund Pools"]);

	lv._buttons["Create Held-Fund Pools"]();
	const listDlg = hList.dialogs.at(-1);
	const cutoverField = listDlg.cfg.fields.find((fld) => fld.fieldname === "cutover_name");
	assert.deepEqual(cutoverField.get_query().filters.commercial_profile, "CCP-2");
	assert.equal(cutoverField.get_query().filters.status, "Applied");

	listDlg.cfg.primary_action({
		profile_name: "CCP-2",
		cutover_name: "CDC-2",
		opening_as_of_date: "2026-12-01",
		openings: JSON.stringify([{ rule_code: "RET-1", opening_booked_balance: "1000" }]),
	});
	assert.equal(
		hList.calls.at(-1).method,
		"construction.api.held_fund_api.create_held_fund_pools"
	);
	assert.deepEqual(Object.assign({}, hList.calls.at(-1).args), {
		profile_name: "CCP-2",
		cutover_name: "CDC-2",
		opening_as_of_date: "2026-12-01",
		openings: JSON.stringify([{ rule_code: "RET-1", opening_booked_balance: "1000" }]),
	});
	assert.equal(lv.getRefreshCount(), 1);
	assert.equal(hList.alerts.at(-1).indicator, "green");

	const hListAcc = createHarness({ roles: ["Accountant"] });
	const lvAcc = hListAcc.makeListview();
	hListAcc.listviewSettings["Contract Held-Fund Pool"].onload(lvAcc);
	assert.equal(lvAcc._buttons["Create Held-Fund Pools"], undefined);

	// 2. Pool Form: preserves existing 3 buttons & adds Create Held-Fund Release only on Active + authorized
	const hPool = createHarness({
		roles: ["Contracts Manager"],
		responses: {
			"construction.api.held_fund_api.create_held_fund_release": { name: "CHFR-00009" },
		},
	});
	const activePool = hPool.makeFrm("Contract Held-Fund Pool", {
		name: "CHFP-00001",
		status: "Active",
		company: "Test Co",
		project: "PROJ-1",
	});
	hPool.formHandlers["Contract Held-Fund Pool"].refresh(activePool);
	assert.ok(activePool._buttons["Reconcile to GL"]);
	assert.ok(activePool._buttons["Pool Ledger"]);
	assert.equal(activePool._buttons["Create Held-Fund Release"].group, "Releases");

	const draftPool = hPool.makeFrm("Contract Held-Fund Pool", {
		name: "CHFP-00002",
		status: "Draft Opening",
		company: "Test Co",
		project: "PROJ-1",
	});
	hPool.formHandlers["Contract Held-Fund Pool"].refresh(draftPool);
	assert.ok(draftPool._buttons["Finance Verify Opening"]);
	assert.equal(draftPool._buttons["Create Held-Fund Release"], undefined);

	// Open release dialog -> validate Retention LG query filter, reject 0 amount, POST valid release
	activePool._buttons["Create Held-Fund Release"].fn();
	const relDlg = hPool.dialogs.at(-1);
	const lgField = relDlg.cfg.fields.find((fld) => fld.fieldname === "retention_guarantee");
	assert.deepEqual(Object.assign({}, lgField.get_query().filters), {
		lg_type: "Retention Guarantee",
		company: "Test Co",
		project: "PROJ-1",
	});

	// Onchange syncs cash_amount / offset_amount automatically for default Cash Release,
	// and switching from Cash Release to Defect Offset resets stale split amounts cleanly
	relDlg.set_value("settlement_path", "Cash Release");
	relDlg.set_value("release_amount", 7500);
	relDlg.cfg.fields.find((fld) => fld.fieldname === "release_amount").onchange();
	assert.equal(relDlg.get_value("cash_amount"), 7500);
	assert.equal(relDlg.get_value("offset_amount"), 0);

	relDlg.set_value("settlement_path", "Defect Offset");
	relDlg.cfg.fields.find((fld) => fld.fieldname === "settlement_path").onchange();
	assert.equal(relDlg.get_value("cash_amount"), 0);
	assert.equal(relDlg.get_value("offset_amount"), 7500);

	// Cash Against Retention LG without retention_guarantee is refused
	const callsBeforeMissingLg = hPool.calls.length;
	relDlg.cfg.primary_action({
		release_reference: "REL-LG-MISS",
		idempotency_key: "IDEM-LG-MISS",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		settlement_path: "Cash Against Retention LG",
		release_amount: 5000,
		cash_amount: 5000,
		offset_amount: 0,
		bank_account: "Bank - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.equal(hPool.calls.length, callsBeforeMissingLg);
	assert.equal(hPool.msgs.at(-1).title, "Retention Guarantee Required");

	// Defect Offset with split mismatch or negative cash is refused
	for (const badSplit of [
		{ cash_amount: 1000, offset_amount: 1000 },
		{ cash_amount: -500, offset_amount: 3500 },
	]) {
		const callsBeforeBadSplit = hPool.calls.length;
		relDlg.cfg.primary_action(
			Object.assign(
				{
					release_reference: "REL-BAD-SPLIT",
					idempotency_key: "IDEM-BAD-SPLIT",
					release_trigger: "Initial Handover",
					tranche_reference: "TR-1",
					settlement_path: "Defect Offset",
					release_amount: 3000,
					offset_expense_account: "Defect Expense - TC",
					eligibility_date: "2026-12-16",
					eligibility_reference: "ELIG-01",
					posting_date: "2026-12-16",
					evidence_reference: "EV-01",
					evidence_date: "2026-12-16",
				},
				badSplit
			)
		);
		assert.equal(hPool.calls.length, callsBeforeBadSplit);
		assert.equal(hPool.msgs.at(-1).title, "Invalid Split Amounts");
	}

	const callsBeforeZero = hPool.calls.length;
	relDlg.cfg.primary_action({
		release_reference: "REL-01",
		idempotency_key: "IDEM-01",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		settlement_path: "Cash Release",
		release_amount: 0,
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.equal(hPool.calls.length, callsBeforeZero);
	assert.equal(hPool.msgs.at(-1).title, "Invalid Release Amount");

	// Default Cash Release without bank_account is refused; with bank_account & omitted cash/offset defaults cleanly
	const callsBeforeMissingBank = hPool.calls.length;
	relDlg.cfg.primary_action({
		release_reference: "REL-CASH-1",
		idempotency_key: "IDEM-CASH-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		settlement_path: "Cash Release",
		release_amount: 5000,
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.equal(hPool.calls.length, callsBeforeMissingBank);
	assert.equal(hPool.msgs.at(-1).title, "Bank Account Required");

	relDlg.cfg.primary_action({
		release_reference: "REL-CASH-1",
		idempotency_key: "IDEM-CASH-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 1,
		settlement_path: "Cash Release",
		release_amount: 5000,
		bank_account: "Bank - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.deepEqual(Object.assign({}, hPool.calls.at(-1).args), {
		pool: "CHFP-00001",
		release_reference: "REL-CASH-1",
		idempotency_key: "IDEM-CASH-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 1,
		settlement_path: "Cash Release",
		release_amount: "5000",
		cash_amount: "5000",
		offset_amount: "0",
		bank_account: "Bank - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
		notes: "",
	});

	// Defect Offset requires offset_expense_account & valid split; supports default offset_amount=release_amount
	const callsBeforeOffsetAcc = hPool.calls.length;
	relDlg.cfg.primary_action({
		release_reference: "REL-OFF-1",
		idempotency_key: "IDEM-OFF-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		settlement_path: "Defect Offset",
		release_amount: 3000,
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.equal(hPool.calls.length, callsBeforeOffsetAcc);
	assert.equal(hPool.msgs.at(-1).title, "Offset Expense Account Required");

	relDlg.cfg.primary_action({
		release_reference: "REL-OFF-1",
		idempotency_key: "IDEM-OFF-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 2,
		settlement_path: "Defect Offset",
		release_amount: 3000,
		offset_expense_account: "Defect Expense - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
	});
	assert.deepEqual(Object.assign({}, hPool.calls.at(-1).args), {
		pool: "CHFP-00001",
		release_reference: "REL-OFF-1",
		idempotency_key: "IDEM-OFF-1",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 2,
		settlement_path: "Defect Offset",
		release_amount: "3000",
		cash_amount: "0",
		offset_amount: "3000",
		offset_expense_account: "Defect Expense - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
		notes: "",
	});

	// Cash Against Retention LG requires bank_account and retention_guarantee
	relDlg.cfg.primary_action({
		release_reference: "REL-01",
		idempotency_key: "IDEM-01",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 1,
		settlement_path: "Cash Against Retention LG",
		release_amount: 5000,
		cash_amount: 5000,
		offset_amount: 0,
		bank_account: "Bank - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
		retention_guarantee: "CBG-RET-1",
	});
	const relCall = hPool.calls.at(-1);
	assert.equal(relCall.method, "construction.api.held_fund_api.create_held_fund_release");
	assert.deepEqual(Object.assign({}, relCall.args), {
		pool: "CHFP-00001",
		release_reference: "REL-01",
		idempotency_key: "IDEM-01",
		release_trigger: "Initial Handover",
		tranche_reference: "TR-1",
		tranche_number: 1,
		settlement_path: "Cash Against Retention LG",
		release_amount: "5000",
		cash_amount: "5000",
		offset_amount: "0",
		bank_account: "Bank - TC",
		eligibility_date: "2026-12-16",
		eligibility_reference: "ELIG-01",
		posting_date: "2026-12-16",
		evidence_reference: "EV-01",
		evidence_date: "2026-12-16",
		retention_guarantee: "CBG-RET-1",
		notes: "",
	});
	assert.deepEqual(Array.from(hPool.routes.at(-1)), [
		"Form",
		"Contract Held-Fund Release",
		"CHFR-00009",
	]);
});

test("PR 3 fail-closed gating hides setup actions when flag is off or lookup errors, and restricts pools to Applied cutovers", () => {
	// Profile form Create Held-Fund Pools filters cutover_name to status: "Applied"
	const hPools = createHarness({
		roles: ["Accounts Manager"],
		responses: {
			"construction.api.held_fund_api.create_held_fund_pools": [{ name: "CHFP-00010" }],
		},
	});
	const frmPools = hPools.makeFrm("Contract Commercial Profile", {
		name: "CCP-2",
		approval_state: "Active",
		deduction_calculation_mode: "Policy Assisted",
		deduction_activation_cutover: "CDC-2",
	});
	hPools.formHandlers["Contract Commercial Profile"].refresh(frmPools);
	frmPools._buttons["Create Held-Fund Pools"].fn();
	const profCutField = hPools.dialogs
		.at(-1)
		.cfg.fields.find((fld) => fld.fieldname === "cutover_name");
	assert.equal(profCutField.get_query().filters.status, "Applied");

	for (const flagOpts of [
		{ enableIpc: false, roles: ["Accounts Manager", "Contracts Manager"] },
		{ flagError: true, roles: ["Accounts Manager", "Contracts Manager"] },
	]) {
		const h = createHarness(flagOpts);
		const profFrm = h.makeFrm("Contract Commercial Profile", {
			name: "CCP-OFF",
			approval_state: "Active",
			deduction_calculation_mode: "Policy Assisted",
			deduction_activation_cutover: "CDC-2",
		});
		h.formHandlers["Contract Commercial Profile"].refresh(profFrm);
		assert.equal(profFrm._buttons["Clone Deduction Template"], undefined);
		assert.equal(profFrm._buttons["Record Deduction Cutover"], undefined);
		assert.equal(profFrm._buttons["Attempt Assisted Activation"], undefined);
		assert.equal(profFrm._buttons["Recover to Manual Mode"], undefined);
		assert.equal(profFrm._buttons["Create Held-Fund Pools"], undefined);

		const lv = h.makeListview();
		h.listviewSettings["Contract Held-Fund Pool"].onload(lv);
		assert.equal(lv._buttons["Create Held-Fund Pools"], undefined);

		const poolFrm = h.makeFrm("Contract Held-Fund Pool", {
			name: "CHFP-00001",
			status: "Active",
		});
		h.formHandlers["Contract Held-Fund Pool"].refresh(poolFrm);
		assert.equal(poolFrm._buttons["Create Held-Fund Release"], undefined);
	}
});
