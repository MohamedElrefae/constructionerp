"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPORT_JS = path.resolve(
	__dirname,
	"..",
	"construction",
	"report",
	"ipc_register_and_contract_financial_status",
	"ipc_register_and_contract_financial_status.js"
);

function loadReportHarness({ filterValues = {}, defaultCompany = "Test Co" } = {}) {
	const frappeStub = {
		query_reports: {},
		defaults: {
			get_user_default(key) {
				return key === "Company" ? defaultCompany : undefined;
			},
		},
		query_report: {
			get_filter_value(fieldname) {
				return filterValues[fieldname];
			},
		},
	};

	const __ = (text) => String(text || "");

	const windowObj = {
		frappe: frappeStub,
		__: __,
		console,
	};
	windowObj.window = windowObj;
	windowObj.globalThis = windowObj;

	const ctx = vm.createContext(windowObj);
	vm.runInContext(fs.readFileSync(REPORT_JS, "utf8"), ctx, { filename: REPORT_JS });

	return {
		report: frappeStub.query_reports["IPC Register and Contract Financial Status"],
		frappeStub,
	};
}

test("registers IPC Register and Contract Financial Status report with all §20 filters", () => {
	const { report } = loadReportHarness({
		filterValues: { company: "Elrefae", project: "PROJ-0001" },
		defaultCompany: "Elrefae",
	});
	assert.ok(report, "Expected query_reports entry to be registered");

	const byName = Object.fromEntries(report.filters.map((f) => [f.fieldname, f]));
	for (const requiredFilter of [
		"company",
		"project",
		"customer",
		"boq_header",
		"contract_type",
		"status",
		"invoicing_status",
		"from_cutoff_date",
		"to_cutoff_date",
		"certificate_scope",
	]) {
		assert.ok(byName[requiredFilter], `Missing filter: ${requiredFilter}`);
	}

	assert.equal(byName.company.default, "Elrefae");
	assert.equal(byName.certificate_scope.default, "Top-Level Certificates");
	assert.deepEqual(JSON.parse(JSON.stringify(byName.project.get_query())), {
		filters: { company: "Elrefae" },
	});
	assert.deepEqual(JSON.parse(JSON.stringify(byName.boq_header.get_query())), {
		filters: { project: "PROJ-0001" },
	});
});

test("formatter renders locale-independent AR status badges, XSS-escaped notes, and legacy balance fallbacks", () => {
	const { report } = loadReportHarness();
	const defaultFormatter = (v) => String(v === undefined || v === null ? "" : v);

	// Mismatch badge (locale-independent via ar_reconciliation_code + XSS escape on notes)
	const mismatchHtml = report.formatter(
		"عدم تطابق — فرق في الفاتورة أو الذمم المدينة",
		null,
		{ fieldname: "ar_reconciliation_status" },
		{ has_reconciliation_mismatch: 1, ar_reconciliation_code: "mismatch" },
		defaultFormatter
	);
	assert.match(mismatchHtml, /text-danger/);

	const notesHtml = report.formatter(
		'<script>alert("xss")</script> Variance 10.00',
		null,
		{ fieldname: "reconciliation_notes" },
		{ has_reconciliation_mismatch: 1 },
		defaultFormatter
	);
	assert.ok(!notesHtml.includes("<script>"));
	assert.ok(notesHtml.includes("&lt;script&gt;"));

	// Reconciled badge even when Arabic translated label is shown
	const reconciledHtml = report.formatter(
		"مفوترة — مسددة جزئياً (متطابقة)",
		null,
		{ fieldname: "ar_reconciliation_status" },
		{ has_reconciliation_mismatch: 0, ar_reconciliation_code: "reconciled" },
		defaultFormatter
	);
	assert.match(reconciledHtml, /text-success/);

	// Re-issue required badge even when Arabic translated label is shown
	const reissueHtml = report.formatter(
		"الفاتورة ملغاة — يلزم إعادة الإصدار",
		null,
		{ fieldname: "ar_reconciliation_status" },
		{ has_reconciliation_mismatch: 0, ar_reconciliation_code: "reissue_required" },
		defaultFormatter
	);
	assert.match(reissueHtml, /text-warning/);

	// Legacy un-snapshotted balance vs member row dash
	const legacyBal = report.formatter(
		null,
		null,
		{ fieldname: "remaining_advance_balance" },
		{ is_member_row: 0 },
		defaultFormatter
	);
	assert.match(legacyBal, /Unavailable \(not snapshotted\)/);

	const memberBal = report.formatter(
		null,
		null,
		{ fieldname: "remaining_advance_balance" },
		{ is_member_row: 1 },
		defaultFormatter
	);
	assert.match(memberBal, /—/);
});
