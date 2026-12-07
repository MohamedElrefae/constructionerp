/* Phase 2 Slice 2C IPC Adjustment / Correction & Governed Supersession Form */
(function () {
	"use strict";

	function isTerminal(status) {
		return status === "Approved" || status === "Rejected";
	}

	function updateAdjustmentFormGuidance(frm) {
		if (!frm || !frm.doc) return;
		const srcType = frm.doc.source_certificate_type || "IPC Calculation";
		if (typeof frm.set_df_property === "function") {
			frm.set_df_property(
				"original_ipc_calculation",
				"hidden",
				srcType !== "IPC Calculation" ? 1 : 0
			);
			frm.set_df_property(
				"original_contract_certificate",
				"hidden",
				srcType !== "IPC Contract Certificate" ? 1 : 0
			);
		}
		if (
			frm.doc.financial_effect === "Issue Supplementary/Credit Invoice" &&
			Number(frm.doc.variance || 0) < 0 &&
			typeof frm.dashboard !== "undefined" &&
			frm.dashboard &&
			typeof frm.dashboard.set_headline === "function"
		) {
			frm.dashboard.set_headline(
				__(
					"FD-06 notice: Negative supplementary/credit invoices stay blocked unless negative_ipc_invoicing_enabled = 1 on Contract Commercial Profile."
				),
				"orange"
			);
		}
	}

	function callAdjustmentAction(frm, method, extraArgs) {
		const args = Object.assign({ adjustment_name: frm.doc.name }, extraArgs || {});
		frappe.call({
			method,
			args,
			callback: function () {
				if (typeof frm.reload_doc === "function") frm.reload_doc();
			},
		});
	}

	frappe.ui.form.on("IPC Adjustment", {
		refresh: function (frm) {
			if (isTerminal(frm.doc.status) && typeof frm.set_read_only === "function") {
				frm.set_read_only();
			}
			updateAdjustmentFormGuidance(frm);
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return;
			}
			if (!isTerminal(frm.doc.status) && typeof frm.add_custom_button === "function") {
				frm.add_custom_button(__("Verify Finance"), function () {
					callAdjustmentAction(
						frm,
						"construction.api.ipc_api.verify_ipc_adjustment_finance"
					);
				});
				frm.add_custom_button(__("Approve Adjustment"), function () {
					callAdjustmentAction(frm, "construction.api.ipc_api.approve_ipc_adjustment");
				});
				frm.add_custom_button(__("Reject Adjustment"), function () {
					if (typeof frappe.prompt === "function") {
						frappe.prompt(
							[
								{
									fieldname: "reason",
									fieldtype: "Small Text",
									label: __("Rejection Reason"),
									reqd: 1,
								},
							],
							function (values) {
								callAdjustmentAction(
									frm,
									"construction.api.ipc_api.reject_ipc_adjustment",
									{
										reason: values.reason,
									}
								);
							},
							__("Reject IPC Adjustment"),
							__("Reject")
						);
					}
				});
			}
		},
		source_certificate_type: function (frm) {
			if (frm.doc.source_certificate_type === "IPC Calculation") {
				frm.set_value("original_contract_certificate", "");
			} else {
				frm.set_value("original_ipc_calculation", "");
			}
			updateAdjustmentFormGuidance(frm);
		},
		financial_effect: function (frm) {
			updateAdjustmentFormGuidance(frm);
		},
		adjustment_type: function (frm) {
			updateAdjustmentFormGuidance(frm);
		},
		adjusted_net_payable: function (frm) {
			if (!frm || !frm.doc || typeof frm.set_value !== "function") return;
			const raw = frm.doc.adjusted_net_payable;
			const isManual =
				raw !== null && raw !== undefined && String(raw).trim() !== "" ? 1 : 0;
			if (Number(frm.doc.adjusted_net_payable_is_manual || 0) !== isManual) {
				frm.set_value("adjusted_net_payable_is_manual", isManual);
			}
		},
		adjusted_net_payable_is_manual: function (frm) {
			if (!frm || !frm.doc || typeof frm.set_value !== "function") return;
			if (Number(frm.doc.adjusted_net_payable_is_manual || 0) === 0) {
				const raw = frm.doc.adjusted_net_payable;
				if (raw !== null && raw !== undefined && String(raw).trim() !== "") {
					frm.set_value("adjusted_net_payable", "");
				}
			}
		},
	});
})();
