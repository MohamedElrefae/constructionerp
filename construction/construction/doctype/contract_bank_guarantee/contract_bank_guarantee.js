(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionBankGuaranteeFormActions = api;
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
			if (frm.doc.lg_type !== "Retention Guarantee") {
				return false;
			}
			if (Number(frm.doc.reserved_cover_amount || 0) <= 0) {
				return false;
			}
			return hasFinanceVerifierRole();
		}

		function extractUniqueReleaseNames(rows) {
			if (!Array.isArray(rows)) {
				return [];
			}
			const seen = Object.create(null);
			const result = [];
			rows.forEach(function (row) {
				const raw =
					typeof row === "string"
						? row
						: row && row.held_fund_release
						? row.held_fund_release
						: "";
				const cleaned = String(raw).trim();
				if (cleaned && !seen[cleaned]) {
					seen[cleaned] = true;
					result.push(cleaned);
				}
			});
			return result;
		}

		function buildGuaranteeRetirementSummaryHtml(doc) {
			return (
				'<div class="alert alert-info" role="note">' +
				escapeHtml(
					__(
						"Reserved cover ({0}) on guarantee {1} does not establish eligibility on its own. Select settled held-fund releases backed by this guarantee; Segregation of Duties is enforced by the server.",
						[String(doc.reserved_cover_amount || 0), doc.name || "—"]
					)
				) +
				"</div>"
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
					options: buildGuaranteeRetirementSummaryHtml(frm.doc),
				},
				{
					fieldname: "releases",
					fieldtype: "Table",
					label: __("Settled Held-Fund Releases"),
					in_place_edit: true,
					reqd: 1,
					fields: [
						{
							fieldname: "held_fund_release",
							fieldtype: "Link",
							options: "Contract Held-Fund Release",
							label: __("Held-Fund Release"),
							in_list_view: 1,
							reqd: 1,
							get_query: function () {
								return {
									filters: {
										retention_guarantee: frm.doc.name,
										status: "Settled",
										settlement_state: "Settled",
										lg_cover_reserved: 1,
										lg_cover_retired: 0,
									},
								};
							},
						},
					],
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
					const releaseNames = extractUniqueReleaseNames(values && values.releases);
					if (releaseNames.length === 0) {
						if (typeof f.msgprint === "function") {
							f.msgprint({
								title: __("No Releases Selected"),
								message: __(
									"Please select at least one settled held-fund release backed by this guarantee."
								),
								indicator: "orange",
							});
						}
						return;
					}

					const completionRef = String(
						(values && values.employer_completion_reference) || ""
					).trim();
					const bankRef = String((values && values.bank_advice_reference) || "").trim();
					const evidenceRef = String((values && values.evidence_reference) || "").trim();
					const retirementDate = String((values && values.retirement_date) || "").trim();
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
								guarantee_name: frm.doc.name,
								release_names: JSON.stringify(releaseNames),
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
									const retiredCount = Array.isArray(r.message.retired_releases)
										? r.message.retired_releases.length
										: releaseNames.length;
									f.show_alert({
										message: __(
											"Retired retention LG cover {0} across {1} release(s); remaining reserved cover: {2}",
											[
												String(r.message.retired_amount || "0"),
												retiredCount,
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
								"Retire reserved retention LG cover on guarantee {0} for {1} selected release(s)?",
								[frm.doc.name, releaseNames.length]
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

		function bank_event_dialog(frm, event_type) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			const fields = [
				{
					fieldname: "bank_reference",
					fieldtype: "Data",
					label: __("Bank Advice Reference"),
					reqd: 1,
				},
				{
					fieldname: "evidence_reference",
					fieldtype: "Data",
					label: __("Evidence Reference"),
					reqd: 1,
				},
				{
					fieldname: "effective_date",
					fieldtype: "Date",
					label: __("Effective Date"),
					default: getTodayDate(),
					reqd: 1,
				},
				{
					fieldname: "posting_date",
					fieldtype: "Date",
					label: __("Posting Date"),
					default: getTodayDate(),
				},
				{ fieldname: "notes", fieldtype: "Small Text", label: __("Notes") },
			];
			if (event_type === "Issuance") {
				fields.push({
					fieldname: "commission_amount",
					fieldtype: "Currency",
					label: __("Issuance Commission"),
				});
			} else if (event_type === "Quarterly Renewal / Extension") {
				fields.push(
					{
						fieldname: "new_expiry",
						fieldtype: "Date",
						label: __("New Expiry"),
						reqd: 1,
					},
					{
						fieldname: "commission_amount",
						fieldtype: "Currency",
						label: __("Confirmed Commission"),
					}
				);
			} else if (event_type === "Progressive IPC Reduction") {
				fields.push({
					fieldname: "amount",
					fieldtype: "Currency",
					label: __("Bank-Endorsed Reduction"),
					reqd: 1,
				});
			} else if (event_type === "Cash Margin Release") {
				fields.push({
					fieldname: "margin_amount",
					fieldtype: "Currency",
					label: __("Confirmed Margin Refund"),
					reqd: 1,
				});
			} else if (event_type === "Employer Liquidation (Call)") {
				fields.push(
					{
						fieldname: "called_amount",
						fieldtype: "Currency",
						label: __("Called Amount"),
						reqd: 1,
					},
					{
						fieldname: "margin_amount",
						fieldtype: "Currency",
						label: __("Margin Applied from Advice"),
						reqd: 1,
					}
				);
			}
			if (event_type === "Full Release / Return of Original LG") {
				fields.push({
					fieldname: "confirm_full",
					fieldtype: "Check",
					label: __("Confirm the bank returned the original LG"),
				});
			}
			f.prompt(
				fields,
				function (values) {
					if (event_type === "Full Release / Return of Original LG") {
						f.call({
							method: "construction.api.bank_guarantee_api.confirm_return",
							args: {
								guarantee_name: frm.doc.name,
								bank_reference: values.bank_reference,
								evidence_reference: values.evidence_reference,
								effective_date: values.effective_date,
								posting_date: values.posting_date,
							},
							callback: function () {
								frm.reload_doc();
							},
						});
						return;
					}
					f.call({
						method: "construction.api.bank_guarantee_api.post_guarantee_event",
						args: Object.assign(
							{ guarantee_name: frm.doc.name, event_type: event_type },
							values
						),
						callback: function () {
							frm.reload_doc();
						},
					});
				},
				__(event_type)
			);
		}

		if (root && root.frappe && root.frappe.ui && root.frappe.ui.form) {
			root.frappe.ui.form.on("Contract Bank Guarantee", {
				refresh: function (frm) {
					if (frm.is_new()) return;
					const f = root.frappe;
					frm.add_custom_button(__("Exposure Disclosure"), function () {
						f.call({
							method: "construction.api.bank_guarantee_api.get_guarantee_detail",
							type: "GET",
							args: { guarantee_name: frm.doc.name },
							callback: function (r) {
								if (!r.message) return;
								const rows = (r.message.events || []).map(function (e) {
									return [
										e.name,
										e.event_type,
										e.status,
										e.bank_reference,
										format_currency(e.face_after, frm.doc.currency),
										e.journal_entry || "",
									];
								});
								f.msgprint({
									title: __("Bank-Confirmed Event Ledger"),
									message: rows.length
										? '<table class="table table-bordered"><thead><tr><th>' +
										  __("Event") +
										  "</th><th>" +
										  __("Type") +
										  "</th><th>" +
										  __("Status") +
										  "</th><th>" +
										  __("Bank Ref") +
										  "</th><th>" +
										  __("Face After") +
										  "</th><th>" +
										  __("Voucher") +
										  "</th></tr></thead><tbody>" +
										  rows
												.map(function (row) {
													return (
														"<tr>" +
														row
															.map(function (cell) {
																return (
																	"<td>" +
																	escapeHtml(String(cell)) +
																	"</td>"
																);
															})
															.join("") +
														"</tr>"
													);
												})
												.join("") +
										  "</tbody></table>"
										: __("No bank-confirmed events yet."),
								});
							},
						});
					});

					if (frm.doc.status === "Draft") {
						frm.add_custom_button(
							__("Finance Verify & Classify Margin"),
							function () {
								f.prompt(
									[
										{
											fieldname: "margin_account",
											fieldtype: "Link",
											options: "Account",
											label: __("Restricted Margin Account"),
											default: frm.doc.margin_account,
											reqd: 1,
										},
										{
											fieldname: "margin_classification",
											fieldtype: "Select",
											options: ["Current Asset", "Non-current Asset"],
											label: __("Margin Classification"),
											default: frm.doc.margin_classification,
											reqd: 1,
										},
									],
									function (values) {
										f.call({
											method: "construction.api.bank_guarantee_api.verify_contract_bank_guarantee",
											args: Object.assign(
												{ guarantee_name: frm.doc.name },
												values
											),
											callback: function () {
												frm.reload_doc();
											},
										});
									},
									__("Finance Verify")
								);
							},
							__("Finance")
						);
					}

					if (frm.doc.status === "Draft") {
						frm.add_custom_button(
							__("Record Issuance"),
							function () {
								bank_event_dialog(frm, "Issuance");
							},
							__("Bank Events")
						);
					}
					if (
						["Issued", "Partially Reduced", "Extended / Renewed"].includes(
							frm.doc.status
						)
					) {
						frm.add_custom_button(
							__("Renew / Extend"),
							function () {
								bank_event_dialog(frm, "Quarterly Renewal / Extension");
							},
							__("Bank Events")
						);
						frm.add_custom_button(
							__("Bank-Endorsed Reduction"),
							function () {
								bank_event_dialog(frm, "Progressive IPC Reduction");
							},
							__("Bank Events")
						);
						frm.add_custom_button(
							__("Confirmed Margin Refund"),
							function () {
								bank_event_dialog(frm, "Cash Margin Release");
							},
							__("Bank Events")
						);
						frm.add_custom_button(
							__("Full Return"),
							function () {
								bank_event_dialog(frm, "Full Release / Return of Original LG");
							},
							__("Bank Events")
						);
						frm.add_custom_button(
							__("Employer Call"),
							function () {
								bank_event_dialog(frm, "Employer Liquidation (Call)");
							},
							__("Bank Events")
						);
						frm.add_custom_button(
							__("Expiry Reminder (No Release)"),
							function () {
								bank_event_dialog(frm, "Expiry Lapse (No Release)");
							},
							__("Bank Events")
						);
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
								__("Finance")
							);
						});
					}
				},
			});
		}

		return {
			FINANCE_VERIFIER_ROLES: FINANCE_VERIFIER_ROLES,
			isEligibleForRetentionLgRetirement: isEligibleForRetentionLgRetirement,
			extractUniqueReleaseNames: extractUniqueReleaseNames,
			openRetireRetentionCoverDialog: openRetireRetentionCoverDialog,
			loadIpcFlags: loadIpcFlags,
			resetFlagCache: resetFlagCache,
		};
	}
);
