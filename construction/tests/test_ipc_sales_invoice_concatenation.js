"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SI_JS = path.resolve(__dirname, "..", "public", "js", "ipc_sales_invoice.js");

test("ipc_sales_invoice.js survives concatenation after a semicolon-less Sales Invoice handler", () => {
	const source = fs.readFileSync(SI_JS, "utf8");
	const registrations = [];
	const root = {
		console,
		__: (text) => text,
		frappe: {
			ui: {
				form: {
					on(doctype, config) {
						registrations.push({ doctype, config });
						// Mirrors frappe.ui.form.on returning undefined: without an ASI guard the
						// concatenated construction IIFE is parsed as a call on this return value.
						return undefined;
					},
				},
			},
		},
	};
	root.window = root;
	root.globalThis = root;
	const ctx = vm.createContext(root);

	// Vendor / app doctype_js may end with `})` and no trailing semicolon. Frappe
	// concatenates all of them into the single `sales_invoice__js` asset.
	const concatenated = `frappe.ui.form.on("Sales Invoice", {})\n${source}`;
	assert.doesNotThrow(() => {
		vm.runInContext(concatenated, ctx, { filename: "sales_invoice__js" });
	});

	assert.equal(registrations.length, 3);
	assert.equal(registrations[0].doctype, "Sales Invoice");
	const constructionSalesInvoice = registrations.find(
		(entry) => entry.doctype === "Sales Invoice" && typeof entry.config.refresh === "function"
	);
	assert.ok(constructionSalesInvoice, "Construction Sales Invoice handler must register");
	assert.equal(typeof constructionSalesInvoice.config.is_ipc_invoice, "function");
	assert.equal(typeof constructionSalesInvoice.config.grand_total, "function");
	assert.ok(registrations.some((entry) => entry.doctype === "Sales Invoice Item"));
	assert.ok(
		root.ConstructionIPCSalesInvoice,
		"Construction Sales Invoice API export must exist"
	);
});
