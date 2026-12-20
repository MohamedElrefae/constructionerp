(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionHeldFundPoolFormActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const RELEASE_PREPARER_ROLES = [
			"QS Engineer",
			"Project Manager",
			"Contracts Manager",
			"Construction Owner",
			"Accountant",
			"Accounts Manager",
		];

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

		function hasReleasePreparerRole() {
			const roles = getUserRoles();
			return RELEASE_PREPARER_ROLES.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
		}

		function getTodayDate() {
			const f = root && root.frappe;
			if (f && f.datetime && typeof f.datetime.get_today === "function") {
				return f.datetime.get_today();
			}
			return "";
		}

		function fetchIpcFlags(onResult) {
			const f = root && root.frappe;
			if (!f || typeof f.call !== "function") {
				onResult(null);
				return;
			}
			f.call({
				method: "construction.api.ipc_api.get_ipc_feature_flags",
				type: "GET",
				callback: function (r) {
					onResult((r && r.message) || null);
				},
				error: function () {
					onResult(null);
				},
			});
		}

		function isEligibleForReleaseCreation(frm) {
			if (!frm || !frm.doc) {
				return false;
			}
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return false;
			}
			if (frm.doc.status !== "Active") {
				return false;
			}
			return hasReleasePreparerRole();
		}

		function openCreateHeldFundReleaseDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				if (typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Unsaved Changes"),
						message: __(
							"Please save or discard unsaved form changes before creating a held-fund release."
						),
						indicator: "orange",
					});
				}
				return;
			}
			const today = getTodayDate();
			let dialog = null;
			const syncReleaseAmounts = function (dlg, opts) {
				if (
					!dlg ||
					typeof dlg.get_value !== "function" ||
					typeof dlg.set_value !== "function"
				) {
					return;
				}
				const pathChanged = Boolean(opts && opts.pathChanged);
				const pathVal = String(dlg.get_value("settlement_path") || "Cash Release");
				const releaseNum = Number(dlg.get_value("release_amount") || 0);
				if (!Number.isFinite(releaseNum) || releaseNum <= 0) {
					return;
				}
				if (pathVal === "Defect Offset") {
					const curCash = Number(dlg.get_value("cash_amount") || 0);
					const curOffset = Number(dlg.get_value("offset_amount") || 0);
					if (pathChanged || (curCash === 0 && curOffset === 0) || curOffset === 0) {
						dlg.set_value("offset_amount", releaseNum);
						dlg.set_value("cash_amount", 0);
					}
				} else {
					dlg.set_value("cash_amount", releaseNum);
					dlg.set_value("offset_amount", 0);
				}
			};

			dialog = new f.ui.Dialog({
				title: __("Create Held-Fund Release — {0}", [frm.doc.name]),
				fields: [
					{
						fieldname: "release_reference",
						fieldtype: "Data",
						label: __("Release Reference"),
						reqd: 1,
					},
					{
						fieldname: "idempotency_key",
						fieldtype: "Data",
						label: __("Idempotency Key"),
						description: __(
							"Stable caller key for safe retry without duplicate release creation."
						),
						reqd: 1,
					},
					{
						fieldname: "release_trigger",
						fieldtype: "Select",
						label: __("Release Trigger"),
						options:
							"Initial Handover\nFinal Handover + DLP\nSocial Insurance Clearance\nCustom Multi-Tranche",
						default: "Initial Handover",
						reqd: 1,
					},
					{
						fieldname: "tranche_reference",
						fieldtype: "Data",
						label: __("Tranche Reference"),
						reqd: 1,
					},
					{
						fieldname: "tranche_number",
						fieldtype: "Int",
						label: __("Tranche Number"),
						default: 1,
					},
					{
						fieldname: "settlement_path",
						fieldtype: "Select",
						label: __("Settlement Path"),
						options: "Cash Release\nDefect Offset\nCash Against Retention LG",
						default: "Cash Release",
						reqd: 1,
						onchange: function () {
							syncReleaseAmounts(dialog, { pathChanged: true });
						},
					},
					{
						fieldname: "release_amount",
						fieldtype: "Currency",
						label: __("Release Amount"),
						reqd: 1,
						onchange: function () {
							syncReleaseAmounts(dialog, { pathChanged: false });
						},
					},
					{
						fieldname: "cash_amount",
						fieldtype: "Currency",
						label: __("Cash Amount"),
						default: 0,
						read_only_depends_on: "eval:doc.settlement_path !== 'Defect Offset'",
					},
					{
						fieldname: "offset_amount",
						fieldtype: "Currency",
						label: __("Documented Offset Amount"),
						default: 0,
						depends_on: "eval:doc.settlement_path === 'Defect Offset'",
						mandatory_depends_on: "eval:doc.settlement_path === 'Defect Offset'",
					},
					{
						fieldname: "eligibility_date",
						fieldtype: "Date",
						label: __("Eligibility Date"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "eligibility_reference",
						fieldtype: "Data",
						label: __("Eligibility Reference"),
						reqd: 1,
					},
					{
						fieldname: "posting_date",
						fieldtype: "Date",
						label: __("Posting Date"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "evidence_reference",
						fieldtype: "Data",
						label: __("Supporting Evidence Reference"),
						reqd: 1,
					},
					{
						fieldname: "evidence_date",
						fieldtype: "Date",
						label: __("Evidence Date"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "bank_account",
						fieldtype: "Link",
						options: "Account",
						label: __("Bank / Cash Account"),
						depends_on:
							"eval:doc.settlement_path !== 'Defect Offset' || Number(doc.cash_amount || 0) > 0",
						mandatory_depends_on:
							"eval:doc.settlement_path !== 'Defect Offset' || Number(doc.cash_amount || 0) > 0",
					},
					{
						fieldname: "offset_expense_account",
						fieldtype: "Link",
						options: "Account",
						label: __("Offset Expense Account"),
						depends_on: "eval:doc.settlement_path === 'Defect Offset'",
						mandatory_depends_on: "eval:doc.settlement_path === 'Defect Offset'",
					},
					{
						fieldname: "retention_guarantee",
						fieldtype: "Link",
						options: "Contract Bank Guarantee",
						label: __("Retention Guarantee"),
						depends_on: "eval:doc.settlement_path === 'Cash Against Retention LG'",
						mandatory_depends_on:
							"eval:doc.settlement_path === 'Cash Against Retention LG'",
						get_query: function () {
							return {
								filters: {
									lg_type: "Retention Guarantee",
									company: frm.doc.company,
									project: frm.doc.project,
								},
							};
						},
					},
					{
						fieldname: "supporting_evidence",
						fieldtype: "Attach",
						label: __("Supporting Evidence Attachment (Optional)"),
					},
					{
						fieldname: "notes",
						fieldtype: "Small Text",
						label: __("Notes"),
					},
				],
				primary_action_label: __("Create Release"),
				primary_action: function (values) {
					const opts = values || {};
					const releaseRef = String(opts.release_reference || "").trim();
					const idempotencyKey = String(opts.idempotency_key || "").trim();
					const trancheRef = String(opts.tranche_reference || "").trim();
					const eligibilityRef = String(opts.eligibility_reference || "").trim();
					const evidenceRef = String(opts.evidence_reference || "").trim();
					const eligibilityDate = String(opts.eligibility_date || "").trim();
					const postingDate = String(opts.posting_date || "").trim();
					const evidenceDate = String(opts.evidence_date || "").trim();
					const settlementPath = String(opts.settlement_path || "Cash Release");
					const releaseAmountNum = Number(opts.release_amount || 0);

					if (
						!releaseRef ||
						!idempotencyKey ||
						!trancheRef ||
						!eligibilityRef ||
						!evidenceRef ||
						!eligibilityDate ||
						!postingDate ||
						!evidenceDate
					) {
						if (typeof f.msgprint === "function") {
							f.msgprint({
								title: __("Missing Required Fields"),
								message: __(
									"Please fill in all required release, tranche, eligibility, posting, and evidence fields."
								),
								indicator: "orange",
							});
						}
						return;
					}

					if (!Number.isFinite(releaseAmountNum) || releaseAmountNum <= 0) {
						if (typeof f.msgprint === "function") {
							f.msgprint({
								title: __("Invalid Release Amount"),
								message: __("Release Amount must be greater than zero."),
								indicator: "orange",
							});
						}
						return;
					}

					const hasCashInput =
						opts.cash_amount !== undefined &&
						opts.cash_amount !== null &&
						String(opts.cash_amount).trim() !== "";
					const hasOffsetInput =
						opts.offset_amount !== undefined &&
						opts.offset_amount !== null &&
						String(opts.offset_amount).trim() !== "";
					let cashNum = hasCashInput ? Number(opts.cash_amount) : 0;
					let offsetNum = hasOffsetInput ? Number(opts.offset_amount) : 0;
					if (!Number.isFinite(cashNum) || !Number.isFinite(offsetNum)) {
						if (typeof f.msgprint === "function") {
							f.msgprint({
								title: __("Invalid Split Amounts"),
								message: __(
									"Cash Amount and Documented Offset Amount must be numeric."
								),
								indicator: "orange",
							});
						}
						return;
					}

					const bankAccount = String(opts.bank_account || "").trim();
					const offsetAccount = String(opts.offset_expense_account || "").trim();
					const retentionLg = String(opts.retention_guarantee || "").trim();

					if (settlementPath === "Defect Offset") {
						if (cashNum === 0 && offsetNum === 0) {
							offsetNum = releaseAmountNum;
							cashNum = 0;
						}
						if (
							offsetNum <= 0 ||
							cashNum < 0 ||
							Math.abs(cashNum + offsetNum - releaseAmountNum) > 0.005
						) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Invalid Split Amounts"),
									message: __(
										"Cash Amount plus Documented Offset Amount must equal Release Amount, with a positive offset."
									),
									indicator: "orange",
								});
							}
							return;
						}
						if (!offsetAccount) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Offset Expense Account Required"),
									message: __(
										"Offset Expense Account is required for Defect Offset releases."
									),
									indicator: "orange",
								});
							}
							return;
						}
						if (cashNum > 0 && !bankAccount) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Bank Account Required"),
									message: __(
										"Bank / Cash Account is required when Cash Amount is positive."
									),
									indicator: "orange",
								});
							}
							return;
						}
					} else {
						if (cashNum === 0 && offsetNum === 0) {
							cashNum = releaseAmountNum;
							offsetNum = 0;
						}
						if (offsetNum !== 0 || Math.abs(cashNum - releaseAmountNum) > 0.005) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Invalid Split Amounts"),
									message: __(
										"Cash Amount must equal Release Amount with zero offset for this settlement path."
									),
									indicator: "orange",
								});
							}
							return;
						}
						if (!bankAccount) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Bank Account Required"),
									message: __(
										"Bank / Cash Account is required when Cash Amount is positive."
									),
									indicator: "orange",
								});
							}
							return;
						}
						if (settlementPath === "Cash Against Retention LG" && !retentionLg) {
							if (typeof f.msgprint === "function") {
								f.msgprint({
									title: __("Retention Guarantee Required"),
									message: __(
										"Retention Guarantee is required for Cash Against Retention LG releases."
									),
									indicator: "orange",
								});
							}
							return;
						}
					}

					const executeCreate = function () {
						const args = {
							pool: frm.doc.name,
							release_reference: releaseRef,
							idempotency_key: idempotencyKey,
							release_trigger: String(opts.release_trigger || "Initial Handover"),
							tranche_reference: trancheRef,
							tranche_number: Number(opts.tranche_number || 0),
							settlement_path: settlementPath,
							release_amount: String(opts.release_amount).trim(),
							cash_amount: String(cashNum),
							offset_amount: String(offsetNum),
							eligibility_date: eligibilityDate,
							eligibility_reference: eligibilityRef,
							posting_date: postingDate,
							evidence_reference: evidenceRef,
							evidence_date: evidenceDate,
							notes: String(opts.notes || "").trim(),
						};
						if (bankAccount && (settlementPath !== "Defect Offset" || cashNum > 0)) {
							args.bank_account = bankAccount;
						}
						if (offsetAccount && settlementPath === "Defect Offset") {
							args.offset_expense_account = offsetAccount;
						}
						if (retentionLg && settlementPath === "Cash Against Retention LG") {
							args.retention_guarantee = retentionLg;
						}
						const attachment = String(opts.supporting_evidence || "").trim();
						if (attachment) {
							args.supporting_evidence = attachment;
						}

						f.call({
							method: "construction.api.held_fund_api.create_held_fund_release",
							type: "POST",
							freeze: true,
							freeze_message: __("Creating held-fund release..."),
							args: args,
							callback: function (r) {
								if (r && r.message && r.message.name) {
									dialog.hide();
									if (typeof f.show_alert === "function") {
										f.show_alert({
											message: __("Created Held-Fund Release: {0}", [
												r.message.name,
											]),
											indicator: "green",
										});
									}
									if (typeof f.set_route === "function") {
										f.set_route(
											"Form",
											"Contract Held-Fund Release",
											r.message.name
										);
									}
								}
							},
						});
					};

					if (typeof f.confirm === "function") {
						f.confirm(
							__("Create Draft held-fund release {0} against pool {1}?", [
								releaseRef,
								frm.doc.name,
							]),
							executeCreate
						);
					} else {
						executeCreate();
					}
				},
			});
			dialog.show();
		}

		// Slice 3C stage one — held-fund pool actions. All money movement is service-side.
		if (root && root.frappe && root.frappe.ui && root.frappe.ui.form) {
			root.frappe.ui.form.on("Contract Held-Fund Pool", {
				refresh: function (frm) {
					if (frm.is_new()) return;
					const f = root.frappe;
					frm.add_custom_button(__("Reconcile to GL"), function () {
						f.call({
							method: "construction.api.held_fund_api.reconcile_held_fund_pool",
							args: { pool_name: frm.doc.name },
							freeze: true,
							callback: function () {
								frm.reload_doc();
							},
						});
					});
					if (frm.doc.status === "Draft Opening") {
						frm.add_custom_button(__("Finance Verify Opening"), function () {
							f.prompt(
								[
									{
										fieldname: "opening_evidence",
										fieldtype: "Data",
										label: __("Private opening evidence file URL"),
										reqd: 1,
									},
								],
								function (values) {
									f.call({
										method: "construction.api.held_fund_api.verify_held_fund_pool",
										args: {
											pool_name: frm.doc.name,
											opening_evidence: values.opening_evidence,
										},
										freeze: true,
										callback: function () {
											frm.reload_doc();
										},
									});
								},
								__("Verify Opening Reconciliation")
							);
						});
					}
					frm.add_custom_button(__("Pool Ledger"), function () {
						f.call({
							method: "construction.api.held_fund_api.get_held_fund_pool_ledger",
							type: "GET",
							args: { pool_name: frm.doc.name },
							callback: function (r) {
								const d = r.message || {};
								f.msgprint({
									title: __("Held-Fund Pool Ledger"),
									indicator: "blue",
									message: [
										__("Opening") + ": " + (d.opening_booked_balance || "0"),
										__("Booked") + ": " + (d.booked_withholdings || "0"),
										__("Settled") + ": " + (d.settled_releases || "0"),
										__("Reserved") + ": " + (d.active_reservations || "0"),
										__("Available") + ": " + (d.available_amount || "0"),
										__("GL balance") + ": " + (d.gl_balance || "0"),
										__("Difference") +
											": " +
											(d.reconciliation_difference || "0"),
										__("Certified awaiting booking") +
											": " +
											(d.certified_awaiting_booking || "0"),
									].join("<br>"),
								});
							},
						});
					});
					if (isEligibleForReleaseCreation(frm)) {
						fetchIpcFlags(function (flags) {
							if (!flags || flags.enable_ipc_certification !== true) {
								return;
							}
							frm.add_custom_button(
								__("Create Held-Fund Release"),
								function () {
									openCreateHeldFundReleaseDialog(frm);
								},
								__("Releases")
							);
						});
					}
				},
			});
		}

		return {
			RELEASE_PREPARER_ROLES: RELEASE_PREPARER_ROLES,
			isEligibleForReleaseCreation: isEligibleForReleaseCreation,
			openCreateHeldFundReleaseDialog: openCreateHeldFundReleaseDialog,
		};
	}
);
