(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionHeldFundReleaseFormActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const FINANCE_VERIFIER_ROLES = ["Accountant", "Accounts Manager"];
		let cachedFlags = undefined;

		const __ =
			root && typeof root.__ === "function"
				? root.__
				: function (text, args) {
						if (!Array.isArray(args)) {
							return text;
						}
						return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
							return String(args[Number(idx)]);
						});
				  };

		function escapeHtml(value) {
			const utils = root && root.frappe && root.frappe.utils;
			if (utils && typeof utils.escape_html === "function") {
				return utils.escape_html(value);
			}
			return String(value == null ? "" : value)
				.replace(/&/g, "&amp;")
				.replace(/</g, "&lt;")
				.replace(/>/g, "&gt;")
				.replace(/"/g, "&quot;")
				.replace(/'/g, "&#39;");
		}

		function getUserRoles() {
			const f = root && root.frappe;
			if (!f) {
				return [];
			}
			if (Array.isArray(f.user_roles)) {
				return f.user_roles;
			}
			if (f.boot && f.boot.user && Array.isArray(f.boot.user.roles)) {
				return f.boot.user.roles;
			}
			return [];
		}

		function hasFinanceVerifierRole() {
			const roles = getUserRoles();
			return FINANCE_VERIFIER_ROLES.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
		}

		function resetFlagCache() {
			cachedFlags = undefined;
		}

		function loadIpcFlags(onResult) {
			if (cachedFlags !== undefined) {
				onResult(cachedFlags);
				return;
			}
			const f = root && root.frappe;
			if (!f || typeof f.call !== "function") {
				onResult(null);
				return;
			}
			f.call({
				method: "construction.api.ipc_api.get_ipc_feature_flags",
				type: "GET",
				callback: function (r) {
					const flags = (r && r.message) || null;
					cachedFlags = flags;
					onResult(flags);
				},
				error: function () {
					onResult(null);
				},
			});
		}

		function getTodayDate() {
			const f = root && root.frappe;
			if (f && f.datetime && typeof f.datetime.get_today === "function") {
				return f.datetime.get_today();
			}
			return new Date().toISOString().slice(0, 10);
		}

		function isEligibleForRetentionLgRetirement(frm) {
			if (!frm || !frm.doc) {
				return false;
			}
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return false;
			}
			if (frm.doc.status !== "Settled" || frm.doc.settlement_state !== "Settled") {
				return false;
			}
			if (Number(frm.doc.lg_cover_reserved || 0) !== 1) {
				return false;
			}
			if (Number(frm.doc.lg_cover_retired || 0) !== 0) {
				return false;
			}
			if (Number(frm.doc.lg_cover_reserved_amount || 0) <= 0) {
				return false;
			}
			if (String(frm.doc.retention_guarantee || "").trim() === "") {
				return false;
			}
			return hasFinanceVerifierRole();
		}

		function buildRetirementSummaryHtml(doc) {
			const rows = [
				[__("Held-Fund Release"), doc.name || "—"],
				[__("Retention Guarantee"), doc.retention_guarantee || "—"],
				[__("Reserved LG Cover"), String(doc.lg_cover_reserved_amount || 0)],
			];
			const bodyRows = rows
				.map(function (pair) {
					return (
						"<tr><th>" +
						escapeHtml(pair[0]) +
						"</th><td>" +
						escapeHtml(pair[1]) +
						"</td></tr>"
					);
				})
				.join("");
			return (
				'<div class="alert alert-info" role="note">' +
				escapeHtml(
					__(
						"Segregation of Duties: Finance/Treasury approver must differ from the release preparer and any named commercial approver."
					)
				) +
				"</div>" +
				'<table class="table table-bordered table-condensed"><tbody>' +
				bodyRows +
				"</tbody></table>"
			);
		}

		function openRetireRetentionCoverDialog(frm) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				if (typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Unsaved Changes"),
						message: __(
							"Please save or discard unsaved form changes before retiring settled retention LG cover."
						),
						indicator: "orange",
					});
				}
				return;
			}

			const fields = [
				{
					fieldname: "summary_html",
					fieldtype: "HTML",
					options: buildRetirementSummaryHtml(frm.doc),
				},
				{
					fieldname: "employer_completion_reference",
					fieldtype: "Data",
					label: __("Employer Completion / DLP Reference"),
					reqd: 1,
				},
				{
					fieldname: "bank_advice_reference",
					fieldtype: "Data",
					label: __("Bank LG Reduction / Return Advice Ref"),
					reqd: 1,
				},
				{
					fieldname: "evidence_reference",
					fieldtype: "Data",
					label: __("Supporting Evidence Reference"),
					reqd: 1,
				},
				{
					fieldname: "retirement_date",
					fieldtype: "Date",
					label: __("Retirement Date"),
					default: getTodayDate(),
					reqd: 1,
				},
				{
					fieldname: "commercial_approver",
					fieldtype: "Link",
					options: "User",
					label: __("Commercial Approver (Optional)"),
				},
				{
					fieldname: "reason",
					fieldtype: "Small Text",
					label: __("Reason / Notes"),
				},
			];

			const dialog = new f.ui.Dialog({
				title: __("Retire Settled Retention LG Cover"),
				fields: fields,
				primary_action_label: __("Retire LG Cover"),
				primary_action: function (values) {
					const completionRef = String(
						(values && values.employer_completion_reference) || ""
					).trim();
					const bankRef = String(
						(values && values.bank_advice_reference) || ""
					).trim();
					const evidenceRef = String(
						(values && values.evidence_reference) || ""
					).trim();
					const retirementDate = String(
						(values && values.retirement_date) || ""
					).trim();
					const commercialApprover = String(
						(values && values.commercial_approver) || ""
					).trim();
					const reasonText = String((values && values.reason) || "").trim();

					if (!completionRef || !bankRef || !evidenceRef || !retirementDate) {
						if (typeof f.msgprint === "function") {
							f.msgprint({
								title: __("Missing Required Fields"),
								message: __(
									"Please enter the employer completion reference, bank advice reference, supporting evidence reference, and retirement date."
								),
								indicator: "orange",
							});
						}
						return;
					}

					const submitRetirement = function () {
						f.call({
							method: "construction.api.bank_guarantee_api.retire_settled_retention_cover",
							type: "POST",
							freeze: true,
							freeze_message: __("Retiring settled retention LG cover..."),
							args: {
								guarantee_name: frm.doc.retention_guarantee,
								release_names: JSON.stringify([frm.doc.name]),
								employer_completion_reference: completionRef,
								bank_advice_reference: bankRef,
								evidence_reference: evidenceRef,
								retirement_date: retirementDate,
								commercial_approver: commercialApprover,
								reason: reasonText,
							},
							callback: function (r) {
								if (typeof dialog.hide === "function") {
									dialog.hide();
								}
								if (r && r.message && typeof f.show_alert === "function") {
									f.show_alert({
										message: __(
											"Retired retention LG cover {0}; remaining reserved cover: {1}",
											[
												String(r.message.retired_amount || "0"),
												String(r.message.reserved_cover_after || "0"),
											]
										),
										indicator: "green",
									});
								}
								if (typeof frm.reload_doc === "function") {
									frm.reload_doc();
								}
							},
						});
					};

					if (typeof f.confirm === "function") {
						f.confirm(
							__(
								"Retire reserved retention LG cover on guarantee {0} for release {1}?",
								[frm.doc.retention_guarantee, frm.doc.name]
							),
							submitRetirement
						);
					} else {
						submitRetirement();
					}
				},
			});
			dialog.show();
		}

		// Slice 3C stage one — held-fund release actions. Approval, reservation and settlement
		// are service-only; the form merely calls the governed whitelisted endpoints.
		if (root && root.frappe && root.frappe.ui && root.frappe.ui.form) {
			root.frappe.ui.form.on("Contract Held-Fund Release", {
				refresh: function (frm) {
					if (frm.is_new()) return;
					const f = root.frappe;
					const status = frm.doc.status || "";
					const call = function (method, args, label) {
						f.call({
							method: method,
							args: args,
							freeze: true,
							freeze_message: label,
							callback: function () {
								frm.reload_doc();
							},
						});
					};
					if (status === "Draft" || status === "Pending Finance Verification") {
						frm.add_custom_button(__("Finance Verify"), function () {
							call(
								"construction.api.held_fund_api.verify_held_fund_release",
								{ release_name: frm.doc.name },
								__("Verifying evidence")
							);
						});
					}
					if (status === "Finance Verified") {
						frm.add_custom_button(__("Commercial Approve & Reserve"), function () {
							call(
								"construction.api.held_fund_api.approve_held_fund_release",
								{ release_name: frm.doc.name },
								__("Reserving the tranche")
							);
						});
					}
					if (status === "Approved") {
						frm.add_custom_button(__("Post Settlement"), function () {
							f.prompt(
								[
									{
										fieldname: "posting_date",
										fieldtype: "Date",
										label: __("Posting Date"),
										default: frm.doc.posting_date,
										reqd: 1,
									},
									{
										fieldname: "bank_account",
										fieldtype: "Link",
										options: "Account",
										label: __("Bank / Cash Account"),
										default: frm.doc.bank_account,
										depends_on:
											"eval:doc.settlement_path !== 'Defect Offset' || true",
									},
									{
										fieldname: "offset_expense_account",
										fieldtype: "Link",
										options: "Account",
										label: __("Offset Expense Account"),
										default: frm.doc.offset_expense_account,
									},
								],
								function (values) {
									call(
										"construction.api.held_fund_api.settle_held_fund_release",
										{
											release_name: frm.doc.name,
											posting_date: values.posting_date,
											bank_account: values.bank_account,
											offset_expense_account: values.offset_expense_account,
										},
										__("Posting settlement Journal Entry")
									);
								},
								__("Settle Release")
							);
						});
						frm.add_custom_button(__("Cancel Approval"), function () {
							f.prompt(
								[
									{
										fieldname: "reason",
										fieldtype: "Small Text",
										label: __("Reason"),
										reqd: 1,
									},
								],
								function (values) {
									call(
										"construction.api.held_fund_api.cancel_held_fund_release",
										{ release_name: frm.doc.name, reason: values.reason },
										__("Cancelling the reservation")
									);
								},
								__("Cancel Held-Fund Release")
							);
						});
					}
					if (frm.doc.settlement_voucher_no) {
						frm.add_custom_button(__("Open Settlement Voucher"), function () {
							f.set_route(
								"Form",
								frm.doc.settlement_voucher_type,
								frm.doc.settlement_voucher_no
							);
						});
					}
					if (isEligibleForRetentionLgRetirement(frm)) {
						loadIpcFlags(function (flags) {
							if (!flags || !flags.enable_ipc_certification) {
								return;
							}
							frm.add_custom_button(
								__("Retire Settled LG Cover"),
								function () {
									openRetireRetentionCoverDialog(frm);
								},
								__("Retention LG")
							);
						});
					}
				},
			});
		}

		return {
			FINANCE_VERIFIER_ROLES: FINANCE_VERIFIER_ROLES,
			isEligibleForRetentionLgRetirement: isEligibleForRetentionLgRetirement,
			openRetireRetentionCoverDialog: openRetireRetentionCoverDialog,
			loadIpcFlags: loadIpcFlags,
			resetFlagCache: resetFlagCache,
		};
	}
);
