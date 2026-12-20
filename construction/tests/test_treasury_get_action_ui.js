"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const POOL_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_held_fund_pool",
	"contract_held_fund_pool.js"
);
const GUARANTEE_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"contract_bank_guarantee",
	"contract_bank_guarantee.js"
);
const FACILITY_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"bank_credit_facility",
	"bank_credit_facility.js"
);

function loadFormScript(filePath, { formOn } = {}) {
	const handlers = Object.create(null);
	const root = {
		console,
		__: (text) => text,
		frappe: {
			ui: {
				form: {
					on(doctype, config) {
						if (typeof formOn === "function") {
							return formOn(doctype, config, handlers);
						}
						handlers[doctype] = config;
						return undefined;
					},
				},
			},
		},
	};
	root.window = root;
	root.globalThis = root;
	const ctx = vm.createContext(root);
	vm.runInContext(fs.readFileSync(filePath, "utf8"), ctx, { filename: filePath });
	return { root, handlers };
}

function makeFrm(doc) {
	const buttons = [];
	return {
		doc,
		is_new: () => false,
		dirty: () => false,
		add_custom_button(label, callback, group) {
			buttons.push({ label, callback, group });
		},
		reload_doc() {},
		buttons,
	};
}

test("Contract Held-Fund Pool Pool Ledger button calls the GET-only ledger endpoint with type GET", () => {
	const { root, handlers } = loadFormScript(POOL_JS);
	const calls = [];
	root.frappe.call = (opts) => calls.push(opts);
	root.frappe.msgprint = () => {};
	root.frappe.user_roles = [];

	const frm = makeFrm({ name: "CHFP-00002", status: "Active" });
	handlers["Contract Held-Fund Pool"].refresh(frm);

	const ledgerButton = frm.buttons.find((button) => button.label === "Pool Ledger");
	assert.ok(ledgerButton, "Pool Ledger button must be rendered");
	ledgerButton.callback();

	assert.equal(calls.length, 1);
	assert.equal(calls[0].method, "construction.api.held_fund_api.get_held_fund_pool_ledger");
	assert.equal(calls[0].type, "GET");
	assert.equal(calls[0].args.pool_name, "CHFP-00002");
});

test("Contract Bank Guarantee Exposure Disclosure calls the GET-only detail endpoint with type GET", () => {
	const { root, handlers } = loadFormScript(GUARANTEE_JS);
	const calls = [];
	root.frappe.call = (opts) => calls.push(opts);
	root.frappe.user_roles = [];
	root.frappe.boot = { user: { roles: [] } };

	const frm = makeFrm({ name: "CBG-00004", status: "Draft", currency: "EGP" });
	handlers["Contract Bank Guarantee"].refresh(frm);

	const button = frm.buttons.find((entry) => entry.label === "Exposure Disclosure");
	assert.ok(button, "Exposure Disclosure button must be rendered");
	button.callback();

	assert.equal(calls.length, 1);
	assert.equal(calls[0].method, "construction.api.bank_guarantee_api.get_guarantee_detail");
	assert.equal(calls[0].type, "GET");
	assert.equal(calls[0].args.guarantee_name, "CBG-00004");
});

test("Bank Credit Facility Refresh Exposure calls the GET-only capacity endpoint with type GET", () => {
	const { root, handlers } = loadFormScript(FACILITY_JS);
	const calls = [];
	root.frappe.call = (opts) => calls.push(opts);

	const frm = makeFrm({ name: "BCF-00003", status: "Active" });
	handlers["Bank Credit Facility"].refresh(frm);

	const button = frm.buttons.find((entry) => entry.label === "Refresh Exposure");
	assert.ok(button, "Refresh Exposure button must be rendered");
	button.callback();

	assert.equal(calls.length, 1);
	assert.equal(calls[0].method, "construction.api.bank_guarantee_api.get_facility_capacity");
	assert.equal(calls[0].type, "GET");
	assert.equal(calls[0].args.facility_name, "BCF-00003");
});
