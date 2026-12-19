"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SI_JS = path.resolve(__dirname, "..", "public", "js", "ipc_sales_invoice.js");
const WB_JS = path.resolve(__dirname, "..", "public", "js", "ipc_workbench.js");

class FakeElement {
	constructor(tagName, ownerDocument) {
		this.tagName = String(tagName || "div").toUpperCase();
		this.ownerDocument = ownerDocument;
		this.id = "";
		this.className = "";
		this.attributes = {};
		this.children = [];
		this.parentNode = null;
		this.listeners = {};
		this._innerHTML = "";
		this._textContent = "";
		this.shownModal = false;
	}
	set innerHTML(val) {
		this._innerHTML = String(val || "");
	}
	get innerHTML() {
		return this._innerHTML;
	}
	set textContent(val) {
		this._textContent = String(val || "");
	}
	get textContent() {
		return this._textContent;
	}
	setAttribute(k, v) {
		this.attributes[k] = String(v);
	}
	getAttribute(k) {
		return this.attributes[k];
	}
	appendChild(child) {
		child.parentNode = this;
		this.children.push(child);
		return child;
	}
	prepend(child) {
		child.parentNode = this;
		this.children.unshift(child);
		return child;
	}
	remove() {
		if (this.parentNode) {
			this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
			this.parentNode = null;
		}
	}
	addEventListener(type, fn) {
		(this.listeners[type] ||= []).push(fn);
	}
	dispatchEvent(type, ev) {
		for (const fn of this.listeners[type] || []) {
			fn(ev || { target: this });
		}
	}
	querySelector(sel) {
		const cls = sel.startsWith(".") ? sel.slice(1) : null;
		for (const child of this.children) {
			if (cls && child.className.split(/\s+/).includes(cls)) return child;
			const nested = child.querySelector(sel);
			if (nested) return nested;
		}
		return null;
	}
	showModal() {
		this.shownModal = true;
	}
	close() {
		this.shownModal = false;
		this.dispatchEvent("close", { type: "close" });
	}
}

function createFakeDocument() {
	const doc = {
		body: null,
		createElement(tag) {
			return new FakeElement(tag, doc);
		},
		getElementById(id) {
			const stack = [...(doc.body ? doc.body.children : [])];
			while (stack.length) {
				const node = stack.shift();
				if (node.id === id) return node;
				stack.push(...node.children);
			}
			return null;
		},
	};
	doc.body = new FakeElement("body", doc);
	return doc;
}

function loadSalesInvoiceHarness({ callHandler } = {}) {
	const handlers = {};
	const calls = [];
	const alerts = [];
	const msgprints = [];
	const dialogs = [];
	const doc = createFakeDocument();

	class FakeFrappeDialog {
		constructor(cfg) {
			this.cfg = cfg;
			const body = doc.createElement("div");
			this.$wrapper = {
				find: () => [body],
			};
			this.bodyEl = body;
			dialogs.push(this);
		}
		show() {
			this.shown = true;
		}
		hide() {
			this.shown = false;
		}
	}

	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
			Dialog: FakeFrappeDialog,
		},
		call(opts) {
			calls.push(opts);
			if (typeof callHandler === "function") return callHandler(opts);
		},
		show_alert(arg) {
			alerts.push(arg);
		},
		msgprint(msg) {
			msgprints.push(msg);
		},
	};

	const __ = (text, args) => {
		if (!Array.isArray(args)) return text;
		return String(text).replace(/\{(\d+)\}/g, (_m, idx) =>
			args[Number(idx)] !== undefined ? String(args[Number(idx)]) : ""
		);
	};

	const windowObj = {
		document: doc,
		__: __,
		frappe: frappeStub,
		Element: function Element() {},
		HTMLDialogElement: function HTMLDialogElement() {},
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;

	const ctx = vm.createContext(windowObj);
	vm.runInContext(fs.readFileSync(WB_JS, "utf8"), ctx, { filename: WB_JS });
	vm.runInContext(fs.readFileSync(SI_JS, "utf8"), ctx, { filename: SI_JS });

	return {
		si: windowObj.ConstructionIPCSalesInvoice,
		handlers,
		calls,
		alerts,
		msgprints,
		dialogs,
		doc,
	};
}

test("parseScaledDecimal and formatScaledDecimal perform exact BigInt scaled arithmetic", () => {
	const { si } = loadSalesInvoiceHarness();

	const g = si.parseScaledDecimal("47,924.50");
	const d = si.parseScaledDecimal("10041.15");
	assert.equal(si.formatScaledDecimal(g - d, 2), "37883.35");
	assert.equal(si.formatScaledDecimal(si.parseScaledDecimal("-0.05"), 2), "-0.05");
	assert.equal(si.formatScaledDecimal(si.parseScaledDecimal("0"), 2), "0.00");
});

test("computeLiveTieoutBannerState & renderVarianceBannerHtml verify Regime A, Regime B, tolerance, and variances", () => {
	const { si } = loadSalesInvoiceHarness();

	// Regime A walkthrough: 45,625 + 2,281.25 VAT = 47,906.25 gross -> 11,406.25 bridge deductions -> 36,500.00 cash
	const regimeATarget = {
		currency: "EGP",
		rounding_precision: 2,
		rounding_tolerance: "0.01",
		prices_include_vat: 0,
		expected_net_total: "45625.00",
		expected_vat_added: "2281.25",
		expected_grand_total: "47906.25",
		expected_approved_net_payable: "36500.00",
		total_settlement_deductions: "11406.25",
		certificate_route: "/app/ipc-contract-certificate/IPCC-NM-002",
	};
	const regimeADoc = {
		is_ipc_invoice: 1,
		disable_rounded_total: 1,
		net_total: "45625.00",
		total_taxes_and_charges: "2281.25",
		grand_total: "47906.25",
		ipc_summary: [{ ipc_number: "IPCC-002", ipc_contract_certificate: "IPCC-NM-002" }],
	};
	const resA = si.computeLiveTieoutBannerState({ doc: regimeADoc, tieoutTarget: regimeATarget });
	assert.equal(resA.status, "reconciled");
	assert.equal(resA.reconciledCashDue, "36500.00");
	const htmlA = si.renderVarianceBannerHtml(resA, regimeADoc.ipc_summary[0]);
	assert.ok(htmlA.includes('role="status"'));
	assert.ok(htmlA.includes("EGP 47906.25"));
	assert.ok(htmlA.includes("/app/ipc-contract-certificate/IPCC-NM-002"));

	// Regime B walkthrough: 45,625 + 2,299.50 VAT = 47,924.50 gross -> 10,041.15 bridge deductions -> 37,883.35 cash
	const regimeBTarget = {
		currency: "EGP",
		rounding_precision: 2,
		rounding_tolerance: "0.01",
		prices_include_vat: 0,
		expected_net_total: "45625.00",
		expected_vat_added: "2299.50",
		expected_grand_total: "47924.50",
		expected_approved_net_payable: "37883.35",
		total_settlement_deductions: "10041.15",
		certificate_route: "/app/ipc-calculation/IPC-NM-002",
	};
	const regimeBDoc = {
		is_ipc_invoice: 1,
		disable_rounded_total: 1,
		net_total: "45625.00",
		total_taxes_and_charges: "2299.50",
		grand_total: "47924.51", // Within 0.01 tolerance on grand_total & cash due
		ipc_summary: [{ ipc_number: "IPC-002", ipc_calculation: "IPC-NM-002" }],
	};
	const resB = si.computeLiveTieoutBannerState({ doc: regimeBDoc, tieoutTarget: regimeBTarget });
	assert.equal(resB.status, "reconciled");

	// Missing disable_rounded_total or exceeding tolerance triggers red Variance alert
	const badDoc = {
		...regimeBDoc,
		disable_rounded_total: 0,
		grand_total: "47925.00",
		total_taxes_and_charges: "2300.00",
	};
	const resBad = si.computeLiveTieoutBannerState({ doc: badDoc, tieoutTarget: regimeBTarget });
	assert.equal(resBad.status, "variance");
	assert.ok(resBad.reasons.some((r) => r.includes("Disable Rounded Total")));
	assert.ok(resBad.reasons.some((r) => r.includes("Grand Total")));
	assert.ok(resBad.reasons.some((r) => r.includes("Taxes Total")));
	assert.ok(resBad.reasons.some((r) => r.includes("Reconciled Cash Due")));

	const htmlBad = si.renderVarianceBannerHtml(resBad, badDoc.ipc_summary[0]);
	assert.ok(htmlBad.includes('role="alert"'));
	assert.ok(htmlBad.includes("Inspect IPC Evidence"));

	// prices_include_vat = 1 checks Grand Total & Cash Due without enforcing separate VAT row split
	const vatInclTarget = { ...regimeBTarget, prices_include_vat: 1 };
	const vatInclDoc = {
		is_ipc_invoice: 1,
		disable_rounded_total: 1,
		net_total: "47924.50",
		total_taxes_and_charges: "0.00",
		grand_total: "47924.50",
		ipc_summary: [{ ipc_number: "IPC-002", ipc_calculation: "IPC-NM-002" }],
	};
	assert.equal(
		si.computeLiveTieoutBannerState({ doc: vatInclDoc, tieoutTarget: vatInclTarget }).status,
		"reconciled"
	);
});

test("Link Approved IPC picker enforces GET, FD-06 blocking, auto-populate, and DEC-04 guardrails", () => {
	const pickerPayload = {
		summary_row: {
			source_certificate_type: "IPC Calculation",
			ipc_calculation: "IPC-ST-001",
			ipc_number: "IPC-001",
			project: "PROJ-NM",
		},
		expected_net_total: "20000.00",
		expected_vat_added: "1008.00",
		expected_grand_total: "21008.00",
		expected_approved_net_payable: "16606.40",
		total_settlement_deductions: "4401.60",
		currency: "EGP",
		rounding_precision: 2,
		rounding_tolerance: "0.01",
		prices_include_vat: 0,
		certificate_route: "/app/ipc-calculation/IPC-ST-001",
	};

	const { si, handlers, calls, alerts, msgprints, doc } = loadSalesInvoiceHarness({
		callHandler(opts) {
			if (opts.method === "construction.api.ipc_api.get_invoiceable_ipc_certificates") {
				opts.callback({
					message: [
						{
							source_certificate_type: "IPC Calculation",
							name: "IPC-ST-001",
							ipc_number: "IPC-001",
							ipc_period_start: "2026-01-02",
							ipc_period_end: "2026-02-28",
							gross_due_incl_vat: "21008.00",
							approved_net_payable: "16606.40",
							negative_invoicing_blocked: false,
						},
						{
							source_certificate_type: "IPC Calculation",
							name: "IPC-ST-002",
							ipc_number: "IPC-002",
							ipc_period_start: "2026-03-01",
							ipc_period_end: "2026-03-31",
							gross_due_incl_vat: "-5000.00",
							approved_net_payable: "-5000.00",
							negative_invoicing_blocked: true,
							fd06_block_reason: "FD-06 blocked",
						},
					],
				});
			} else if (
				opts.method === "construction.api.ipc_api.get_ipc_invoice_summary_payload"
			) {
				opts.callback({ message: pickerPayload });
			}
		},
	});

	const wrapper = doc.createElement("div");
	const formPage = doc.createElement("div");
	formPage.className = "form-page";
	wrapper.appendChild(formPage);

	const frm = {
		doc: {
			docstatus: 0,
			is_ipc_invoice: 1,
			disable_rounded_total: 0,
			company: "NM Contracting",
			project: "PROJ-NM",
			customer: "NUCA Client",
			currency: "EGP",
			net_total: "20000.00",
			total_taxes_and_charges: "1008.00",
			grand_total: "21008.00",
			items: [
				{
					is_progress_billing: 1,
					boq_header: "BOQ-ST",
					boq_structure: "STR-1",
					boq_item: "ITEM-1",
					boq_item_stage: "STG-1",
				},
			],
			ipc_summary: [],
		},
		layout: { wrapper: [wrapper] },
		dirtyCalls: 0,
		refreshed: [],
		set_value(k, v) {
			this.doc[k] = v;
		},
		clear_table(k) {
			this.doc[k] = [];
		},
		add_child(k, row) {
			(this.doc[k] ||= []).push({ ...row });
		},
		dirty() {
			this.dirtyCalls += 1;
		},
		refresh_field(f) {
			this.refreshed.push(f);
		},
		refresh() {},
	};

	// Missing header fields shows validation prompt before making RPC call
	si.openLinkApprovedIpcPicker({ doc: { docstatus: 0 } });
	assert.equal(msgprints.length, 1);

	si.openLinkApprovedIpcPicker(frm);
	const getCall = calls.find(
		(c) => c.method === "construction.api.ipc_api.get_invoiceable_ipc_certificates"
	);
	assert.equal(getCall.type, "GET");

	const dlg = doc.getElementById("ct-ipc-si-picker-dialog");
	assert.ok(dlg !== null);
	const body = dlg.querySelector(".ct-ipc-dialog-body");
	assert.ok(body.innerHTML.includes("FD-06 Blocked"));
	assert.ok(body.innerHTML.includes('data-cert-name="IPC-ST-001"'));
	assert.ok(body.innerHTML.includes('<th scope="row">'));
	for (const label of [
		"Type",
		"Period",
		"Gross Due incl. VAT",
		"Approved Net Payable",
		"Action",
	]) {
		assert.ok(body.innerHTML.includes(`data-label="${label}"`), `missing data-label ${label}`);
	}

	// Simulate clicking Link Certificate button on IPC-ST-001 -> calls summary GET + populates invoice + clears DEC-04 fields
	const fakeTarget = {
		closest: (sel) => (sel === "button[data-cert-name]" ? fakeTarget : null),
		getAttribute: (name) =>
			name === "data-source-type"
				? "IPC Calculation"
				: name === "data-cert-name"
				? "IPC-ST-001"
				: null,
	};
	body.dispatchEvent("click", { target: fakeTarget });
	assert.equal(frm.doc.disable_rounded_total, 1);
	assert.equal(frm.doc.ipc_summary.length, 1);
	assert.equal(frm.doc.ipc_summary[0].ipc_calculation, "IPC-ST-001");
	assert.equal(frm.doc.items[0].is_progress_billing, 0);
	assert.equal(frm.doc.items[0].boq_header, "");
	assert.equal(frm.doc.items[0].boq_item, "");
	assert.ok(wrapper.querySelector(".ct-ipc-si-banner-host").innerHTML.includes("Reconciled"));

	// Child item BOQ field edit triggers DEC-04 auto-clear + alert
	frm.doc.items[0].boq_item = "ITEM-999";
	frm.doc.items[0].is_progress_billing = 1;
	handlers["Sales Invoice Item"].boq_item(frm);
	assert.equal(frm.doc.items[0].boq_item, "");
	assert.equal(frm.doc.items[0].is_progress_billing, 0);
	assert.ok(alerts.some((a) => String(a.message).includes("DEC-04")));
});

test("ipc_workbench.css pairs row-header, action-button, and dark banner foreground/background colors", () => {
	const cssPath = path.resolve(__dirname, "..", "public", "css", "ipc_workbench.css");
	const css = fs.readFileSync(cssPath, "utf8");

	assert.equal(css.includes("--subtle-bg"), false);
	assert.match(
		css,
		/\.ct-ipc-filter-btn,\s*\.ct-ipc-action-btn\s*\{[^}]*color:\s*var\(--text-color/s
	);
	assert.equal(
		/\.ct-ipc-filter-btn,\s*\.ct-ipc-action-btn\s*\{[^}]*color:\s*inherit/s.test(css),
		false
	);
	assert.match(
		css,
		/\.ct-ipc-table tbody th\[scope="row"\]\s*\{[^}]*color:\s*var\(--text-color/s
	);
	assert.match(
		css,
		/@container\s*\(width\s*<\s*720px\)[\s\S]*\.ct-ipc-table tbody th\[scope="row"\]\s*\{[^}]*color:\s*var\(--text-color/s
	);
	assert.match(
		css,
		/html\.ct-enterprise\[data-theme="dark"\]\s+\.ct-ipc-si-banner\.is-reconciled/
	);
	assert.match(
		css,
		/html\.ct-enterprise\[data-theme="dark"\]\s+\.ct-ipc-si-banner\.is-variance/
	);
});

test("Only drafts request invoiceable IPC data, even when reusing a submitted form", () => {
	const { handlers, calls } = loadSalesInvoiceHarness({ callHandler() {} });
	const frm = {
		doc: {
			docstatus: 1,
			is_ipc_invoice: 1,
			ipc_summary: [{ ipc_calculation: "IPC-001" }],
		},
		add_custom_button() {},
	};
	const refresh = handlers["Sales Invoice"].refresh;
	refresh(frm);
	frm.doc.docstatus = 2;
	refresh(frm);
	assert.equal(calls.length, 0);
	frm.doc.docstatus = 0;
	refresh(frm);
	assert.equal(calls.length, 1);
	assert.equal(calls[0].method, "construction.api.ipc_api.get_ipc_invoice_summary_payload");
});
