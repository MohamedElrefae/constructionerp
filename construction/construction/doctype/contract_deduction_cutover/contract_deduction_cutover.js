(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionDeductionCutoverFormActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const FINANCE_VERIFIER_ROLES = ["Accountant", "Accounts Manager"];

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

		function hasFinanceVerifierRole() {
			const roles = getUserRoles();
			return FINANCE_VERIFIER_ROLES.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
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

		function parseOptionalJson(raw, fieldLabel) {
			const trimmed = String(raw == null ? "" : raw).trim();
			if (!trimmed) {
				return null;
			}
			try {
				return JSON.parse(trimmed);
			} catch (_err) {
				const f = root && root.frappe;
				if (f && typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Invalid JSON"),
						message: __("{0} must be valid JSON.", [fieldLabel]),
						indicator: "red",
					});
				}
				return undefined;
			}
		}

		function isEligibleForCutoverVerification(frm) {
			if (!frm || !frm.doc) {
				return false;
			}
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return false;
			}
			if (frm.doc.status !== "Draft") {
				return false;
			}
			return hasFinanceVerifierRole();
		}

		function buildCutoverSummaryHtml(doc) {
			const currentUser = getCurrentUser();
			let sodWarning = "";
			if (doc.recorded_by && currentUser && doc.recorded_by === currentUser) {
				sodWarning =
					'<div class="alert alert-warning" role="alert">' +
					escapeHtml(
						__(
							"Segregation of Duties notice: You are recorded as the cutover preparer, so Finance verification must be completed by a different Accountant or Accounts Manager."
						)
					) +
					"</div>";
			}
			const infoNote =
				'<div class="alert alert-info" role="note">' +
				escapeHtml(
					__(
						"Assisted deduction schedules require Finance to freeze a two-period Reference Shadow JSON before verification."
					)
				) +
				"</div>";
			return sodWarning + infoNote;
		}

		function openVerifyCutoverDialog(frm) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				if (typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Unsaved Changes"),
						message: __(
							"Please save or discard unsaved changes before verifying this deduction cutover."
						),
						indicator: "orange",
					});
				}
				return;
			}
			const dialog = new f.ui.Dialog({
				title: __("Verify Deduction Cutover — {0}", [frm.doc.name]),
				fields: [
					{
						fieldname: "summary_html",
						fieldtype: "HTML",
						options: buildCutoverSummaryHtml(frm.doc),
					},
					{
						fieldname: "reference_shadow",
						fieldtype: "Code",
						options: "JSON",
						label: __("Reference Shadow JSON (Required for Assisted Mode)"),
					},
				],
				primary_action_label: __("Verify Cutover"),
				primary_action: function (values) {
					const opts = values || {};
					const parsedShadow = parseOptionalJson(
						opts.reference_shadow,
						__("Reference Shadow JSON (Required for Assisted Mode)")
					);
					if (parsedShadow === undefined) {
						return;
					}
					const executeVerify = function () {
						const args = {
							cutover_name: frm.doc.name,
						};
						if (parsedShadow !== null) {
							args.reference_shadow = JSON.stringify(parsedShadow);
						}
						f.call({
							method: "construction.api.ipc_api.verify_deduction_cutover",
							type: "POST",
							freeze: true,
							freeze_message: __("Verifying deduction cutover..."),
							args: args,
							callback: function (r) {
								if (r && r.message) {
									dialog.hide();
									if (typeof f.show_alert === "function") {
										f.show_alert({
											message: __("Deduction cutover Finance verified."),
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
								"Finance verify deduction cutover {0} and freeze its verification hash?",
								[frm.doc.name]
							),
							executeVerify
						);
					} else {
						executeVerify();
					}
				},
			});
			dialog.show();
		}

		function configureCutoverForm(frm) {
			if (!isEligibleForCutoverVerification(frm)) {
				return;
			}
			fetchIpcFlags(function (flags) {
				if (!flags || flags.enable_ipc_certification !== true) {
					return;
				}
				if (typeof frm.add_custom_button !== "function") {
					return;
				}
				frm.add_custom_button(
					__("Verify Deduction Cutover"),
					function () {
						openVerifyCutoverDialog(frm);
					},
					__("Finance")
				);
			});
		}

		const f = root && root.frappe;
		if (f && f.ui && f.ui.form && typeof f.ui.form.on === "function") {
			f.ui.form.on("Contract Deduction Cutover", {
				refresh: function (frm) {
					configureCutoverForm(frm);
				},
			});
		}

		return {
			FINANCE_VERIFIER_ROLES: FINANCE_VERIFIER_ROLES,
			isEligibleForCutoverVerification: isEligibleForCutoverVerification,
			buildCutoverSummaryHtml: buildCutoverSummaryHtml,
			openVerifyCutoverDialog: openVerifyCutoverDialog,
			configureCutoverForm: configureCutoverForm,
		};
	}
);
