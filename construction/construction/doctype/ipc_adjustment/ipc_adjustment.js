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

	const ADJUSTMENT_CONTEXT_FIELDS = [
		"boq_header",
		"project",
		"company",
		"customer",
		"currency",
		"contract_reference",
	];

	function hasMissingAdjustmentContext(doc) {
		return ADJUSTMENT_CONTEXT_FIELDS.some(function (field) {
			return !String((doc && doc[field]) || "").trim();
		});
	}

	function resultValue(result, field) {
		if (result === null || result === undefined) return "";
		if (typeof result === "string") return result;
		if (Object.prototype.hasOwnProperty.call(result, field)) return result[field] || "";
		if (result.message !== undefined) return resultValue(result.message, field);
		return "";
	}

	function applyAdjustmentContext(frm, context) {
		if (!frm || !frm.doc || !context) return;
		const updates = {};
		ADJUSTMENT_CONTEXT_FIELDS.forEach(function (field) {
			const value = context[field];
			if (value !== undefined && value !== null && String(value).trim() !== "") {
				updates[field] = value;
			}
		});
		if (!Object.keys(updates).length) return;
		if (typeof frm.set_value === "function") {
			Object.keys(updates).forEach(function (field) {
				if (String(frm.doc[field] || "") !== String(updates[field])) {
					frm.set_value(field, updates[field]);
				}
			});
		} else {
			Object.assign(frm.doc, updates);
		}
	}

	function fetchContextValue(f, doctype, name, fields, callback) {
		let done = false;
		function finish(result) {
			if (done) return;
			done = true;
			callback(result || null);
		}
		try {
			const request = f.db.get_value(doctype, name, fields, function (result) {
				finish(result);
			});
			if (request && typeof request.then === "function") {
				request.then(
					function (result) {
						finish(result && result.message !== undefined ? result.message : result);
					},
					function () {
						finish(null);
					}
				);
			}
		} catch (err) {
			finish(null);
		}
	}

	function prefillAdjustmentContext(frm) {
		const f = typeof frappe !== "undefined" ? frappe : null;
		if (!f || !frm || !frm.doc) return;
		if (typeof frm.is_new === "function" && !frm.is_new()) return;
		const srcType = String(frm.doc.source_certificate_type || "").trim();
		const targetName =
			srcType === "IPC Contract Certificate"
				? String(frm.doc.original_contract_certificate || "").trim()
				: srcType === "IPC Calculation"
				? String(frm.doc.original_ipc_calculation || "").trim()
				: "";
		if (!targetName) {
			frm._adjustmentContextPrefillKey = null;
			return;
		}
		if (!hasMissingAdjustmentContext(frm.doc)) return;
		if (!f.db || typeof f.db.get_value !== "function") return;
		const requestKey = srcType + "::" + targetName;
		if (frm._adjustmentContextPrefillKey === requestKey) return;
		frm._adjustmentContextPrefillKey = requestKey;

		if (srcType === "IPC Contract Certificate") {
			fetchContextValue(
				f,
				"IPC Contract Certificate",
				targetName,
				[
					"lead_boq_header",
					"project",
					"company",
					"customer",
					"currency",
					"contract_reference",
				],
				function (data) {
					if (!data) {
						frm._adjustmentContextPrefillKey = null;
						return;
					}
					applyAdjustmentContext(frm, {
						boq_header: resultValue(data, "lead_boq_header"),
						project: resultValue(data, "project"),
						company: resultValue(data, "company"),
						customer: resultValue(data, "customer"),
						currency: resultValue(data, "currency"),
						contract_reference: resultValue(data, "contract_reference"),
					});
				}
			);
			return;
		}

		fetchContextValue(
			f,
			"IPC Calculation",
			targetName,
			["boq_header", "project", "company", "customer", "currency", "commercial_profile"],
			function (data) {
				if (!data) {
					frm._adjustmentContextPrefillKey = null;
					return;
				}
				const context = {
					boq_header: resultValue(data, "boq_header"),
					project: resultValue(data, "project"),
					company: resultValue(data, "company"),
					customer: resultValue(data, "customer"),
					currency: resultValue(data, "currency"),
					contract_reference: "",
				};
				function resolveContractReferenceFromBoqHeader() {
					const boqHeader = context.boq_header;
					if (!boqHeader) {
						applyAdjustmentContext(frm, context);
						return;
					}
					fetchContextValue(
						f,
						"BOQ Header",
						boqHeader,
						["contract_ref"],
						function (boqData) {
							context.contract_reference =
								resultValue(boqData, "contract_ref") || boqHeader;
							applyAdjustmentContext(frm, context);
						}
					);
				}
				const profile = resultValue(data, "commercial_profile");
				if (profile) {
					fetchContextValue(
						f,
						"Contract Commercial Profile",
						profile,
						["contract_reference"],
						function (profileData) {
							context.contract_reference = resultValue(
								profileData,
								"contract_reference"
							);
							if (context.contract_reference) {
								applyAdjustmentContext(frm, context);
								return;
							}
							resolveContractReferenceFromBoqHeader();
						}
					);
					return;
				}
				resolveContractReferenceFromBoqHeader();
			}
		);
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
		onload: function (frm) {
			prefillAdjustmentContext(frm);
		},
		refresh: function (frm) {
			if (isTerminal(frm.doc.status) && typeof frm.set_read_only === "function") {
				frm.set_read_only();
			}
			updateAdjustmentFormGuidance(frm);
			if (typeof frm.is_new === "function" && frm.is_new()) {
				prefillAdjustmentContext(frm);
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
			frm._adjustmentContextPrefillKey = null;
			updateAdjustmentFormGuidance(frm);
			prefillAdjustmentContext(frm);
		},
		original_ipc_calculation: function (frm) {
			prefillAdjustmentContext(frm);
		},
		original_contract_certificate: function (frm) {
			prefillAdjustmentContext(frm);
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
