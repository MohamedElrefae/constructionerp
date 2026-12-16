"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const RELEASE_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_held_fund_release",
	"contract_held_fund_release.js"
);
const GUARANTEE_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_bank_guarantee",
	"contract_bank_guarantee.js"
);

function createHarness(options) {
	const opts = options || {};
	const formHandlers = {};
	const calls = [];
	const alerts = [];
	const msgs = [];
	const confirms = [];
	const dialogs = [];

	const __ = (text, args) => {
		if (!Array.isArray(args)) return text;
		return String(text).replace(/\{(\d+)\}/g, (_m, idx) => String(args[Number(idx)]));
	};

	class FakeDialog {
		constructor(cfg) {
			this.cfg = cfg || {};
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
		__: __,
		session: { user: opts.user || "finance@example.test" },
		user_roles: opts.roles || ["Accountant"],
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
		set_route: () => {},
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
			if (typeof opts.onCall === "function") {
				const resp = opts.onCall(req);
				if (resp && typeof req.callback === "function") {
					req.callback({ message: resp });
				}
				return;
			}
			if (typeof req.callback === "function") {
				req.callback({
					message: {
						guarantee: req.args && req.args.guarantee_name,
						retired_releases: JSON.parse((req.args && req.args.release_names) || "[]"),
						retired_amount: "5000.00",
						reserved_cover_after: "0.00",
					},
				});
			}
		},
	};

	const sandbox = {
		window: null,
		globalThis: null,
		frappe: frappeStub,
		__: __,
		format_currency: (v, c) => `${c || ""} ${v}`,
		console,
	};
	sandbox.window = sandbox;
	sandbox.globalThis = sandbox;
	const ctx = vm.createContext(sandbox);

	vm.runInContext(fs.readFileSync(RELEASE_JS, "utf8"), ctx, { filename: RELEASE_JS });
	vm.runInContext(fs.readFileSync(GUARANTEE_JS, "utf8"), ctx, { filename: GUARANTEE_JS });

	return {
		releaseApi: sandbox.ConstructionHeldFundReleaseFormActions,
		guaranteeApi: sandbox.ConstructionBankGuaranteeFormActions,
		formHandlers,
		calls,
		alerts,
		msgs,
		confirms,
		dialogs,
		frappeStub,
	};
}

function makeForm(doctype, doc, options) {
	const opts = options || {};
	const buttons = {};
	let reloaded = 0;
	return {
		doctype,
		doc,
		is_new: () => Boolean(opts.isNew),
		is_dirty: () => Boolean(opts.isDirty),
		reload_doc: () => {
			reloaded += 1;
		},
		add_custom_button: (label, fn, group) => {
			buttons[label] = { fn, group };
		},
		_buttons: buttons,
		getReloadCount: () => reloaded,
	};
}

function baseEligibleReleaseDoc(overrides) {
	return Object.assign(
		{
			name: "CHFR-00001",
			status: "Settled",
			settlement_state: "Settled",
			lg_cover_reserved: 1,
			lg_cover_retired: 0,
			lg_cover_reserved_amount: 5000,
			retention_guarantee: "CBG-00001",
		},
		overrides || {}
	);
}

test("Contract Held-Fund Release: Retire Settled LG Cover button eligibility & fail-closed flags", () => {
	// Eligible Settled release with Accountant role and flag ON
	const h1 = createHarness({ roles: ["Accountant"], enableIpc: true });
	const frm1 = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc());
	h1.formHandlers["Contract Held-Fund Release"].refresh(frm1);
	assert.equal(frm1._buttons["Retire Settled LG Cover"].group, "Retention LG");

	// Flag OFF -> hidden
	const hOff = createHarness({ roles: ["Accounts Manager"], enableIpc: false });
	const frmOff = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc());
	hOff.formHandlers["Contract Held-Fund Release"].refresh(frmOff);
	assert.equal(frmOff._buttons["Retire Settled LG Cover"], undefined);

	// Flag lookup error -> fail-closed hidden
	const hErr = createHarness({ roles: ["Accounts Manager"], flagError: true });
	const frmErr = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc());
	hErr.formHandlers["Contract Held-Fund Release"].refresh(frmErr);
	assert.equal(frmErr._buttons["Retire Settled LG Cover"], undefined);

	// Non-Finance role (QS Engineer) -> hidden
	const hQs = createHarness({ roles: ["QS Engineer"], enableIpc: true });
	const frmQs = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc());
	hQs.formHandlers["Contract Held-Fund Release"].refresh(frmQs);
	assert.equal(frmQs._buttons["Retire Settled LG Cover"], undefined);

	// Ineligible document states -> hidden even for Accountant with flag ON
	const invalidCases = [
		{ status: "Approved" },
		{ settlement_state: "Not Settled" },
		{ settlement_state: "Reversed" },
		{ lg_cover_reserved: 0 },
		{ lg_cover_retired: 1 },
		{ lg_cover_reserved_amount: 0 },
		{ retention_guarantee: "" },
	];
	for (const patch of invalidCases) {
		const hInv = createHarness({ roles: ["Accountant"], enableIpc: true });
		const frmInv = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc(patch));
		hInv.formHandlers["Contract Held-Fund Release"].refresh(frmInv);
		assert.equal(
			frmInv._buttons["Retire Settled LG Cover"],
			undefined,
			`Expected button hidden for patch ${JSON.stringify(patch)}`
		);
	}
});

test("Contract Held-Fund Release: Dirty guard & retire_settled_retention_cover payload + reload", () => {
	// Dirty form blocks dialog
	const hDirty = createHarness({ roles: ["Accountant"], enableIpc: true });
	const dirtyFrm = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc(), {
		isDirty: true,
	});
	hDirty.formHandlers["Contract Held-Fund Release"].refresh(dirtyFrm);
	dirtyFrm._buttons["Retire Settled LG Cover"].fn();
	assert.equal(hDirty.dialogs.length, 0);
	assert.equal(hDirty.msgs.at(-1).title, "Unsaved Changes");

	// Clean form opens dialog, confirms, calls POST API, reloads doc
	const h = createHarness({ roles: ["Accounts Manager"], enableIpc: true });
	const frm = makeForm("Contract Held-Fund Release", baseEligibleReleaseDoc());
	h.formHandlers["Contract Held-Fund Release"].refresh(frm);
	frm._buttons["Retire Settled LG Cover"].fn();

	const dlg = h.dialogs.at(-1);
	assert.equal(dlg.shown, true);
	assert.equal(dlg.cfg.title, "Retire Settled Retention LG Cover");

	dlg.cfg.primary_action({
		employer_completion_reference: "TOC-2026-01",
		bank_advice_reference: "BANK-RED-09",
		evidence_reference: "/private/files/bank_red_09.pdf",
		retirement_date: "2026-12-16",
		commercial_approver: "comm@example.test",
		reason: "DLP elapsed",
	});

	assert.equal(h.confirms.length, 1);
	const apiCall = h.calls.at(-1);
	assert.equal(
		apiCall.method,
		"construction.api.bank_guarantee_api.retire_settled_retention_cover"
	);
	assert.equal(apiCall.type, "POST");
	assert.deepEqual(Object.assign({}, apiCall.args), {
		guarantee_name: "CBG-00001",
		release_names: JSON.stringify(["CHFR-00001"]),
		employer_completion_reference: "TOC-2026-01",
		bank_advice_reference: "BANK-RED-09",
		evidence_reference: "/private/files/bank_red_09.pdf",
		retirement_date: "2026-12-16",
		commercial_approver: "comm@example.test",
		reason: "DLP elapsed",
	});
	assert.equal(dlg.hidden, true);
	assert.equal(frm.getReloadCount(), 1);
	assert.equal(h.alerts.at(-1).indicator, "green");
});

test("Contract Bank Guarantee: Eligibility, release Link query filter, empty check, deduplication & POST", () => {
	// Only Retention Guarantee with positive reserved_cover_amount + Finance role + flag ON shows button
	const h = createHarness({ roles: ["Accountant"], enableIpc: true });
	const eligibleGuarantee = makeForm("Contract Bank Guarantee", {
		name: "CBG-RET-001",
		status: "Issued",
		lg_type: "Retention Guarantee",
		reserved_cover_amount: 12000,
	});
	h.formHandlers["Contract Bank Guarantee"].refresh(eligibleGuarantee);
	assert.equal(eligibleGuarantee._buttons["Retire Settled LG Cover"].group, "Finance");

	// Non-retention or zero reserved cover or wrong role or flag OFF -> hidden
	const badGuarantees = [
		{
			name: "CBG-APG",
			status: "Issued",
			lg_type: "Advance Payment Guarantee",
			reserved_cover_amount: 12000,
		},
		{
			name: "CBG-PB",
			status: "Issued",
			lg_type: "Performance Bond",
			reserved_cover_amount: 12000,
		},
		{ name: "CBG-BB", status: "Issued", lg_type: "Bid Bond", reserved_cover_amount: 12000 },
		{
			name: "CBG-ZERO",
			status: "Issued",
			lg_type: "Retention Guarantee",
			reserved_cover_amount: 0,
		},
	];
	for (const docData of badGuarantees) {
		const frmBad = makeForm("Contract Bank Guarantee", docData);
		h.formHandlers["Contract Bank Guarantee"].refresh(frmBad);
		assert.equal(frmBad._buttons["Retire Settled LG Cover"], undefined);
	}

	const hWrongRole = createHarness({ roles: ["Contracts Manager"], enableIpc: true });
	const frmRole = makeForm("Contract Bank Guarantee", {
		name: "CBG-RET-001",
		status: "Issued",
		lg_type: "Retention Guarantee",
		reserved_cover_amount: 12000,
	});
	hWrongRole.formHandlers["Contract Bank Guarantee"].refresh(frmRole);
	assert.equal(frmRole._buttons["Retire Settled LG Cover"], undefined);

	const hFlagOff = createHarness({ roles: ["Accounts Manager"], enableIpc: false });
	const frmOff = makeForm("Contract Bank Guarantee", {
		name: "CBG-RET-001",
		status: "Issued",
		lg_type: "Retention Guarantee",
		reserved_cover_amount: 12000,
	});
	hFlagOff.formHandlers["Contract Bank Guarantee"].refresh(frmOff);
	assert.equal(frmOff._buttons["Retire Settled LG Cover"], undefined);

	const hFlagErr = createHarness({ roles: ["Accounts Manager"], flagError: true });
	const frmErr = makeForm("Contract Bank Guarantee", {
		name: "CBG-RET-001",
		status: "Issued",
		lg_type: "Retention Guarantee",
		reserved_cover_amount: 12000,
	});
	hFlagErr.formHandlers["Contract Bank Guarantee"].refresh(frmErr);
	assert.equal(frmErr._buttons["Retire Settled LG Cover"], undefined);

	// Open dialog -> check Table get_query filters -> reject empty releases -> deduplicate & POST
	eligibleGuarantee._buttons["Retire Settled LG Cover"].fn();
	const dlg = h.dialogs.at(-1);
	assert.equal(dlg.shown, true);
	const tableField = dlg.cfg.fields.find((fld) => fld.fieldname === "releases");
	assert.ok(tableField);
	const childLinkField = tableField.fields.find((fld) => fld.fieldname === "held_fund_release");
	assert.deepEqual(Object.assign({}, childLinkField.get_query().filters), {
		retention_guarantee: "CBG-RET-001",
		status: "Settled",
		settlement_state: "Settled",
		lg_cover_reserved: 1,
		lg_cover_retired: 0,
	});

	// Empty releases -> msgprint, no API call
	const callsBeforeEmpty = h.calls.length;
	dlg.cfg.primary_action({
		releases: [],
		employer_completion_reference: "TOC-01",
		bank_advice_reference: "BANK-01",
		evidence_reference: "/files/ev.pdf",
		retirement_date: "2026-12-16",
	});
	assert.equal(h.calls.length, callsBeforeEmpty);
	assert.equal(h.msgs.at(-1).title, "No Releases Selected");

	// Duplicate releases deduplicated and posted cleanly
	dlg.cfg.primary_action({
		releases: [
			{ held_fund_release: "CHFR-00001" },
			{ held_fund_release: "CHFR-00002" },
			{ held_fund_release: "CHFR-00001" },
		],
		employer_completion_reference: "TOC-02",
		bank_advice_reference: "BANK-02",
		evidence_reference: "/private/files/ev_02.pdf",
		retirement_date: "2026-12-16",
		commercial_approver: "",
		reason: "Final handover settled",
	});

	const apiCall = h.calls.at(-1);
	assert.equal(
		apiCall.method,
		"construction.api.bank_guarantee_api.retire_settled_retention_cover"
	);
	assert.deepEqual(Object.assign({}, apiCall.args), {
		guarantee_name: "CBG-RET-001",
		release_names: JSON.stringify(["CHFR-00001", "CHFR-00002"]),
		employer_completion_reference: "TOC-02",
		bank_advice_reference: "BANK-02",
		evidence_reference: "/private/files/ev_02.pdf",
		retirement_date: "2026-12-16",
		commercial_approver: "",
		reason: "Final handover settled",
	});
	assert.equal(dlg.hidden, true);
	assert.equal(eligibleGuarantee.getReloadCount(), 1);
	assert.equal(h.alerts.at(-1).indicator, "green");
});
