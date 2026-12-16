(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionIPCProfileActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const ACTIVATOR_ROLES = [
			"System Manager",
			"Contracts Manager",
			"Accounts Manager",
			"Construction Owner",
		];
		const OPENING_ROLES = [
			"Administrator",
			"System Manager",
			"QS Engineer",
			"Project Manager",
			"Contracts Manager",
			"Construction Owner",
			"Accountant",
			"Accounts Manager",
		];
		const DEDUCTION_ADMIN_ROLES = [
			"Contracts Manager",
			"Construction Owner",
			"Accounts Manager",
			"System Manager",
		];
		const CUTOVER_RECORDER_ROLES = [
			"Accountant",
			"Accounts Manager",
			"Contracts Manager",
			"Construction Owner",
			"System Manager",
		];
		const POOL_CREATOR_ROLES = ["Accounts Manager", "System Manager"];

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

		function getCurrentUser() {
			const f = root && root.frappe;
			if (f && f.session && f.session.user) {
				return f.session.user;
			}
			return "";
		}

		function hasAnyRole(allowedRoles) {
			const roles = getUserRoles();
			return allowedRoles.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
		}

		function parseOptionalJson(raw, fieldLabel) {
			const trimmed = String(raw == null ? "" : raw).trim();
			if (!trimmed) {
				return null;
			}
			try {
				return JSON.parse(trimmed);
			} catch (_err) {
				const f = root && root.frappe;
				const msg = __("{0} must be valid JSON.", [fieldLabel]);
				if (f && typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Invalid JSON"),
						message: msg,
						indicator: "red",
					});
				}
				return undefined;
			}
		}

		function buildProfileSummaryHtml(doc) {
			const rows = [
				[__("BOQ Header"), doc.boq_header || "—"],
				[__("Contract Type"), doc.contract_type || "—"],
				[__("Customer"), doc.customer || "—"],
				[__("Currency"), doc.currency || "—"],
				[__("VAT Regime"), doc.vat_regime || "—"],
				[__("VAT Withholding Regime"), doc.vat_withholding_regime || "—"],
				[__("Deduction Mode"), doc.deduction_mode || "—"],
				[__("Deduction Calculation Mode"), doc.deduction_calculation_mode || "—"],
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
			let warningHtml = "";
			const currentUser = getCurrentUser();
			if (doc.drafted_by && currentUser && doc.drafted_by === currentUser) {
				warningHtml =
					'<div class="alert alert-warning" role="alert">' +
					escapeHtml(
						__(
							"Segregation of Duties notice: You are recorded as the drafter of this profile, so server validation may reject self-activation."
						)
					) +
					"</div>";
			}
			return (
				warningHtml +
				'<table class="table table-bordered table-condensed"><tbody>' +
				bodyRows +
				"</tbody></table>"
			);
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

		function showCreatedDocAlert(doctype, name, labelText) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			const routeSlug = String(doctype).toLowerCase().replace(/\s+/g, "-");
			const linkHtml =
				'<a href="/app/' +
				encodeURIComponent(routeSlug) +
				"/" +
				encodeURIComponent(name) +
				'">' +
				escapeHtml(name) +
				"</a>";
			if (typeof f.show_alert === "function") {
				f.show_alert({
					message: __("{0}: {1}", [labelText, linkHtml]),
					indicator: "green",
				});
			}
			if (typeof f.set_route === "function") {
				f.set_route("Form", doctype, name);
			}
		}

		function openActivateProfileDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				f.msgprint({
					title: __("Unsaved Changes"),
					message: __("Please save your draft changes before activating the profile."),
					indicator: "orange",
				});
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Activate Commercial Profile — {0}", [frm.doc.name]),
				fields: [
					{
						fieldname: "summary_html",
						fieldtype: "HTML",
						options: buildProfileSummaryHtml(frm.doc),
					},
					{
						fieldname: "finance_review",
						fieldtype: "Check",
						label: __("Record Finance Review"),
						default: 0,
					},
				],
				primary_action_label: __("Confirm Activation"),
				primary_action: function (values) {
					const opts = values || {};
					f.call({
						method: "construction.api.ipc_api.activate_commercial_profile",
						type: "POST",
						freeze: true,
						freeze_message: __("Activating Commercial Profile..."),
						args: {
							profile_name: frm.doc.name,
							finance_review: opts.finance_review ? 1 : 0,
						},
						callback: function (r) {
							if (r && r.message) {
								dialog.hide();
								if (typeof f.show_alert === "function") {
									f.show_alert({
										message: __("Commercial Profile activated."),
										indicator: "green",
									});
								}
								if (typeof frm.reload_doc === "function") {
									frm.reload_doc();
								}
							}
						},
					});
				},
			});
			dialog.show();
		}

		function openCreateOpeningDialog(boqHeader) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			const today =
				f.datetime && typeof f.datetime.get_today === "function"
					? f.datetime.get_today()
					: "";
			const dialog = new f.ui.Dialog({
				title: __("Create Opening IPC-000"),
				fields: [
					{
						fieldname: "boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: __("BOQ Header"),
						default: boqHeader || "",
						read_only: 1,
						reqd: 1,
					},
					{
						fieldname: "opening_date",
						fieldtype: "Date",
						label: __("Opening Date"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "opening_mode",
						fieldtype: "Select",
						label: __("Opening Mode"),
						options: "Zero Opening\nHistorical Opening",
						default: "Zero Opening",
						reqd: 1,
					},
					{
						fieldname: "opening_reference",
						fieldtype: "Data",
						label: __("Opening Reference"),
					},
					{
						fieldname: "items_payload",
						fieldtype: "Code",
						options: "JSON",
						label: __("Opening Items Payload (JSON)"),
						depends_on: "eval:doc.opening_mode=='Historical Opening'",
					},
					{
						fieldname: "financial_summary_payload",
						fieldtype: "Code",
						options: "JSON",
						label: __("Opening Financial Summary Payload (JSON)"),
						depends_on: "eval:doc.opening_mode=='Historical Opening'",
					},
				],
				primary_action_label: __("Create Opening IPC-000"),
				primary_action: function (values) {
					const opts = values || {};
					let itemsPayload = null;
					let summaryPayload = null;
					if (opts.opening_mode === "Historical Opening") {
						itemsPayload = parseOptionalJson(
							opts.items_payload,
							__("Opening Items Payload (JSON)")
						);
						if (itemsPayload === undefined) {
							return;
						}
						summaryPayload = parseOptionalJson(
							opts.financial_summary_payload,
							__("Opening Financial Summary Payload (JSON)")
						);
						if (summaryPayload === undefined) {
							return;
						}
					}
					const args = {
						boq_header: opts.boq_header || boqHeader,
						opening_date: opts.opening_date,
						opening_reference: opts.opening_reference || null,
					};
					if (itemsPayload !== null) {
						args.items_payload = JSON.stringify(itemsPayload);
					}
					if (summaryPayload !== null) {
						args.financial_summary_payload = JSON.stringify(summaryPayload);
					}
					f.call({
						method: "construction.api.ipc_api.create_opening_baseline_ipc",
						type: "POST",
						freeze: true,
						freeze_message: __("Creating Opening IPC-000..."),
						args: args,
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								showCreatedDocAlert(
									"IPC Calculation",
									r.message.name,
									__("Created Opening IPC-000")
								);
							}
						},
					});
				},
			});
			dialog.show();
		}

		function isAssistedMode(doc) {
			const mode = String((doc && doc.deduction_calculation_mode) || "").trim();
			return Boolean(mode && mode !== "Manual Verified Summary");
		}

		function getTodayDate() {
			const f = root && root.frappe;
			if (f && f.datetime && typeof f.datetime.get_today === "function") {
				return f.datetime.get_today();
			}
			return "";
		}

		function guardDirtyProfile(frm, messageText) {
			const f = root && root.frappe;
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				if (f && typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Unsaved Changes"),
						message: messageText,
						indicator: "orange",
					});
				}
				return true;
			}
			return false;
		}

		function openCloneDeductionTemplateDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (
				guardDirtyProfile(
					frm,
					__("Please save your draft changes before cloning a deduction template.")
				)
			) {
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Clone Deduction Template"),
				fields: [
					{
						fieldname: "template_name",
						fieldtype: "Link",
						options: "Contract Deduction Template",
						label: __("Deduction Template"),
						reqd: 1,
					},
				],
				primary_action_label: __("Clone Template"),
				primary_action: function (values) {
					const opts = values || {};
					const templateName = String(opts.template_name || "").trim();
					if (!templateName) {
						return;
					}
					const executeClone = function () {
						f.call({
							method: "construction.api.ipc_api.clone_deduction_template",
							type: "POST",
							freeze: true,
							freeze_message: __("Cloning deduction template..."),
							args: {
								profile_name: frm.doc.name,
								template_name: templateName,
							},
							callback: function (r) {
								if (r && r.message) {
									dialog.hide();
									if (typeof f.show_alert === "function") {
										f.show_alert({
											message: __(
												"Deduction template cloned into schedule."
											),
											indicator: "green",
										});
									}
									if (typeof frm.reload_doc === "function") {
										frm.reload_doc();
									}
								}
							},
						});
					};
					if (typeof f.confirm === "function") {
						f.confirm(
							__(
								"Cloning template {0} replaces the current deduction rules table on {1}. Continue?",
								[templateName, frm.doc.name]
							),
							executeClone
						);
					} else {
						executeClone();
					}
				},
			});
			dialog.show();
		}

		function openRecordDeductionCutoverDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (
				guardDirtyProfile(
					frm,
					__("Please save your profile changes before recording a deduction cutover.")
				)
			) {
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Record Deduction Cutover"),
				fields: [
					{
						fieldname: "cutover_reference",
						fieldtype: "Data",
						label: __("Cutover Reference"),
						reqd: 1,
					},
					{
						fieldname: "cutover_date",
						fieldtype: "Date",
						label: __("Cutover Date"),
						default: getTodayDate(),
						reqd: 1,
					},
					{
						fieldname: "source_mode",
						fieldtype: "Select",
						label: __("Source Mode"),
						options: "Legacy Summary\nBooked Balances\nManual",
						default: "Legacy Summary",
						reqd: 1,
					},
					{
						fieldname: "legacy_total",
						fieldtype: "Currency",
						label: __("Legacy Total (Optional)"),
					},
					{
						fieldname: "openings",
						fieldtype: "Code",
						options: "JSON",
						label: __("Rule Openings JSON (Optional)"),
					},
				],
				primary_action_label: __("Record Cutover"),
				primary_action: function (values) {
					const opts = values || {};
					const cutoverRef = String(opts.cutover_reference || "").trim();
					const cutoverDate = String(opts.cutover_date || "").trim();
					const sourceMode = String(opts.source_mode || "Legacy Summary").trim();
					if (!cutoverRef || !cutoverDate) {
						return;
					}
					const parsedOpenings = parseOptionalJson(
						opts.openings,
						__("Rule Openings JSON (Optional)")
					);
					if (parsedOpenings === undefined) {
						return;
					}
					const args = {
						profile_name: frm.doc.name,
						cutover_reference: cutoverRef,
						cutover_date: cutoverDate,
						source_mode: sourceMode,
					};
					if (
						opts.legacy_total !== undefined &&
						opts.legacy_total !== null &&
						String(opts.legacy_total).trim() !== ""
					) {
						args.legacy_total = String(opts.legacy_total).trim();
					}
					if (parsedOpenings !== null) {
						args.openings = JSON.stringify(parsedOpenings);
					}
					f.call({
						method: "construction.api.ipc_api.record_deduction_cutover",
						type: "POST",
						freeze: true,
						freeze_message: __("Recording deduction cutover..."),
						args: args,
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								showCreatedDocAlert(
									"Contract Deduction Cutover",
									r.message.name,
									__("Recorded Deduction Cutover")
								);
							}
						},
					});
				},
			});
			dialog.show();
		}

		function openAttemptAssistedActivationDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (
				guardDirtyProfile(
					frm,
					__("Please save your profile changes before attempting assisted activation.")
				)
			) {
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Attempt Assisted Activation"),
				fields: [
					{
						fieldname: "cutover_name",
						fieldtype: "Link",
						options: "Contract Deduction Cutover",
						label: __("Finance-Verified Cutover (Optional)"),
						get_query: function () {
							return {
								filters: {
									commercial_profile: frm.doc.name,
									status: ["in", ["Finance Verified", "Applied"]],
								},
							};
						},
					},
					{
						fieldname: "reference_shadow",
						fieldtype: "Code",
						options: "JSON",
						label: __("Reference Shadow JSON (Optional)"),
					},
				],
				primary_action_label: __("Run Parity & Activate"),
				primary_action: function (values) {
					const opts = values || {};
					const parsedShadow = parseOptionalJson(
						opts.reference_shadow,
						__("Reference Shadow JSON (Optional)")
					);
					if (parsedShadow === undefined) {
						return;
					}
					const executeActivation = function () {
						const args = {
							profile_name: frm.doc.name,
						};
						const cutoverName = String(opts.cutover_name || "").trim();
						if (cutoverName) {
							args.cutover_name = cutoverName;
						}
						if (parsedShadow !== null) {
							args.reference_shadow = JSON.stringify(parsedShadow);
						}
						f.call({
							method: "construction.api.ipc_api.attempt_assisted_deduction_activation",
							type: "POST",
							freeze: true,
							freeze_message: __("Running deduction cutover parity..."),
							args: args,
							callback: function (r) {
								if (!r || !r.message) {
									return;
								}
								dialog.hide();
								const msg = r.message;
								if (typeof f.show_alert === "function") {
									if (msg.activated) {
										f.show_alert({
											message: __(
												"Assisted deduction schedule activated ({0} period(s) checked).",
												[
													msg.parity && msg.parity.checked !== undefined
														? msg.parity.checked
														: 2,
												]
											),
											indicator: "green",
										});
									} else {
										const mismatches =
											msg.parity && Array.isArray(msg.parity.mismatches)
												? msg.parity.mismatches.length
												: 0;
										f.show_alert({
											message: __(
												"Assisted activation parity failed ({0} mismatch(es)); profile reverted to Manual Verified Summary.",
												[mismatches]
											),
											indicator: "orange",
										});
									}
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
								"Run two-period parity verification and attempt assisted deduction activation for {0}?",
								[frm.doc.name]
							),
							executeActivation
						);
					} else {
						executeActivation();
					}
				},
			});
			dialog.show();
		}

		function openRecoverToManualModeDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (
				guardDirtyProfile(
					frm,
					__("Please save your profile changes before recovering to manual mode.")
				)
			) {
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Recover to Manual Mode"),
				fields: [
					{
						fieldname: "reason",
						fieldtype: "Small Text",
						label: __("Recovery Reason"),
						reqd: 1,
					},
				],
				primary_action_label: __("Recover to Manual"),
				primary_action: function (values) {
					const reason = String((values && values.reason) || "").trim();
					if (!reason) {
						return;
					}
					const executeRecover = function () {
						f.call({
							method: "construction.api.ipc_api.recover_to_manual_mode",
							type: "POST",
							freeze: true,
							freeze_message: __("Recovering profile to manual deduction mode..."),
							args: {
								profile_name: frm.doc.name,
								reason: reason,
							},
							callback: function (r) {
								if (r && r.message) {
									dialog.hide();
									if (typeof f.show_alert === "function") {
										f.show_alert({
											message: __(
												"Profile switched back to Manual Verified Summary."
											),
											indicator: "green",
										});
									}
									if (typeof frm.reload_doc === "function") {
										frm.reload_doc();
									}
								}
							},
						});
					};
					if (typeof f.confirm === "function") {
						f.confirm(
							__(
								"Switch {0} back to Manual Verified Summary while preserving approved IPC history?",
								[frm.doc.name]
							),
							executeRecover
						);
					} else {
						executeRecover();
					}
				},
			});
			dialog.show();
		}

		function openCreateHeldFundPoolsDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (
				guardDirtyProfile(
					frm,
					__("Please save your profile changes before creating held-fund pools.")
				)
			) {
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Create Held-Fund Pools"),
				fields: [
					{
						fieldname: "cutover_name",
						fieldtype: "Link",
						options: "Contract Deduction Cutover",
						label: __("Applied Deduction Cutover"),
						default: frm.doc.deduction_activation_cutover || "",
						reqd: 1,
						get_query: function () {
							return {
								filters: {
									commercial_profile: frm.doc.name,
									status: "Applied",
								},
							};
						},
					},
					{
						fieldname: "opening_as_of_date",
						fieldtype: "Date",
						label: __("Opening As-Of Date (Optional)"),
					},
					{
						fieldname: "openings",
						fieldtype: "Code",
						options: "JSON",
						label: __("Pool Openings JSON (Optional)"),
					},
				],
				primary_action_label: __("Create Pools"),
				primary_action: function (values) {
					const opts = values || {};
					const cutoverName = String(opts.cutover_name || "").trim();
					if (!cutoverName) {
						return;
					}
					const parsedOpenings = parseOptionalJson(
						opts.openings,
						__("Pool Openings JSON (Optional)")
					);
					if (parsedOpenings === undefined) {
						return;
					}
					const executeCreate = function () {
						const args = {
							profile_name: frm.doc.name,
							cutover_name: cutoverName,
						};
						const asOf = String(opts.opening_as_of_date || "").trim();
						if (asOf) {
							args.opening_as_of_date = asOf;
						}
						if (parsedOpenings !== null) {
							args.openings = JSON.stringify(parsedOpenings);
						}
						f.call({
							method: "construction.api.held_fund_api.create_held_fund_pools",
							type: "POST",
							freeze: true,
							freeze_message: __("Creating held-fund pools..."),
							args: args,
							callback: function (r) {
								if (!r || !Array.isArray(r.message)) {
									return;
								}
								dialog.hide();
								const pools = r.message;
								if (typeof f.show_alert === "function") {
									f.show_alert({
										message: __("Created or loaded {0} held-fund pool(s).", [
											pools.length,
										]),
										indicator: "green",
									});
								}
								if (typeof f.set_route === "function") {
									if (pools.length === 1 && pools[0] && pools[0].name) {
										f.set_route(
											"Form",
											"Contract Held-Fund Pool",
											pools[0].name
										);
									} else {
										f.set_route("List", "Contract Held-Fund Pool", {
											commercial_profile: frm.doc.name,
										});
									}
								}
							},
						});
					};
					if (typeof f.confirm === "function") {
						f.confirm(
							__("Create held-fund pools from cutover {0} on profile {1}?", [
								cutoverName,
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

		function configureProfileForm(frm) {
			if (!frm || !frm.doc) {
				return;
			}
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return;
			}
			fetchIpcFlags(function (flags) {
				if (!flags || flags.enable_ipc_certification !== true) {
					return;
				}
				if (typeof frm.add_custom_button !== "function") {
					return;
				}
				const assisted = isAssistedMode(frm.doc);
				if (frm.doc.approval_state === "Draft" && hasAnyRole(ACTIVATOR_ROLES)) {
					frm.add_custom_button(__("Activate Profile"), function () {
						openActivateProfileDialog(frm);
					});
				}
				if (
					frm.doc.approval_state === "Active" &&
					frm.doc.boq_header &&
					hasAnyRole(OPENING_ROLES)
				) {
					frm.add_custom_button(
						__("Create Opening IPC-000"),
						function () {
							openCreateOpeningDialog(frm.doc.boq_header);
						},
						__("IPC")
					);
				}
				if (
					!(frm.doc.approval_state === "Active" && assisted) &&
					hasAnyRole(DEDUCTION_ADMIN_ROLES)
				) {
					frm.add_custom_button(
						__("Clone Deduction Template"),
						function () {
							openCloneDeductionTemplateDialog(frm);
						},
						__("Deductions")
					);
				}
				if (hasAnyRole(CUTOVER_RECORDER_ROLES)) {
					frm.add_custom_button(
						__("Record Deduction Cutover"),
						function () {
							openRecordDeductionCutoverDialog(frm);
						},
						__("Deductions")
					);
				}
				if (assisted && hasAnyRole(DEDUCTION_ADMIN_ROLES)) {
					frm.add_custom_button(
						__("Attempt Assisted Activation"),
						function () {
							openAttemptAssistedActivationDialog(frm);
						},
						__("Deductions")
					);
					frm.add_custom_button(
						__("Recover to Manual Mode"),
						function () {
							openRecoverToManualModeDialog(frm);
						},
						__("Deductions")
					);
				}
				if (
					frm.doc.approval_state === "Active" &&
					assisted &&
					String(frm.doc.deduction_activation_cutover || "").trim() !== "" &&
					hasAnyRole(POOL_CREATOR_ROLES)
				) {
					frm.add_custom_button(
						__("Create Held-Fund Pools"),
						function () {
							openCreateHeldFundPoolsDialog(frm);
						},
						__("Held Funds")
					);
				}
			});
		}

		const f = root && root.frappe;
		if (f && f.ui && f.ui.form && typeof f.ui.form.on === "function") {
			f.ui.form.on("Contract Commercial Profile", {
				refresh: function (frm) {
					configureProfileForm(frm);
				},
			});
		}

		return {
			ACTIVATOR_ROLES: ACTIVATOR_ROLES,
			OPENING_ROLES: OPENING_ROLES,
			DEDUCTION_ADMIN_ROLES: DEDUCTION_ADMIN_ROLES,
			CUTOVER_RECORDER_ROLES: CUTOVER_RECORDER_ROLES,
			POOL_CREATOR_ROLES: POOL_CREATOR_ROLES,
			isAssistedMode: isAssistedMode,
			buildProfileSummaryHtml: buildProfileSummaryHtml,
			parseOptionalJson: parseOptionalJson,
			openActivateProfileDialog: openActivateProfileDialog,
			openCreateOpeningDialog: openCreateOpeningDialog,
			openCloneDeductionTemplateDialog: openCloneDeductionTemplateDialog,
			openRecordDeductionCutoverDialog: openRecordDeductionCutoverDialog,
			openAttemptAssistedActivationDialog: openAttemptAssistedActivationDialog,
			openRecoverToManualModeDialog: openRecoverToManualModeDialog,
			openCreateHeldFundPoolsDialog: openCreateHeldFundPoolsDialog,
			configureProfileForm: configureProfileForm,
		};
	}
);
