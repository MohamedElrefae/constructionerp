"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const WORKBENCH_JS = path.resolve(__dirname, "..", "public", "js", "ipc_workbench.js");
const IPC_CALC_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_calculation",
	"ipc_calculation.js"
);
const IPC_CERT_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_contract_certificate",
	"ipc_contract_certificate.js"
);
const IPC_ADJ_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"doctype",
	"ipc_adjustment",
	"ipc_adjustment.js"
);

function decodeHtmlEntities(value) {
	return String(value || "")
		.replace(/&quot;/g, '"')
		.replace(/&#39;/g, "'")
		.replace(/&lt;/g, "<")
		.replace(/&gt;/g, ">")
		.replace(/&amp;/g, "&");
}

function extractInputValue(html, id) {
	const match = String(html || "").match(new RegExp('<input[^>]*id="' + id + '"[^>]*>'));
	if (!match) return "";
	const valueMatch = match[0].match(/value="([^"]*)"/);
	return valueMatch ? decodeHtmlEntities(valueMatch[1]) : "";
}

function extractTextareaValue(html, id) {
	const match = String(html || "").match(
		new RegExp('<textarea[^>]*id="' + id + '"[^>]*>([\\s\\S]*?)</textarea>')
	);
	return match ? decodeHtmlEntities(match[1]) : "";
}

function extractSelectValue(html, id) {
	const match = String(html || "").match(
		new RegExp('<select[^>]*id="' + id + '"[^>]*>([\\s\\S]*?)</select>')
	);
	if (!match) return "";
	const options = [...match[1].matchAll(/<option value="([^"]*)"([^>]*)>/g)];
	const selected = options.find((opt) => /\bselected\b/.test(opt[2])) || options[0];
	return selected ? decodeHtmlEntities(selected[1]) : "";
}

function buildFakeOverrideForm(html, doc) {
	const form = new FakeElement("form", doc);
	form.className = "ct-ipc-override-form";
	const fields = {
		"ct-ov-qty": { value: extractInputValue(html, "ct-ov-qty") },
		"ct-ov-cap": { value: extractInputValue(html, "ct-ov-cap") },
		"ct-ov-val": { value: extractInputValue(html, "ct-ov-val") },
		"ct-ov-evidence": { value: extractInputValue(html, "ct-ov-evidence") },
		"ct-ov-code": { value: extractSelectValue(html, "ct-ov-code") },
		"ct-ov-reason": { value: extractTextareaValue(html, "ct-ov-reason") },
		"ct-ov-neg": { value: extractSelectValue(html, "ct-ov-neg") },
	};
	form._fields = fields;
	form.querySelector = function (sel) {
		if (sel && sel.startsWith("#")) {
			return fields[sel.slice(1)] || null;
		}
		return null;
	};
	return form;
}

function buildFakeSummaryForm(html, doc) {
	const form = new FakeElement("form", doc);
	form.className = "ct-ipc-summary-override-form";
	const rowRegex =
		/<fieldset[^>]*class="ct-ipc-summary-row"[^>]*data-component-type="([^"]*)"[^>]*>([\s\S]*?)<\/fieldset>/g;
	const summaryRows = [];
	for (const match of String(html || "").matchAll(rowRegex)) {
		const componentType = decodeHtmlEntities(match[1]);
		const amountMatch = match[2].match(/<input[^>]*data-field="amount"[^>]*>/);
		const valueMatch = amountMatch ? amountMatch[0].match(/value="([^"]*)"/) : null;
		const amountField = {
			value: valueMatch ? decodeHtmlEntities(valueMatch[1]) : "",
		};
		summaryRows.push({
			componentType,
			amountField,
			getAttribute(name) {
				return name === "data-component-type" ? componentType : null;
			},
			querySelector(sel) {
				return sel && sel.includes('data-field="amount"') ? amountField : null;
			},
		});
	}
	const fields = {
		"ct-sum-reason-code": { value: extractInputValue(html, "ct-sum-reason-code") },
		"ct-sum-reason": { value: extractTextareaValue(html, "ct-sum-reason") },
		"ct-sum-evidence": { value: extractInputValue(html, "ct-sum-evidence") },
	};
	form._summaryRows = summaryRows;
	form._fields = fields;
	form.querySelector = function (sel) {
		if (sel && sel.startsWith("#")) {
			return fields[sel.slice(1)] || null;
		}
		return null;
	};
	form.querySelectorAll = function (sel) {
		return sel === ".ct-ipc-summary-row" ? summaryRows : [];
	};
	return form;
}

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
		this.style = {};
		this.returnValue = "";
		this._innerHTML = "";
		this._textContent = "";
		this.src = "";
		this.title = "";
		this.type = "";
		this.shownModal = false;
	}
	set innerHTML(val) {
		this._innerHTML = String(val || "");
		if (this._innerHTML.includes('class="ct-ipc-pdf-slot"')) {
			const slot = new FakeElement("div", this.ownerDocument);
			slot.className = "ct-ipc-pdf-slot";
			this.appendChild(slot);
		}
		if (this._innerHTML.includes('class="ct-ipc-override-form"')) {
			this.appendChild(buildFakeOverrideForm(this._innerHTML, this.ownerDocument));
		}
		if (this._innerHTML.includes('class="ct-ipc-summary-override-form"')) {
			this.appendChild(buildFakeSummaryForm(this._innerHTML, this.ownerDocument));
		}
	}
	get innerHTML() {
		return this._innerHTML;
	}
	set textContent(val) {
		this._textContent = String(val || "");
		if (this._textContent === "") {
			this.children = [];
		}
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
			if (cls && child.className.split(/\s+/).includes(cls)) {
				return child;
			}
			const nested = child.querySelector(sel);
			if (nested) return nested;
		}
		return null;
	}
	showModal() {
		this.shownModal = true;
		this.attributes.open = "";
	}
	close(val) {
		this.shownModal = false;
		if (val !== undefined) this.returnValue = val;
		this.dispatchEvent("close", { type: "close" });
	}
	getBoundingClientRect() {
		return { left: 100, right: 500, top: 100, bottom: 500 };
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

function loadWorkbenchHarness({ callHandler } = {}) {
	const handlers = {};
	const calls = [];
	const newDocs = [];
	const prints = [];
	const doc = createFakeDocument();

	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
		},
		utils: {
			print(dt, dn, fmt) {
				prints.push({ dt, dn, fmt });
			},
		},
		call(opts) {
			calls.push(opts);
			if (typeof callHandler === "function") return callHandler(opts);
		},
		new_doc(dt, defaults) {
			newDocs.push({ dt, defaults });
		},
		prompt(fields, cb, title, label) {
			calls.push({ prompt: true, fields, cb, title, label });
		},
		msgprint(payload) {
			calls.push({ msgprint: true, payload });
		},
		show_alert() {},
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
	vm.runInContext(fs.readFileSync(WORKBENCH_JS, "utf8"), ctx, { filename: WORKBENCH_JS });
	vm.runInContext(fs.readFileSync(IPC_CALC_JS, "utf8"), ctx, { filename: IPC_CALC_JS });
	vm.runInContext(fs.readFileSync(IPC_CERT_JS, "utf8"), ctx, { filename: IPC_CERT_JS });
	vm.runInContext(fs.readFileSync(IPC_ADJ_JS, "utf8"), ctx, { filename: IPC_ADJ_JS });

	return {
		wb: windowObj.ConstructionIPCWorkbench,
		handlers,
		calls,
		newDocs,
		prints,
		doc,
		frappeStub,
	};
}

function sampleWorkbenchPayload() {
	return {
		header: {
			doctype: "IPC Calculation",
			name: "IPC-BOQ-SA-002",
			certificate_number: "IPC-BOQ-SA-002",
			status: "Commercial Approved",
			invoicing_status: "Pending Invoice",
			owner_ipc_reference: "OWN-002",
			owner_ipc_document: "/private/files/ipc002_signed.pdf",
			owner_ipc_document_hash: "a".repeat(64),
			can_edit_overrides: true,
		},
		kpis: {
			currency: "EGP",
			rounding_precision: 2,
			contract_revised_value: "150000.00",
			cumulative_accepted_measured_value: "65000.00",
			system_calculated_gross: "47625.00",
			owner_certified_gross: "45625.00",
			approved_gross: "45625.00",
			gross_override_variance: "-2000.00",
			expected_invoice_grand_total: "47924.50",
			approved_net_payable: "37883.35",
			total_uncertified_wip_qty: "5.00",
			total_uncertified_wip_value: "6500.00",
			remaining_advance_balance: "7175.00",
			remaining_advance_balance_available: true,
			initial_retention_held: "2281.25",
			initial_retention_held_available: true,
			final_retention_held: "Unavailable (not snapshotted)",
			final_retention_held_available: false,
		},
		items: [
			{
				boq_item: "ITEM-RC-01",
				boq_header: "BOQ-SA",
				boq_structure: "1.1",
				wbs_path_summary: "Zone A / Villa 1",
				accepted_measured_cum_qty: "80",
				prior_certified_cum_qty: "50",
				current_certified_cum_qty: "75",
				uncertified_wip_qty: "5",
				uncertified_wip_value: "6500.00",
				tolerance_reference_qty: "100",
				tolerance_ceiling_qty: "125",
				beyond_tolerance_exposure_qty: "0",
				system_calculated_value: "42250.00",
				owner_certified_value: "32500.00",
				approved_value: "32500.00",
				variance_qty: "-5",
				variance_value: "-9750.00",
				override_reason_code: "COMMITTEE_CAP",
				rate_basis_snapshot: "Two-Band Rate",
				rate_bands: [
					{ from_qty: "0", to_qty: "100", rate: "1300.00" },
					{ from_qty: "100", to_qty: null, rate: "1100.00" },
				],
				has_variance: true,
				has_wip: true,
				is_vo_attention: false,
				is_negative_line: false,
			},
			{
				boq_item: "ITEM-PIPE-02",
				boq_header: "BOQ-TA",
				boq_structure: "2.1",
				wbs_path_summary: "External Mains",
				accepted_measured_cum_qty: "130",
				prior_certified_cum_qty: "100",
				current_certified_cum_qty: "130",
				uncertified_wip_qty: "0",
				uncertified_wip_value: "0.00",
				tolerance_reference_qty: "100",
				tolerance_ceiling_qty: "125",
				beyond_tolerance_exposure_qty: "5",
				system_calculated_value: "13125.00",
				owner_certified_value: "13125.00",
				approved_value: "13125.00",
				variance_qty: "0",
				variance_value: "0.00",
				override_reason_code: "",
				rate_basis_snapshot: "Contract Rate Unchanged",
				rate_bands: [],
				has_variance: false,
				has_wip: false,
				is_vo_attention: true,
				is_negative_line: false,
			},
			{
				boq_item: "ITEM-ADJ-03",
				boq_header: "BOQ-SA",
				boq_structure: "1.2",
				wbs_path_summary: "Backfill Reversal",
				accepted_measured_cum_qty: "18",
				prior_certified_cum_qty: "20",
				current_certified_cum_qty: "18",
				uncertified_wip_qty: "0",
				uncertified_wip_value: "0.00",
				tolerance_reference_qty: "50",
				tolerance_ceiling_qty: "62.5",
				beyond_tolerance_exposure_qty: "0",
				system_calculated_value: "-500.00",
				owner_certified_value: "-500.00",
				approved_value: "-500.00",
				variance_qty: "0",
				variance_value: "0.00",
				negative_classification: "Quantity Movement",
				has_variance: false,
				has_wip: false,
				is_vo_attention: false,
				is_negative_line: true,
			},
		],
		financial_summary: [
			{
				component_type: "Gross Certified Value (Total)",
				direction: "Subtotal",
				system_calculated_amount: "45625.00",
				owner_certified_amount: "45625.00",
				approved_amount: "45625.00",
				variance_amount: "0.00",
				cumulative_previous_amount: "50000.00",
				cumulative_current_amount: "95625.00",
			},
			{
				component_type: "Approved Net Payable",
				direction: "Net Total",
				system_calculated_amount: "37883.35",
				owner_certified_amount: "37883.35",
				approved_amount: "37883.35",
				variance_amount: "0.00",
				cumulative_previous_amount: "40000.00",
				cumulative_current_amount: "77883.35",
			},
		],
		snapshots_by_item: {
			"ITEM-RC-01": [
				{
					boq_item_stage: "STG-1",
					location_ref: "Villa 1",
					cum_accepted_qty: "80",
					percent_retention: "5",
					progress_measurement_ids: ["PM-0001"],
					revision_ids: ["BQR-0001"],
				},
			],
		},
		adjustments: [
			{
				name: "IPCA-BOQ-SA-00001",
				adjustment_type: "Item Qty/Value Correction",
				status: "Approved",
				variance: "-500.00",
			},
		],
		d12_summary: {
			negative_line_count: 1,
			is_negative_net: true,
			fd06_invoicing_blocked: true,
			fd06_block_message: "FD-06 gate active",
			qs_reconciled_by: "qs@test.local",
			commercial_approver: "",
			finance_verified_by: "",
		},
	};
}

test("Workbench filters, badges, KPI cards, and legacy unavailable display render accurately", () => {
	const { wb } = loadWorkbenchHarness();
	const data = sampleWorkbenchPayload();

	const summary = wb.computeWorkbenchBadgeSummary(data);
	assert.deepEqual(JSON.parse(JSON.stringify(summary)), {
		total: 3,
		variance: 1,
		wip: 1,
		voAttention: 1,
		negative: 1,
	});

	assert.equal(wb.filterWorkbenchItems(data.items, { varianceOnly: true }).length, 1);
	assert.equal(wb.filterWorkbenchItems(data.items, { wipOnly: true })[0].boq_item, "ITEM-RC-01");
	assert.equal(
		wb.filterWorkbenchItems(data.items, { voAttentionOnly: true })[0].boq_item,
		"ITEM-PIPE-02"
	);
	assert.equal(
		wb.filterWorkbenchItems(data.items, { negativeOnly: true })[0].boq_item,
		"ITEM-ADJ-03"
	);
	assert.equal(
		wb.filterWorkbenchItems(data.items, { searchText: "backfill" })[0].boq_item,
		"ITEM-ADJ-03"
	);

	const kpiHtml = wb.renderKpiRibbonHtml(data);
	assert.ok(kpiHtml.includes("150,000.00"));
	assert.ok(kpiHtml.includes("45,625.00"));
	assert.ok(kpiHtml.includes("37,883.35"));
	assert.ok(kpiHtml.includes("7,175.00"));
	assert.ok(kpiHtml.includes("Unavailable (not snapshotted)"));

	const finHtml = wb.renderFinancialSummaryHtml(data.financial_summary, "EGP", 2);
	assert.ok(finHtml.includes("Gross Certified Value (Total)"));
	assert.ok(finHtml.includes("95,625.00"));
});

test("Workbench deduction schedule renders governed rule lines and edit affordance", () => {
	const { wb } = loadWorkbenchHarness();
	const data = {
		header: { can_edit_deductions: true, currency: "EGP" },
		kpis: { currency: "EGP", rounding_precision: 2 },
		deduction_mode: "Policy Assisted",
		deduction_schedule_hash: "abcdef0123456789abcdef",
		taxable_base_period_snapshot: "115000.00",
		taxable_base_period_effective_snapshot: "105000.00",
		deduction_rules: [
			{
				rule_code: "10",
				summary_bucket: "Stockpiled Materials (Net)",
				calculation_method: "Cumulative-to-Date Delta",
				formula_mode: "Manual Verified",
				override_policy: "Policy Assisted",
			},
		],
		deduction_lines: [
			{
				rule_code: "10",
				summary_bucket: "Stockpiled Materials (Net)",
				basis_amount_used: "10000.00",
				applied_rate_or_fixed: "Manual",
				prior_approved_cum_amount: "0.00",
				system_cum_amount: "10000.00",
				owner_cum_amount: "10000.00",
				approved_cum_amount: "10000.00",
				period_approved_amount: "10000.00",
				variance_amount: "0.00",
				variance_reason_code: "",
				variance_reason: "",
				supporting_evidence: "",
			},
		],
		negative_supply: { route: "None", carry: "", applied_amount: "0", pending_amount: "0" },
	};
	const html = wb.renderDeductionScheduleHtml(data);
	assert.ok(html.includes("Contract Deduction Schedule (3B)"));
	assert.ok(html.includes("Policy Assisted"));
	assert.ok(html.includes("Stockpiled Materials (Net)"));
	assert.ok(html.includes("10,000.00"));
	assert.ok(html.includes('data-action="edit-deductions"'));
	assert.equal(typeof wb.openDeductionModal, "function");

	const readOnly = wb.renderDeductionScheduleHtml({
		...data,
		header: { can_edit_deductions: false, currency: "EGP" },
	});
	assert.ok(!readOnly.includes('data-action="edit-deductions"'));

	const manual = wb.renderDeductionScheduleHtml({
		...data,
		header: { can_edit_deductions: false, currency: "EGP" },
		deduction_lines: [],
		deduction_mode: "Manual Verified Summary",
	});
	assert.ok(manual.includes("manual verified summary"));
	assert.ok(!manual.includes("edit-deductions"));
});

test("Workbench items table, rate bands, evidence drawer, PDF iframe safety, and D12 panel", () => {
	const { wb, doc } = loadWorkbenchHarness();
	const data = sampleWorkbenchPayload();

	const tableHtml = wb.renderItemsTableHtml(data.items, {
		currency: "EGP",
		precision: 2,
		canEditOverrides: true,
	});
	assert.ok(tableHtml.includes('role="region"'));
	assert.ok(tableHtml.includes('tabindex="0"'));
	assert.ok(tableHtml.includes("<caption"));
	assert.ok(tableHtml.includes('<th scope="col">'));
	assert.ok(tableHtml.includes('<th scope="row">'));
	assert.ok(tableHtml.includes('data-label="Uncertified WIP"'));
	assert.ok(tableHtml.includes("VO Attention Required"));
	assert.ok(tableHtml.includes('data-action="edit-override"'));

	const bandHtml = wb.renderRateBandsContent(data.items[0]);
	assert.ok(bandHtml.includes("Two-Band Rate"));
	assert.ok(bandHtml.includes("1300.00"));
	assert.ok(bandHtml.includes("1100.00"));

	const evHtml = wb.renderEvidenceDrawerContent(
		data.items[0],
		data.snapshots_by_item["ITEM-RC-01"],
		data.header
	);
	assert.ok(evHtml.includes("/app/progress-measurement/PM-0001"));
	assert.ok(evHtml.includes("/app/boq-quantity-revision/BQR-0001"));
	assert.ok(evHtml.includes("a".repeat(64)));

	// Safe same-origin PDF iframe allowed; unsafe external / javascript URLs blocked
	assert.equal(wb.isSafeSameOriginUrl("/private/files/ipc002_signed.pdf"), true);
	assert.equal(wb.isSafeSameOriginUrl("/files/public.pdf"), true);
	assert.equal(wb.isSafeSameOriginUrl("https://evil.example/a.pdf"), false);
	assert.equal(wb.isSafeSameOriginUrl("javascript:alert(1)"), false);

	const box = doc.createElement("div");
	box.innerHTML = '<div class="ct-ipc-pdf-slot"></div>';
	wb.attachPdfIframeSafe(box, "/private/files/ipc002_signed.pdf", "Signed Owner PDF");
	const slot = box.querySelector(".ct-ipc-pdf-slot");
	assert.equal(slot.children.length, 1);
	assert.equal(slot.children[0].tagName, "IFRAME");
	assert.equal(slot.children[0].src, "/private/files/ipc002_signed.pdf");
	assert.equal(slot.children[0].title, "Signed Owner PDF");

	wb.attachPdfIframeSafe(box, "https://evil.example/bad.pdf", "Blocked");
	assert.equal(slot.children.length, 1);

	const d12Html = wb.renderD12StatusPanelHtml({
		...data,
		header: { ...data.header, status: "Pending Reconciliation" },
	});
	assert.ok(d12Html.includes("FD-06 gate active"));
	assert.ok(d12Html.includes('data-role-type="QS"'));
	assert.ok(d12Html.includes("/app/ipc-adjustment/IPCA-BOQ-SA-00001"));
});

test("XSS sanitization and native dialog lifecycle enforce fail-closed security", () => {
	const { wb, doc } = loadWorkbenchHarness();

	assert.equal(
		wb.escapeHtml('<script>"x"</script>'),
		"&lt;script&gt;&quot;x&quot;&lt;/script&gt;"
	);
	const dirty =
		'<div onclick="steal()">Safe</div><script>alert(1)</script><iframe src="x"></iframe><a href="javascript:alert(2)">Link</a><img src=x onerror=alert(3)>';
	const cleaned = wb.sanitizeUntrustedHtml(dirty);
	assert.ok(!cleaned.includes("<script"));
	assert.ok(!cleaned.includes("<iframe"));
	assert.ok(!cleaned.includes("onerror="));
	assert.ok(!cleaned.includes("onclick="));
	assert.ok(!cleaned.includes("javascript:"));

	const host = doc.createElement("div");
	wb.safeSetHtml(host, dirty);
	assert.ok(!host.innerHTML.includes("<script"));

	let closedReturn = null;
	const dlg = wb.openNativeDialog({
		id: "test-wb-dialog",
		title: "Rate Band Detail",
		bodyHtml: "<p>Verified</p>",
		allowBackdropClose: true,
		onClose: (rv) => {
			closedReturn = rv;
		},
	});
	assert.equal(dlg.shownModal, true);
	assert.equal(dlg.getAttribute("closedby"), "any");
	assert.equal(dlg.getAttribute("aria-labelledby"), "test-wb-dialog-title");
	assert.ok(doc.getElementById("test-wb-dialog") !== null);

	dlg.close("done");
	assert.equal(closedReturn, "done");
	assert.equal(doc.getElementById("test-wb-dialog"), null);
});

test("IPC Calculation, IPC Contract Certificate, and IPC Adjustment form scripts register cleanly", () => {
	const { handlers, calls, newDocs, prints, doc } = loadWorkbenchHarness();

	const makeFrm = (doctype, docData) => {
		const buttons = {};
		const wrapper = doc.createElement("div");
		const formPage = doc.createElement("div");
		formPage.className = "form-page";
		wrapper.appendChild(formPage);
		return {
			doctype,
			doc: docData,
			$wrapper: [wrapper],
			dfProps: [],
			readOnly: false,
			headline: null,
			reloaded: false,
			is_new: () => !docData.name,
			add_custom_button: (label, fn) => {
				buttons[label] = fn;
			},
			set_df_property: (fn, p, v) => {
				wrapper.attributes[`${fn}:${p}`] = String(v);
			},
			set_value: (fn, v) => {
				docData[fn] = v;
			},
			set_read_only: () => {
				wrapper.attributes.readOnly = "1";
			},
			reload_doc: () => {},
			dashboard: {
				set_headline: (msg, color) => {
					wrapper.attributes.headline = `${color}:${msg}`;
				},
			},
			_buttons: buttons,
			_wrapper: wrapper,
		};
	};

	const certFrm = makeFrm("IPC Contract Certificate", {
		name: "IPCC-001",
		status: "Commercial Approved",
		is_opening_baseline: 0,
		owner_ipc_document: "/private/files/cert.pdf",
		lead_boq_header: "BOQ-SA",
		project: "PROJ-NM",
		company: "NM Contracting",
		customer: "NUCA Client",
		currency: "EGP",
		contract_reference: "CTR-NM",
	});
	handlers["IPC Contract Certificate"].refresh(certFrm);
	assert.ok(typeof certFrm._buttons["Refresh Workbench"] === "function");
	assert.ok(typeof certFrm._buttons["Print Bilingual Certificate"] === "function");
	assert.ok(typeof certFrm._buttons["Preview Owner Signed PDF"] === "function");
	assert.ok(typeof certFrm._buttons["Create IPC Adjustment"] === "function");

	certFrm._buttons["Print Bilingual Certificate"]();
	assert.equal(prints[0].fmt, "Construction Bilingual IPC Contract Certificate");
	certFrm._buttons["Create IPC Adjustment"]();
	assert.equal(newDocs[0].dt, "IPC Adjustment");
	assert.equal(newDocs[0].defaults.original_contract_certificate, "IPCC-001");
	assert.equal(newDocs[0].defaults.boq_header, "BOQ-SA");
	assert.equal(newDocs[0].defaults.project, "PROJ-NM");
	assert.equal(newDocs[0].defaults.company, "NM Contracting");
	assert.equal(newDocs[0].defaults.customer, "NUCA Client");
	assert.equal(newDocs[0].defaults.currency, "EGP");
	assert.equal(newDocs[0].defaults.contract_reference, "CTR-NM");

	const standaloneCalcFrm = makeFrm("IPC Calculation", {
		name: "IPC-SA-001",
		status: "Commercial Approved",
		is_opening_baseline: 0,
		boq_header: "BOQ-SA",
		project: "PROJ-NM",
		company: "NM Contracting",
		customer: "NUCA Client",
		currency: "EGP",
		contract_reference: "CTR-NM",
	});
	handlers["IPC Calculation"].refresh(standaloneCalcFrm);
	standaloneCalcFrm._buttons["Create IPC Adjustment"]();
	assert.equal(newDocs[1].dt, "IPC Adjustment");
	assert.equal(newDocs[1].defaults.original_ipc_calculation, "IPC-SA-001");
	assert.equal(newDocs[1].defaults.boq_header, "BOQ-SA");
	assert.equal(newDocs[1].defaults.project, "PROJ-NM");
	assert.equal(newDocs[1].defaults.company, "NM Contracting");
	assert.equal(newDocs[1].defaults.customer, "NUCA Client");
	assert.equal(newDocs[1].defaults.currency, "EGP");
	assert.equal(newDocs[1].defaults.contract_reference, "CTR-NM");

	// Contract-bound IPC Calculation cannot create standalone adjustment button
	const memberCalcFrm = makeFrm("IPC Calculation", {
		name: "IPC-SA-001",
		status: "Commercial Approved",
		is_opening_baseline: 0,
		contract_certificate: "IPCC-001",
	});
	handlers["IPC Calculation"].refresh(memberCalcFrm);
	assert.equal(memberCalcFrm._buttons["Create IPC Adjustment"], undefined);

	// IPC Adjustment script enforces terminal read-only, FD-06 notice, and action buttons
	const adjDraftFrm = makeFrm("IPC Adjustment", {
		name: "IPCA-BOQ-SA-00001",
		status: "Pending Finance Review",
		source_certificate_type: "IPC Calculation",
		financial_effect: "Issue Supplementary/Credit Invoice",
		variance: "-500.00",
		finance_verified_by: "",
	});
	handlers["IPC Adjustment"].refresh(adjDraftFrm);
	assert.ok(adjDraftFrm._wrapper.attributes["original_contract_certificate:hidden"] === "1");
	assert.ok(String(adjDraftFrm._wrapper.attributes.headline).includes("FD-06 notice"));
	adjDraftFrm._buttons["Verify Finance"]();
	assert.ok(
		calls.some((c) => c.method === "construction.api.ipc_api.verify_ipc_adjustment_finance")
	);

	const adjReverifyFrm = makeFrm("IPC Adjustment", {
		name: "IPCA-BOQ-SA-00003",
		status: "Pending Finance Review",
		source_certificate_type: "IPC Calculation",
		finance_verified_by: "finance@example.com",
		adjusted_net_payable: "800",
		adjusted_net_payable_is_manual: 0,
	});
	handlers["IPC Adjustment"].refresh(adjReverifyFrm);
	assert.ok(typeof adjReverifyFrm._buttons["Verify Finance"] === "function");
	handlers["IPC Adjustment"].adjusted_net_payable(adjReverifyFrm);
	assert.equal(adjReverifyFrm.doc.adjusted_net_payable_is_manual, 1);
	adjReverifyFrm.doc.adjusted_net_payable = "";
	handlers["IPC Adjustment"].adjusted_net_payable(adjReverifyFrm);
	assert.equal(adjReverifyFrm.doc.adjusted_net_payable_is_manual, 0);

	// New draft: entering EGP 800 checks Manual; unchecking Manual clears EGP 800
	const adjNewDraftFrm = makeFrm("IPC Adjustment", {
		status: "Draft",
		source_certificate_type: "IPC Calculation",
		adjusted_net_payable: "",
		adjusted_net_payable_is_manual: 0,
	});
	adjNewDraftFrm.doc.adjusted_net_payable = "800";
	handlers["IPC Adjustment"].adjusted_net_payable(adjNewDraftFrm);
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable_is_manual, 1);
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable, "800");
	adjNewDraftFrm.doc.adjusted_net_payable_is_manual = 0;
	handlers["IPC Adjustment"].adjusted_net_payable_is_manual(adjNewDraftFrm);
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable, "");
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable_is_manual, 0);
	adjNewDraftFrm.doc.adjusted_net_payable = "800";
	handlers["IPC Adjustment"].adjusted_net_payable(adjNewDraftFrm);
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable, "800");
	assert.equal(adjNewDraftFrm.doc.adjusted_net_payable_is_manual, 1);

	const adjApprovedFrm = makeFrm("IPC Adjustment", {
		name: "IPCA-BOQ-SA-00002",
		status: "Approved",
		source_certificate_type: "IPC Contract Certificate",
	});
	handlers["IPC Adjustment"].refresh(adjApprovedFrm);
	assert.equal(adjApprovedFrm._wrapper.attributes.readOnly, "1");
	assert.equal(adjApprovedFrm._buttons["Approve Adjustment"], undefined);
});

test("Desk Workflow transition buttons dispatch exact IPC Calculation & Contract Certificate APIs", () => {
	const { handlers, calls, doc } = loadWorkbenchHarness();
	const makeWfFrm = (doctype, docData) => {
		const buttons = {};
		const wrapper = new FakeElement("div", doc);
		return {
			doctype,
			doc: docData,
			is_new: () => false,
			layout: { wrapper: [wrapper] },
			add_custom_button: (label, fn, group) => {
				buttons[label] = { fn, group };
			},
			set_read_only: () => {},
			reload_doc: () => {},
			_buttons: buttons,
		};
	};

	// 1. Opening Baseline IPC-000: Verify Finance -> Opening Locked
	const openUnverifiedCalc = makeWfFrm("IPC Calculation", {
		name: "IPC-SA-000",
		status: "Draft",
		is_opening_baseline: 1,
		finance_verified_by: "",
	});
	handlers["IPC Calculation"].refresh(openUnverifiedCalc);
	assert.equal(openUnverifiedCalc._buttons["Verify Finance"].group, "Workflow");
	assert.equal(openUnverifiedCalc._buttons["Opening Locked"], undefined);
	openUnverifiedCalc._buttons["Verify Finance"].fn();
	assert.deepEqual(Object.assign({}, calls.at(-1).args), { ipc_name: "IPC-SA-000" });
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.verify_opening_baseline_finance");

	const openVerifiedCert = makeWfFrm("IPC Contract Certificate", {
		name: "IPCC-000",
		status: "Draft",
		is_opening_baseline: 1,
		finance_verified_by: "fin@example.com",
	});
	handlers["IPC Contract Certificate"].refresh(openVerifiedCert);
	assert.equal(openVerifiedCert._buttons["Opening Locked"].group, "Workflow");
	openVerifiedCert._buttons["Opening Locked"].fn();
	assert.deepEqual(Object.assign({}, calls.at(-1).args), { cert_name: "IPCC-000" });
	assert.equal(
		calls.at(-1).method,
		"construction.api.ipc_api.lock_contract_opening_certificate"
	);

	// 2. Regular Draft & Returned -> Submitted for Certification
	const draftCalc = makeWfFrm("IPC Calculation", {
		name: "IPC-SA-001",
		status: "Draft",
		is_opening_baseline: 0,
	});
	handlers["IPC Calculation"].refresh(draftCalc);
	assert.equal(draftCalc._buttons["Submitted for Certification"].group, "Workflow");
	draftCalc._buttons["Submitted for Certification"].fn();
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.submit_ipc_for_certification");

	const returnedCert = makeWfFrm("IPC Contract Certificate", {
		name: "IPCC-001",
		status: "Returned",
		is_opening_baseline: 0,
	});
	handlers["IPC Contract Certificate"].refresh(returnedCert);
	returnedCert._buttons["Submitted for Certification"].fn();
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.submit_contract_certificate");
	assert.deepEqual(Object.assign({}, calls.at(-1).args), { cert_name: "IPCC-001" });

	// 3. Submitted for Certification -> Owner Signed IPC Document & Returned
	const submittedCalc = makeWfFrm("IPC Calculation", {
		name: "IPC-SA-001",
		status: "Submitted for Certification",
		is_opening_baseline: 0,
	});
	handlers["IPC Calculation"].refresh(submittedCalc);
	submittedCalc._buttons["Owner Signed IPC Document"].fn();
	const certPrompt = calls.at(-1);
	assert.equal(certPrompt.prompt, true);
	certPrompt.cb({
		owner_ipc_reference: "OWN-001",
		consultant_certified_date: "2026-12-07",
		owner_ipc_document: "/private/files/own_001.pdf",
	});
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.record_consultant_certification");
	assert.deepEqual(Object.assign({}, calls.at(-1).args), {
		ipc_name: "IPC-SA-001",
		certification_basis: "",
		owner_ipc_reference: "OWN-001",
		consultant_certified_date: "2026-12-07",
		owner_ipc_document: "/private/files/own_001.pdf",
		external_certifier_name: "",
		external_certifier_role: "",
		external_certification_channel: "",
	});

	submittedCalc._buttons["Returned"].fn();
	const retPrompt = calls.at(-1);
	assert.equal(retPrompt.prompt, true);
	retPrompt.cb({ reason: "Fix qty" });
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.return_ipc_to_draft");
	assert.deepEqual(Object.assign({}, calls.at(-1).args), {
		ipc_name: "IPC-SA-001",
		reason: "Fix qty",
	});

	// 4. Consultant Signed — Pending Commercial Approval (Contract Certificate)
	const signedCert = makeWfFrm("IPC Contract Certificate", {
		name: "IPCC-002",
		status: "Consultant Signed — Pending Commercial Approval",
		is_opening_baseline: 0,
	});
	handlers["IPC Contract Certificate"].refresh(signedCert);
	signedCert._buttons["Owner Signed IPC Document"].fn();
	calls.at(-1).cb({
		owner_ipc_reference: "",
		consultant_certified_date: "",
		owner_ipc_document: "",
	});
	assert.equal(
		calls.at(-1).method,
		"construction.api.ipc_api.record_contract_consultant_certification"
	);
	signedCert._buttons["Commercial Approved"].fn();
	assert.equal(
		calls.at(-1).method,
		"construction.api.ipc_api.approve_contract_certificate_commercial"
	);
	signedCert._buttons["Reject"].fn();
	calls.at(-1).cb({ reason: "Duplicate filing" });
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.reject_contract_certificate");
	assert.deepEqual(Object.assign({}, calls.at(-1).args), {
		cert_name: "IPCC-002",
		reason: "Duplicate filing",
	});

	// 5. Pending Reconciliation -> Commercial Approved & Reject
	const reconCalc = makeWfFrm("IPC Calculation", {
		name: "IPC-SA-003",
		status: "Pending Reconciliation",
		is_opening_baseline: 0,
	});
	handlers["IPC Calculation"].refresh(reconCalc);
	reconCalc._buttons["Commercial Approved"].fn();
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.approve_ipc_commercial");
	reconCalc._buttons["Reject"].fn();
	calls.at(-1).cb({ reason: "Disputed" });
	assert.equal(calls.at(-1).method, "construction.api.ipc_api.reject_ipc_calculation");

	// 6. Terminal states and contract-bound members register zero workflow buttons
	for (const st of ["Commercial Approved", "Opening Locked", "Rejected", "Superseded"]) {
		const termFrm = makeWfFrm("IPC Calculation", {
			name: "IPC-TERM",
			status: st,
			is_opening_baseline: st === "Opening Locked" ? 1 : 0,
		});
		handlers["IPC Calculation"].refresh(termFrm);
		assert.equal(
			Object.values(termFrm._buttons).filter((b) => b.group === "Workflow").length,
			0
		);
	}
	const memberFrm = makeWfFrm("IPC Calculation", {
		name: "IPC-MEM",
		status: "Draft",
		is_opening_baseline: 0,
		contract_certificate: "IPCC-001",
	});
	handlers["IPC Calculation"].refresh(memberFrm);
	assert.equal(
		Object.values(memberFrm._buttons).filter((b) => b.group === "Workflow").length,
		0
	);
});

test("PR #15 Opening External Reconciliation callout renders safely and guards dirty IPC-000 transitions", () => {
	const { wb, handlers, calls, doc } = loadWorkbenchHarness();
	const payload = sampleWorkbenchPayload();
	payload.header.doctype = "IPC Calculation";
	payload.header.name = "IPC-SA-000";

	// 1. Opening IPC Calculation with positive totals & valid ref + safe PDF evidence
	const openHtml = wb.renderOpeningExternalReconciliationHtml(
		{
			doctype: "IPC Calculation",
			is_opening_baseline: 1,
			status: "Draft",
			currency: "EGP",
			opening_external_invoiced_total: 100000,
			opening_external_collected_total: 75000,
			opening_external_ar_balance: 25000,
			opening_external_reconciliation_ref: "EXT-REC-001",
			opening_external_reconciliation_evidence: "/private/files/ext_rec_001.pdf",
		},
		"EGP",
		2,
		"IPC Calculation"
	);
	assert.ok(openHtml.includes("Opening External Reconciliation (IPC-000)"));
	assert.ok(openHtml.includes("EGP 100,000.00"));
	assert.ok(openHtml.includes("EGP 75,000.00"));
	assert.ok(openHtml.includes("EGP 25,000.00"));
	assert.ok(openHtml.includes("EXT-REC-001"));
	assert.ok(openHtml.includes('href="/private/files/ext_rec_001.pdf"'));

	// 2. Positive totals without ref triggers pre-lock warning badge & warning card
	const missingRefHtml = wb.renderOpeningExternalReconciliationHtml(
		{
			doctype: "IPC Calculation",
			is_opening_baseline: 1,
			status: "Draft",
			opening_external_invoiced_total: 50000,
			opening_external_collected_total: 0,
			opening_external_ar_balance: 50000,
			opening_external_reconciliation_ref: "",
			opening_external_reconciliation_evidence: "",
		},
		"EGP",
		2,
		"IPC Calculation"
	);
	assert.ok(
		missingRefHtml.includes(
			"Opening external reconciliation reference is required before locking IPC-000."
		)
	);
	assert.ok(missingRefHtml.includes('data-tone="warning"'));

	// 3. XSS & javascript: URL defense
	const xssHtml = wb.renderOpeningExternalReconciliationHtml(
		{
			doctype: "IPC Calculation",
			is_opening_baseline: 1,
			status: "Opening Locked",
			opening_external_invoiced_total: 10,
			opening_external_collected_total: 5,
			opening_external_ar_balance: 5,
			opening_external_reconciliation_ref: "<script>alert(1)</script>",
			opening_external_reconciliation_evidence: "javascript:alert(2)",
		},
		"EGP",
		2,
		"IPC Calculation"
	);
	assert.ok(!xssHtml.includes("<script>"));
	assert.ok(xssHtml.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
	assert.ok(!xssHtml.includes('href="javascript:'));
	assert.ok(xssHtml.includes("Opening external reconciliation is locked with IPC-000."));

	// 4. Hidden on regular IPC Calculation and on IPC Contract Certificate (even if opening=1)
	assert.equal(
		wb.renderOpeningExternalReconciliationHtml(
			{ doctype: "IPC Calculation", is_opening_baseline: 0 },
			"EGP",
			2,
			"IPC Calculation"
		),
		""
	);
	assert.equal(
		wb.renderOpeningExternalReconciliationHtml(
			{ doctype: "IPC Contract Certificate", is_opening_baseline: 1 },
			"EGP",
			2,
			"IPC Contract Certificate"
		),
		""
	);

	// 5. renderWorkbenchShellHtml includes Opening External Reconciliation when docContext provided
	const shellHtml = wb.renderWorkbenchShellHtml(
		payload,
		{},
		{
			doctype: "IPC Calculation",
			is_opening_baseline: 1,
			status: "Draft",
			opening_external_invoiced_total: 1000,
			opening_external_collected_total: 400,
			opening_external_ar_balance: 600,
			opening_external_reconciliation_ref: "REC-SHELL",
		}
	);
	assert.ok(shellHtml.includes("REC-SHELL"));

	// 6. Dirty IPC-000 blocks Verify Finance and Opening Locked calls
	const makeDirtyOpening = (verifiedBy) => {
		const buttons = {};
		const wrapper = new FakeElement("div", doc);
		return {
			doctype: "IPC Calculation",
			doc: {
				name: "IPC-SA-000",
				status: "Draft",
				is_opening_baseline: 1,
				finance_verified_by: verifiedBy,
			},
			is_new: () => false,
			is_dirty: () => true,
			layout: { wrapper: [wrapper] },
			add_custom_button: (label, fn, group) => {
				buttons[label] = { fn, group };
			},
			set_read_only: () => {},
			reload_doc: () => {},
			_buttons: buttons,
		};
	};

	const dirtyVerifyFrm = makeDirtyOpening("");
	handlers["IPC Calculation"].refresh(dirtyVerifyFrm);
	const beforeVerifyCalls = calls.length;
	dirtyVerifyFrm._buttons["Verify Finance"].fn();
	assert.equal(calls.length, beforeVerifyCalls + 1);
	assert.equal(calls.at(-1).msgprint, true);
	assert.equal(calls.at(-1).payload.title, "Unsaved Changes");

	const dirtyLockFrm = makeDirtyOpening("fin@example.com");
	handlers["IPC Calculation"].refresh(dirtyLockFrm);
	const beforeLockCalls = calls.length;
	dirtyLockFrm._buttons["Opening Locked"].fn();
	assert.equal(calls.length, beforeLockCalls + 1);
	assert.equal(calls.at(-1).msgprint, true);
	assert.equal(calls.at(-1).payload.title, "Unsaved Changes");
});

test("PR #15 Commercial Adjustment callout distinguishes positive, negative, and zero rows", () => {
	const { wb } = loadWorkbenchHarness();

	const posHtml = wb.renderFinancialSummaryHtml(
		[
			{
				component_type: "Commercial Adjustment",
				system_calculated_amount: "0.00",
				owner_certified_amount: "5000.00",
				approved_amount: "5000.00",
				variance_amount: "5000.00",
				cumulative_previous_amount: "0.00",
				cumulative_current_amount: "5000.00",
			},
		],
		"EGP",
		2
	);
	assert.ok(posHtml.includes("Positive Commercial Adjustment — Taxable Invoice Base"));
	assert.ok(posHtml.includes('data-tone="warning"'));
	assert.ok(posHtml.includes("Sales Invoice taxable base"));

	const negHtml = wb.renderCommercialAdjustmentCalloutHtml(
		[
			{
				component_type: "Commercial Adjustment",
				system_calculated_amount: "0.00",
				owner_certified_amount: "-2500.00",
				approved_amount: "-2500.00",
			},
		],
		"EGP",
		2
	);
	assert.ok(negHtml.includes("Negative Commercial Adjustment — Settlement Deduction"));
	assert.ok(negHtml.includes('data-tone="danger"'));
	assert.ok(negHtml.includes("excluded from the taxable invoice base"));

	const zeroHtml = wb.renderCommercialAdjustmentCalloutHtml(
		[
			{
				component_type: "Commercial Adjustment",
				system_calculated_amount: "0.00",
				owner_certified_amount: "0.00",
				approved_amount: "0.00",
			},
		],
		"EGP",
		2
	);
	assert.ok(zeroHtml.includes("Zero Commercial Adjustment — Neutral"));
	assert.ok(!zeroHtml.includes('data-tone="warning"'));
	assert.ok(!zeroHtml.includes('data-tone="danger"'));

	assert.equal(
		wb.renderCommercialAdjustmentCalloutHtml(
			[{ component_type: "Gross Certified Work", approved_amount: "1000.00" }],
			"EGP",
			2
		),
		""
	);
});

test("Create IPC Adjustment pre-fills context from the source certificate when opening a new form", async () => {
	const handlers = {};
	const newDocs = [];
	const doc = createFakeDocument();
	const dbCalls = [];

	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
		},
		call() {},
		new_doc(dt, defaults) {
			newDocs.push({ dt, defaults });
		},
		prompt() {},
		msgprint() {},
		show_alert() {},
		db: {
			get_value(doctype, name, fields, callback) {
				dbCalls.push({ doctype, name, fields });
				if (doctype === "IPC Calculation") {
					callback({
						boq_header: "BOQ-SA",
						project: "PROJ-NM",
						company: "NM Contracting",
						customer: "NUCA Client",
						currency: "EGP",
						commercial_profile: "PROF-SA",
					});
				} else if (doctype === "Contract Commercial Profile") {
					callback({ contract_reference: "CTR-NM" });
				} else if (doctype === "IPC Contract Certificate") {
					callback({
						lead_boq_header: "BOQ-SA",
						project: "PROJ-NM",
						company: "NM Contracting",
						customer: "NUCA Client",
						currency: "EGP",
						contract_reference: "CTR-CERT",
					});
				}
			},
		},
	};
	const __ = (text, args) =>
		!Array.isArray(args)
			? text
			: String(text).replace(/\{(\d+)\}/g, (_m, idx) =>
					args[Number(idx)] !== undefined ? String(args[Number(idx)]) : ""
			  );
	const windowObj = {
		document: doc,
		__,
		frappe: frappeStub,
		Element: function () {},
		HTMLDialogElement: function () {},
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;
	const ctx = vm.createContext(windowObj);
	for (const file of [WORKBENCH_JS, IPC_CALC_JS, IPC_CERT_JS, IPC_ADJ_JS]) {
		vm.runInContext(fs.readFileSync(file, "utf8"), ctx, { filename: file });
	}

	const makeNewFrm = (docData) => {
		const wrapper = doc.createElement("div");
		return {
			doctype: "IPC Adjustment",
			doc: docData,
			$wrapper: [wrapper],
			is_new: () => !docData.name,
			add_custom_button() {},
			set_df_property() {},
			set_value(field, value) {
				docData[field] = value;
			},
			set_read_only() {},
			reload_doc() {},
			dashboard: { set_headline() {} },
		};
	};

	const calcFrm = makeNewFrm({
		source_certificate_type: "IPC Calculation",
		original_ipc_calculation: "IPC-SA-001",
		status: "Draft",
	});
	handlers["IPC Adjustment"].onload(calcFrm);
	assert.equal(calcFrm.doc.boq_header, "BOQ-SA");
	assert.equal(calcFrm.doc.project, "PROJ-NM");
	assert.equal(calcFrm.doc.company, "NM Contracting");
	assert.equal(calcFrm.doc.customer, "NUCA Client");
	assert.equal(calcFrm.doc.currency, "EGP");
	assert.equal(calcFrm.doc.contract_reference, "CTR-NM");
	const calcCall = dbCalls.find((c) => c.doctype === "IPC Calculation");
	assert.ok(calcCall);
	assert.ok(!calcCall.fields.includes("contract_reference"));
	assert.deepEqual(Array.from(calcCall.fields), [
		"boq_header",
		"project",
		"company",
		"customer",
		"currency",
		"commercial_profile",
	]);
	assert.ok(
		dbCalls.some((c) => c.doctype === "Contract Commercial Profile" && c.name === "PROF-SA")
	);

	const certFrm = makeNewFrm({
		source_certificate_type: "IPC Contract Certificate",
		original_contract_certificate: "IPCC-001",
		status: "Draft",
	});
	handlers["IPC Adjustment"].refresh(certFrm);
	assert.equal(certFrm.doc.boq_header, "BOQ-SA");
	assert.equal(certFrm.doc.project, "PROJ-NM");
	assert.equal(certFrm.doc.company, "NM Contracting");
	assert.equal(certFrm.doc.customer, "NUCA Client");
	assert.equal(certFrm.doc.currency, "EGP");
	assert.equal(certFrm.doc.contract_reference, "CTR-CERT");

	const selectFrm = makeNewFrm({ source_certificate_type: "IPC Calculation", status: "Draft" });
	selectFrm.doc.original_ipc_calculation = "IPC-SA-001";
	handlers["IPC Adjustment"].original_ipc_calculation(selectFrm);
	assert.equal(selectFrm.doc.boq_header, "BOQ-SA");
	assert.equal(selectFrm.doc.contract_reference, "CTR-NM");
});

test("IPC Adjustment prefill resolves contract_reference from BOQ Header when profile reference is blank", () => {
	const handlers = {};
	const dbCalls = [];
	const doc = createFakeDocument();
	const frappeStub = {
		ui: {
			form: {
				on(doctype, cfg) {
					handlers[doctype] = cfg;
				},
			},
		},
		call() {},
		new_doc() {},
		prompt() {},
		msgprint() {},
		show_alert() {},
		db: {
			get_value(doctype, name, fields, callback) {
				dbCalls.push({ doctype, name, fields });
				if (doctype === "IPC Calculation") {
					callback({
						boq_header: "BOQ-FB",
						project: "PROJ-FB",
						company: "FB Contracting",
						customer: "FB Client",
						currency: "EGP",
						commercial_profile: "PROF-FB",
					});
				} else if (doctype === "Contract Commercial Profile") {
					callback({ contract_reference: "" });
				} else if (doctype === "BOQ Header") {
					callback({ contract_ref: "BOQ-CONTRACT-REF" });
				}
			},
		},
	};
	const __ = (text) => text;
	const windowObj = {
		document: doc,
		__,
		frappe: frappeStub,
		Element: function () {},
		HTMLDialogElement: function () {},
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;
	const ctx = vm.createContext(windowObj);
	vm.runInContext(fs.readFileSync(IPC_ADJ_JS, "utf8"), ctx, { filename: IPC_ADJ_JS });

	const docData = {
		source_certificate_type: "IPC Calculation",
		original_ipc_calculation: "IPC-FB-001",
		status: "Draft",
	};
	const wrapper = doc.createElement("div");
	const frm = {
		doctype: "IPC Adjustment",
		doc: docData,
		$wrapper: [wrapper],
		is_new: () => !docData.name,
		add_custom_button() {},
		set_df_property() {},
		set_value(field, value) {
			docData[field] = value;
		},
		set_read_only() {},
		reload_doc() {},
		dashboard: { set_headline() {} },
	};
	handlers["IPC Adjustment"].onload(frm);

	const calcCall = dbCalls.find((c) => c.doctype === "IPC Calculation");
	assert.ok(calcCall);
	assert.deepEqual(Array.from(calcCall.fields), [
		"boq_header",
		"project",
		"company",
		"customer",
		"currency",
		"commercial_profile",
	]);
	assert.ok(
		dbCalls.some(
			(c) =>
				c.doctype === "Contract Commercial Profile" &&
				c.name === "PROF-FB" &&
				c.fields.includes("contract_reference")
		)
	);
	assert.ok(
		dbCalls.some(
			(c) =>
				c.doctype === "BOQ Header" &&
				c.name === "BOQ-FB" &&
				c.fields.includes("contract_ref")
		)
	);
	assert.equal(docData.boq_header, "BOQ-FB");
	assert.equal(docData.project, "PROJ-FB");
	assert.equal(docData.company, "FB Contracting");
	assert.equal(docData.customer, "FB Client");
	assert.equal(docData.currency, "EGP");
	assert.equal(docData.contract_reference, "BOQ-CONTRACT-REF");
});

test("Item override modal includes supporting_evidence and submits it in the payload", () => {
	const { wb, calls, doc } = loadWorkbenchHarness();
	const row = {
		boq_item: "BOQI-BOQ-2026-0257-0258",
		boq_header: "BOQ-2026-0257",
		accepted_measured_cum_qty: "35",
		tolerance_ceiling_qty: "125",
		current_certified_cum_qty: "35",
		committee_cap_qty: null,
		owner_certified_value: "35000",
		override_reason_code: "",
		override_reason: "",
		supporting_evidence: "OLD-EVIDENCE-REF",
		negative_classification: "None",
	};
	const frm = { doc: { name: "IPC-BOQ-2026-0257-00298" }, reload_doc() {} };
	wb.openInlineOverrideModal(frm, "IPC Calculation", row, () => {});

	const dialog = doc.getElementById("ct-ipc-override-dialog");
	assert.ok(dialog);
	const body = dialog.children[1];
	assert.ok(body.innerHTML.includes('id="ct-ov-evidence"'));
	assert.ok(body.innerHTML.includes('name="supporting_evidence"'));
	assert.ok(body.innerHTML.includes('data-field="supporting_evidence"'));
	assert.ok(
		body.innerHTML.includes(
			"Required when increasing above accepted measured quantity or tolerance ceiling."
		)
	);

	const form = body.querySelector(".ct-ipc-override-form");
	assert.ok(form);
	assert.equal(form.querySelector("#ct-ov-evidence").value, "OLD-EVIDENCE-REF");
	assert.equal(form.querySelector("#ct-ov-qty").value, "35");
	assert.equal(form.querySelector("#ct-ov-val").value, "35000");

	form.querySelector("#ct-ov-qty").value = "130";
	form.querySelector("#ct-ov-cap").value = "";
	form.querySelector("#ct-ov-val").value = "130000";
	form.querySelector("#ct-ov-code").value = "Committee Cap";
	form.querySelector("#ct-ov-reason").value = "Certify above tolerance ceiling";
	form.querySelector("#ct-ov-evidence").value = "EVID-UI15-001";
	form.querySelector("#ct-ov-neg").value = "None";
	form.dispatchEvent("submit", { preventDefault() {} });

	const call = calls.at(-1);
	assert.equal(call.method, "construction.api.ipc_api.save_ipc_workbench_overrides");
	assert.equal(call.args.doctype, "IPC Calculation");
	assert.equal(call.args.docname, "IPC-BOQ-2026-0257-00298");
	const payload = JSON.parse(call.args.item_overrides);
	assert.equal(payload.length, 1);
	assert.equal(payload[0].boq_item, row.boq_item);
	assert.equal(payload[0].current_certified_cum_qty, "130");
	assert.equal(payload[0].supporting_evidence, "EVID-UI15-001");
	assert.equal(payload[0].override_reason_code, "Committee Cap");
	assert.equal(payload[0].override_reason, "Certify above tolerance ceiling");

	// Missing evidence above accepted/tolerance is blocked before the API call.
	const callCount = calls.length;
	form.querySelector("#ct-ov-evidence").value = "   ";
	form.dispatchEvent("submit", { preventDefault() {} });
	assert.equal(calls.length, callCount + 1);
	assert.equal(calls.at(-1).msgprint, true);
	assert.ok(
		calls
			.at(-1)
			.payload.includes(
				"Supporting evidence is required when certifying above accepted measured quantity or tolerance ceiling."
			)
	);

	// Contract Certificate payload keeps the per-header grouping and evidence field.
	const certPayload = wb.buildItemOverridePayload(
		true,
		{ ...row, boq_header: "BOQ-CERT-SA" },
		{
			current_certified_cum_qty: "40",
			committee_cap_qty: "",
			owner_certified_value: "40000",
			override_reason_code: "Other",
			override_reason: "Certified evidence",
			supporting_evidence: "EVID-CERT-002",
			negative_classification: "None",
		}
	);
	assert.equal(certPayload["BOQ-CERT-SA"][0].supporting_evidence, "EVID-CERT-002");
	assert.equal(certPayload["BOQ-CERT-SA"][0].committee_cap_qty, null);
});

test("Financial Summary / Commercial Adjustment override UI builds summary_overrides and respects frozen/read-only states", () => {
	const { wb, calls, doc } = loadWorkbenchHarness();
	const makeRows = (commercialAmount) => [
		{
			component_type: "Gross Certified Work (Original)",
			approved_amount: "140571.43",
			owner_certified_amount: "140571.43",
			system_calculated_amount: "140571.43",
		},
		{
			component_type: "Commercial Adjustment",
			approved_amount: commercialAmount,
			owner_certified_amount: commercialAmount,
			system_calculated_amount: "0.00",
			variance_reason_code: "",
			variance_reason: "",
		},
		{
			component_type: "Approved Net Payable",
			approved_amount: "140571.43",
			owner_certified_amount: "140571.43",
			system_calculated_amount: "140571.43",
		},
	];
	const rows = makeRows("0.00");

	assert.equal(wb.isEditableSummaryComponent("Commercial Adjustment"), true);
	assert.equal(wb.isEditableSummaryComponent("VAT Added"), true);
	assert.equal(wb.isEditableSummaryComponent("Gross Certified Work (Original)"), false);
	assert.equal(wb.isEditableSummaryComponent("Approved Net Payable"), false);

	const positive = wb.buildSummaryOverridesPayload(rows, {
		amounts: { "Commercial Adjustment": "10000" },
		initialAmounts: { "Commercial Adjustment": "0.00" },
		reasonCode: "Commercial Settlement",
		reason: "Agreed positive commercial uplift",
		supportingEvidence: "LETTER-001",
	});
	assert.deepEqual(JSON.parse(JSON.stringify(positive.summary_overrides)), [
		{
			component_type: "Commercial Adjustment",
			owner_certified_amount: "10000",
			approved_amount: "10000",
			variance_reason_code: "Commercial Settlement",
			variance_reason: "Agreed positive commercial uplift",
			supporting_evidence: "LETTER-001",
		},
	]);
	assert.equal(positive.net_override_reason_code, "Commercial Settlement");
	assert.equal(positive.net_override_reason, "Agreed positive commercial uplift");

	const negative = wb.buildSummaryOverridesPayload(rows, {
		amounts: { "Commercial Adjustment": "-2500.50" },
		initialAmounts: { "Commercial Adjustment": "0.00" },
		reasonCode: "Commercial Settlement",
		reason: "Agreed settlement deduction",
	});
	assert.equal(negative.summary_overrides.length, 1);
	assert.equal(negative.summary_overrides[0].approved_amount, "-2500.50");
	assert.equal(negative.summary_overrides[0].owner_certified_amount, "-2500.50");

	const reset = wb.buildSummaryOverridesPayload(makeRows("10000.00"), {
		amounts: { "Commercial Adjustment": "0" },
		initialAmounts: { "Commercial Adjustment": "10000.00" },
		reasonCode: "",
		reason: "",
	});
	assert.equal(reset.summary_overrides.length, 1);
	assert.equal(reset.summary_overrides[0].approved_amount, "0");
	assert.equal(reset.summary_overrides[0].owner_certified_amount, "0");

	const unchanged = wb.buildSummaryOverridesPayload(rows, {
		amounts: { "Commercial Adjustment": "0.00" },
		initialAmounts: { "Commercial Adjustment": "0.00" },
		reasonCode: "Commercial Settlement",
		reason: "No change",
	});
	assert.equal(unchanged.summary_overrides.length, 0);

	const invalid = wb.buildSummaryOverridesPayload(rows, {
		amounts: { "Commercial Adjustment": "not-a-number" },
		initialAmounts: { "Commercial Adjustment": "0.00" },
	});
	assert.equal(invalid.summary_overrides.length, 0);

	const makeEditableData = (overrides = {}) => ({
		header: {
			doctype: "IPC Calculation",
			name: "IPC-BOQ-2026-0257-00298",
			currency: "EGP",
			status: "Consultant Signed — Pending Commercial Approval",
			can_edit_overrides: true,
		},
		kpis: { currency: "EGP", rounding_precision: 2 },
		deduction_mode: "Manual Verified Summary",
		financial_summary: makeRows("0.00"),
		items: [],
		...overrides,
	});

	const editableData = makeEditableData();
	const frozenData = makeEditableData({
		header: { ...editableData.header, status: "Commercial Approved" },
	});
	const readOnlyData = makeEditableData({
		header: { ...editableData.header, can_edit_overrides: false },
	});
	const openingData = makeEditableData({
		header: { ...editableData.header, is_opening_baseline: 1 },
	});
	const assistedData = makeEditableData({ deduction_mode: "Policy Assisted" });

	assert.equal(wb.canEditFinancialSummary(editableData), true);
	assert.equal(wb.canEditFinancialSummary(frozenData), false);
	assert.equal(wb.canEditFinancialSummary(readOnlyData), false);
	assert.equal(wb.canEditFinancialSummary(openingData), false);
	assert.equal(wb.canEditFinancialSummary(assistedData), false);

	const editHtml = wb.renderFinancialSummaryHtml(rows, "EGP", 2, { canEdit: true });
	assert.ok(editHtml.includes('data-action="edit-summary-overrides"'));
	assert.ok(editHtml.includes("Edit Financial Summary Overrides"));
	const readOnlyHtml = wb.renderFinancialSummaryHtml(rows, "EGP", 2, { canEdit: false });
	assert.ok(!readOnlyHtml.includes('data-action="edit-summary-overrides"'));
	const defaultHtml = wb.renderFinancialSummaryHtml(rows, "EGP", 2);
	assert.ok(!defaultHtml.includes('data-action="edit-summary-overrides"'));

	assert.ok(
		wb
			.renderWorkbenchShellHtml(editableData, {})
			.includes('data-action="edit-summary-overrides"')
	);
	assert.ok(
		!wb
			.renderWorkbenchShellHtml(frozenData, {})
			.includes('data-action="edit-summary-overrides"')
	);
	assert.ok(
		!wb
			.renderWorkbenchShellHtml(readOnlyData, {})
			.includes('data-action="edit-summary-overrides"')
	);
	assert.ok(
		!wb
			.renderWorkbenchShellHtml(assistedData, {})
			.includes('data-action="edit-summary-overrides"')
	);

	const frm = { doc: { name: "IPC-BOQ-2026-0257-00298" }, reload_doc() {} };

	// Editable modal submits a negative Commercial Adjustment with shared reason/evidence.
	wb.openSummaryOverrideModal(frm, "IPC Calculation", editableData, () => {});
	let dialog = doc.getElementById("ct-ipc-summary-override-dialog");
	assert.ok(dialog);
	assert.equal(dialog.children[0].children[0].textContent, "Edit Financial Summary Overrides");
	const body = dialog.children[1];
	assert.ok(body.innerHTML.includes("Commercial Adjustment"));
	assert.ok(
		body.innerHTML.includes(
			"Positive values enter the taxable invoice base; negative values are applied as settlement deductions. Enter 0 to reset."
		)
	);
	const form = body.querySelector(".ct-ipc-summary-override-form");
	assert.ok(form);
	assert.equal(form._summaryRows.length, 1);
	assert.equal(form._summaryRows[0].componentType, "Commercial Adjustment");
	form._summaryRows[0].amountField.value = "-2500.50";
	form.querySelector("#ct-sum-reason-code").value = "Commercial Settlement";
	form.querySelector("#ct-sum-reason").value = "Agreed settlement deduction";
	form.querySelector("#ct-sum-evidence").value = "LETTER-002";
	form.dispatchEvent("submit", { preventDefault() {} });

	let call = calls.at(-1);
	assert.equal(call.method, "construction.api.ipc_api.save_ipc_workbench_overrides");
	assert.equal(call.args.doctype, "IPC Calculation");
	assert.equal(call.args.docname, "IPC-BOQ-2026-0257-00298");
	let payload = JSON.parse(call.args.summary_overrides);
	assert.equal(payload.length, 1);
	assert.equal(payload[0].component_type, "Commercial Adjustment");
	assert.equal(payload[0].approved_amount, "-2500.50");
	assert.equal(payload[0].owner_certified_amount, "-2500.50");
	assert.equal(payload[0].variance_reason_code, "Commercial Settlement");
	assert.equal(payload[0].variance_reason, "Agreed settlement deduction");
	assert.equal(payload[0].supporting_evidence, "LETTER-002");
	assert.equal(call.args.net_override_reason_code, "Commercial Settlement");
	assert.equal(call.args.net_override_reason, "Agreed settlement deduction");
	dialog.close("saved");
	assert.equal(doc.getElementById("ct-ipc-summary-override-dialog"), null);

	// Non-zero change without reason is blocked before calling the API.
	wb.openSummaryOverrideModal(frm, "IPC Calculation", editableData, () => {});
	dialog = doc.getElementById("ct-ipc-summary-override-dialog");
	const blockedForm = dialog.children[1].querySelector(".ct-ipc-summary-override-form");
	blockedForm._summaryRows[0].amountField.value = "5000";
	blockedForm.querySelector("#ct-sum-reason-code").value = "";
	blockedForm.querySelector("#ct-sum-reason").value = "";
	const beforeBlocked = calls.length;
	blockedForm.dispatchEvent("submit", { preventDefault() {} });
	assert.equal(calls.length, beforeBlocked + 1);
	assert.equal(calls.at(-1).msgprint, true);
	assert.ok(
		calls
			.at(-1)
			.payload.includes(
				"Override reason code and override reason are required for Financial Summary overrides."
			)
	);
	dialog.close("saved");

	// Reset to 0 from an existing +10000 adjustment is permitted without a new reason.
	const resetData = makeEditableData({ financial_summary: makeRows("10000.00") });
	wb.openSummaryOverrideModal(frm, "IPC Calculation", resetData, () => {});
	dialog = doc.getElementById("ct-ipc-summary-override-dialog");
	const resetForm = dialog.children[1].querySelector(".ct-ipc-summary-override-form");
	assert.equal(resetForm._summaryRows[0].amountField.value, "10000.00");
	resetForm._summaryRows[0].amountField.value = "0";
	resetForm.querySelector("#ct-sum-reason-code").value = "";
	resetForm.querySelector("#ct-sum-reason").value = "";
	resetForm.dispatchEvent("submit", { preventDefault() {} });
	call = calls.at(-1);
	assert.equal(call.method, "construction.api.ipc_api.save_ipc_workbench_overrides");
	payload = JSON.parse(call.args.summary_overrides);
	assert.equal(payload[0].component_type, "Commercial Adjustment");
	assert.equal(payload[0].approved_amount, "0");
	assert.equal(payload[0].owner_certified_amount, "0");
	assert.equal("net_override_reason_code" in call.args, false);
	dialog.close("saved");

	// Frozen/read-only states cannot open the summary override modal at all.
	wb.openSummaryOverrideModal(frm, "IPC Calculation", frozenData, () => {});
	assert.equal(doc.getElementById("ct-ipc-summary-override-dialog"), null);
	wb.openSummaryOverrideModal(frm, "IPC Calculation", readOnlyData, () => {});
	assert.equal(doc.getElementById("ct-ipc-summary-override-dialog"), null);
	wb.openSummaryOverrideModal(frm, "IPC Calculation", assistedData, () => {});
	assert.equal(doc.getElementById("ct-ipc-summary-override-dialog"), null);
});
