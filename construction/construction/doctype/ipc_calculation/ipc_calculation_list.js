(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionIPCCalculationListActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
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
		const PREPARER_ROLES = [
			"Administrator",
			"System Manager",
			"QS Engineer",
			"Project Manager",
			"Contracts Manager",
			"Construction Owner",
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

		function routeToCreatedDoc(doctype, name, labelText) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			const slug = String(doctype).toLowerCase().replace(/\s+/g, "-");
			const linkHtml =
				'<a href="/app/' +
				encodeURIComponent(slug) +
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

		function lockedHeaderQuery() {
			return { filters: { status: "Locked" } };
		}

		function openCreateOpeningDialog() {
			const f = root && root.frappe;
			if (!f || !f.ui || typeof f.ui.Dialog !== "function") {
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
						reqd: 1,
						get_query: lockedHeaderQuery,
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
						boq_header: opts.boq_header,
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
								routeToCreatedDoc(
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

		function openPrepareIpcDialog() {
			const f = root && root.frappe;
			if (!f || !f.ui || typeof f.ui.Dialog !== "function") {
				return;
			}
			const today =
				f.datetime && typeof f.datetime.get_today === "function"
					? f.datetime.get_today()
					: "";
			const dialog = new f.ui.Dialog({
				title: __("Prepare IPC Calculation"),
				fields: [
					{
						fieldname: "boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: __("BOQ Header"),
						reqd: 1,
						get_query: lockedHeaderQuery,
					},
					{
						fieldname: "ipc_period_start",
						fieldtype: "Date",
						label: __("IPC Period Start"),
						reqd: 1,
					},
					{
						fieldname: "ipc_period_end",
						fieldtype: "Date",
						label: __("IPC Period End"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "cutoff_date",
						fieldtype: "Date",
						label: __("Measurement Cutoff Date"),
					},
					{
						fieldname: "cap_at_contract_qty",
						fieldtype: "Check",
						label: __("Cap at Contract Qty"),
						default: 0,
					},
				],
				primary_action_label: __("Prepare IPC Calculation"),
				primary_action: function (values) {
					const opts = values || {};
					f.call({
						method: "construction.api.ipc_api.prepare_ipc_calculation",
						type: "POST",
						freeze: true,
						freeze_message: __("Preparing IPC Calculation..."),
						args: {
							boq_header: opts.boq_header,
							ipc_period_start: opts.ipc_period_start,
							ipc_period_end: opts.ipc_period_end,
							cutoff_date: opts.cutoff_date || null,
							cap_at_contract_qty: opts.cap_at_contract_qty ? 1 : 0,
						},
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								routeToCreatedDoc(
									"IPC Calculation",
									r.message.name,
									__("Prepared IPC Calculation")
								);
							}
						},
					});
				},
			});
			dialog.show();
		}

		function addListButton(listview, label, handler) {
			if (
				listview &&
				listview.page &&
				typeof listview.page.add_inner_button === "function"
			) {
				listview.page.add_inner_button(label, handler);
			}
		}

		function configureListView(listview) {
			const f = root && root.frappe;
			if (!f || typeof f.call !== "function") {
				return;
			}
			f.call({
				method: "construction.api.ipc_api.get_ipc_feature_flags",
				type: "GET",
				callback: function (r) {
					const flags = r && r.message;
					if (!flags || flags.enable_ipc_certification !== true) {
						return;
					}
					if (hasAnyRole(OPENING_ROLES)) {
						addListButton(listview, __("Create Opening IPC-000"), function () {
							openCreateOpeningDialog();
						});
					}
					if (hasAnyRole(PREPARER_ROLES)) {
						addListButton(listview, __("Prepare IPC Calculation"), function () {
							openPrepareIpcDialog();
						});
					}
				},
				error: function () {
					// Fail closed on flag lookup failure.
				},
			});
		}

		const f = root && root.frappe;
		if (f) {
			f.listview_settings = f.listview_settings || {};
			f.listview_settings["IPC Calculation"] = {
				onload: function (listview) {
					configureListView(listview);
				},
			};
		}

		return {
			OPENING_ROLES: OPENING_ROLES,
			PREPARER_ROLES: PREPARER_ROLES,
			openCreateOpeningDialog: openCreateOpeningDialog,
			openPrepareIpcDialog: openPrepareIpcDialog,
			configureListView: configureListView,
		};
	}
);
