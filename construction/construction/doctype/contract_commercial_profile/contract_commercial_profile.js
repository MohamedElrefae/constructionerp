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
			"Administrator",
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

		function translate(text, args) {
			const fn = root && root.__;
			if (typeof fn === "function") {
				return fn(text, args);
			}
			if (!Array.isArray(args)) {
				return text;
			}
			return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
				return String(args[Number(idx)]);
			});
		}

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
				const msg = translate("{0} must be valid JSON.", [fieldLabel]);
				if (f && typeof f.msgprint === "function") {
					f.msgprint({
						title: translate("Invalid JSON"),
						message: msg,
						indicator: "red",
					});
				}
				return undefined;
			}
		}

		function buildProfileSummaryHtml(doc) {
			const rows = [
				[translate("BOQ Header"), doc.boq_header || "—"],
				[translate("Contract Type"), doc.contract_type || "—"],
				[translate("Customer"), doc.customer || "—"],
				[translate("Currency"), doc.currency || "—"],
				[translate("VAT Regime"), doc.vat_regime || "—"],
				[translate("VAT Withholding Regime"), doc.vat_withholding_regime || "—"],
				[translate("Deduction Mode"), doc.deduction_mode || "—"],
				[translate("Deduction Calculation Mode"), doc.deduction_calculation_mode || "—"],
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
						translate(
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
					message: translate("{0}: {1}", [labelText, linkHtml]),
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
					title: translate("Unsaved Changes"),
					message: translate("Please save your draft changes before activating the profile."),
					indicator: "orange",
				});
				return;
			}
			const dialog = new f.ui.Dialog({
				title: translate("Activate Commercial Profile — {0}", [frm.doc.name]),
				fields: [
					{
						fieldname: "summary_html",
						fieldtype: "HTML",
						options: buildProfileSummaryHtml(frm.doc),
					},
					{
						fieldname: "finance_review",
						fieldtype: "Check",
						label: translate("Record Finance Review"),
						default: 0,
					},
				],
				primary_action_label: translate("Confirm Activation"),
				primary_action: function (values) {
					const opts = values || {};
					f.call({
						method: "construction.api.ipc_api.activate_commercial_profile",
						type: "POST",
						freeze: true,
						freeze_message: translate("Activating Commercial Profile..."),
						args: {
							profile_name: frm.doc.name,
							finance_review: opts.finance_review ? 1 : 0,
						},
						callback: function (r) {
							if (r && r.message) {
								dialog.hide();
								if (typeof f.show_alert === "function") {
									f.show_alert({
										message: translate("Commercial Profile activated."),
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
				title: translate("Create Opening IPC-000"),
				fields: [
					{
						fieldname: "boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: translate("BOQ Header"),
						default: boqHeader || "",
						read_only: 1,
						reqd: 1,
					},
					{
						fieldname: "opening_date",
						fieldtype: "Date",
						label: translate("Opening Date"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "opening_mode",
						fieldtype: "Select",
						label: translate("Opening Mode"),
						options: "Zero Opening\nHistorical Opening",
						default: "Zero Opening",
						reqd: 1,
					},
					{
						fieldname: "opening_reference",
						fieldtype: "Data",
						label: translate("Opening Reference"),
					},
					{
						fieldname: "items_payload",
						fieldtype: "Code",
						options: "JSON",
						label: translate("Opening Items Payload (JSON)"),
						depends_on: "eval:doc.opening_mode=='Historical Opening'",
					},
					{
						fieldname: "financial_summary_payload",
						fieldtype: "Code",
						options: "JSON",
						label: translate("Opening Financial Summary Payload (JSON)"),
						depends_on: "eval:doc.opening_mode=='Historical Opening'",
					},
				],
				primary_action_label: translate("Create Opening IPC-000"),
				primary_action: function (values) {
					const opts = values || {};
					let itemsPayload = null;
					let summaryPayload = null;
					if (opts.opening_mode === "Historical Opening") {
						itemsPayload = parseOptionalJson(
							opts.items_payload,
							translate("Opening Items Payload (JSON)")
						);
						if (itemsPayload === undefined) {
							return;
						}
						summaryPayload = parseOptionalJson(
							opts.financial_summary_payload,
							translate("Opening Financial Summary Payload (JSON)")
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
						freeze_message: translate("Creating Opening IPC-000..."),
						args: args,
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								showCreatedDocAlert(
									"IPC Calculation",
									r.message.name,
									translate("Created Opening IPC-000")
								);
							}
						},
					});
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
				if (frm.doc.approval_state === "Draft" && hasAnyRole(ACTIVATOR_ROLES)) {
					frm.add_custom_button(translate("Activate Profile"), function () {
						openActivateProfileDialog(frm);
					});
				}
				if (
					frm.doc.approval_state === "Active" &&
					frm.doc.boq_header &&
					hasAnyRole(OPENING_ROLES)
				) {
					frm.add_custom_button(
						translate("Create Opening IPC-000"),
						function () {
							openCreateOpeningDialog(frm.doc.boq_header);
						},
						translate("IPC")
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
			buildProfileSummaryHtml: buildProfileSummaryHtml,
			parseOptionalJson: parseOptionalJson,
			openActivateProfileDialog: openActivateProfileDialog,
			openCreateOpeningDialog: openCreateOpeningDialog,
			configureProfileForm: configureProfileForm,
		};
	}
);
