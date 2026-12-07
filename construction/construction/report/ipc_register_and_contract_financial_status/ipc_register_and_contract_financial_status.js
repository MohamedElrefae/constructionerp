(function () {
	"use strict";

	var BALANCE_COLUMNS = {
		remaining_advance_balance: true,
		cumulative_initial_retention_held: true,
		cumulative_final_retention_held: true,
	};

	function escapeHtml(text) {
		return String(text || "")
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	function reportConfig() {
		var defaultCompany =
			typeof frappe !== "undefined" &&
			frappe.defaults &&
			typeof frappe.defaults.get_user_default === "function"
				? frappe.defaults.get_user_default("Company")
				: undefined;

		return {
			filters: [
				{
					fieldname: "company",
					label: __("Company"),
					fieldtype: "Link",
					options: "Company",
					default: defaultCompany,
				},
				{
					fieldname: "project",
					label: __("Project"),
					fieldtype: "Link",
					options: "Project",
					get_query: function () {
						var company =
							typeof frappe !== "undefined" &&
							frappe.query_report &&
							frappe.query_report.get_filter_value("company");
						return company ? { filters: { company: company } } : {};
					},
				},
				{
					fieldname: "customer",
					label: __("Customer"),
					fieldtype: "Link",
					options: "Customer",
				},
				{
					fieldname: "boq_header",
					label: __("BOQ Header"),
					fieldtype: "Link",
					options: "BOQ Header",
					get_query: function () {
						var project =
							typeof frappe !== "undefined" &&
							frappe.query_report &&
							frappe.query_report.get_filter_value("project");
						return project ? { filters: { project: project } } : {};
					},
				},
				{
					fieldname: "contract_type",
					label: __("Contract Type"),
					fieldtype: "Select",
					options: [
						{ value: "", label: __("All") },
						{
							value: "Government Direct (Indicative BOQ)",
							label: __("Government Direct (Indicative BOQ)"),
						},
						{ value: "Private Fixed BOQ", label: __("Private Fixed BOQ") },
						{ value: "Re-measured Unit Price", label: __("Re-measured Unit Price") },
						{ value: "Lump Sum", label: __("Lump Sum") },
					],
				},
				{
					fieldname: "status",
					label: __("IPC Status"),
					fieldtype: "Select",
					options: [
						{ value: "", label: __("All") },
						{ value: "Opening Locked", label: __("Opening Locked") },
						{ value: "Draft", label: __("Draft") },
						{
							value: "Submitted for Certification",
							label: __("Submitted for Certification"),
						},
						{ value: "Returned", label: __("Returned") },
						{
							value: "Consultant Signed — Pending Commercial Approval",
							label: __("Consultant Signed — Pending Commercial Approval"),
						},
						{ value: "Pending Reconciliation", label: __("Pending Reconciliation") },
						{ value: "Commercial Approved", label: __("Commercial Approved") },
						{ value: "Rejected", label: __("Rejected") },
						{ value: "Superseded", label: __("Superseded") },
					],
				},
				{
					fieldname: "invoicing_status",
					label: __("Invoicing Status"),
					fieldtype: "Select",
					options: [
						{ value: "", label: __("All") },
						{
							value: "Not Applicable (Opening)",
							label: __("Not Applicable (Opening)"),
						},
						{ value: "Pending Invoice", label: __("Pending Invoice") },
						{ value: "Draft Invoice Linked", label: __("Draft Invoice Linked") },
						{ value: "Invoiced", label: __("Invoiced") },
						{ value: "Zero-Net Closed", label: __("Zero-Net Closed") },
						{
							value: "Invoice Cancelled — Re-issue Required",
							label: __("Invoice Cancelled — Re-issue Required"),
						},
					],
				},
				{
					fieldname: "from_cutoff_date",
					label: __("From Cutoff Date"),
					fieldtype: "Date",
				},
				{
					fieldname: "to_cutoff_date",
					label: __("To Cutoff Date"),
					fieldtype: "Date",
				},
				{
					fieldname: "certificate_scope",
					label: __("Certificate Scope"),
					fieldtype: "Select",
					default: "Top-Level Certificates",
					options: [
						{ value: "Top-Level Certificates", label: __("Top-Level Certificates") },
						{
							value: "Contract Certificates Only",
							label: __("Contract Certificates Only"),
						},
						{ value: "Standalone IPCs Only", label: __("Standalone IPCs Only") },
						{ value: "Include Member IPCs", label: __("Include Member IPCs") },
					],
				},
			],
			formatter: function (value, row, column, data, default_formatter) {
				var colName = column && column.fieldname;
				if (
					data &&
					BALANCE_COLUMNS[colName] &&
					(value === null || value === undefined || value === "")
				) {
					if (data.is_member_row) {
						return '<span class="text-muted">—</span>';
					}
					return (
						'<span class="text-muted">' +
						escapeHtml(__("Unavailable (not snapshotted)")) +
						"</span>"
					);
				}

				var formatted =
					typeof default_formatter === "function"
						? default_formatter(value, row, column, data)
						: escapeHtml(value);

				if (!data) {
					return formatted;
				}

				if (colName === "ar_reconciliation_status") {
					var statusText = escapeHtml(value || "");
					var code = String(data.ar_reconciliation_code || "").trim();
					if (data.has_reconciliation_mismatch || code === "mismatch") {
						return (
							'<span class="text-danger font-weight-bold">' + statusText + "</span>"
						);
					}
					if (
						code === "reissue_required" ||
						String(value || "").indexOf("Re-issue Required") !== -1
					) {
						return (
							'<span class="text-warning font-weight-bold">' + statusText + "</span>"
						);
					}
					if (
						code === "reconciled" ||
						String(value || "").indexOf("Reconciled") !== -1
					) {
						return (
							'<span class="text-success font-weight-bold">' + statusText + "</span>"
						);
					}
				}

				if (
					colName === "reconciliation_notes" &&
					data.has_reconciliation_mismatch &&
					value
				) {
					return '<span class="text-danger">' + escapeHtml(value) + "</span>";
				}

				return formatted;
			},
		};
	}

	if (typeof frappe !== "undefined" && frappe.query_reports) {
		frappe.query_reports["IPC Register and Contract Financial Status"] = reportConfig();
	}
	if (typeof module !== "undefined" && module.exports) {
		module.exports = { reportConfig: reportConfig, escapeHtml: escapeHtml };
	}
})();
