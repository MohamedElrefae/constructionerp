(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionIPCContractCertificateListActions = api;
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
						title: translate("Invalid JSON"),
						message: translate("{0} must be valid JSON.", [fieldLabel]),
						indicator: "red",
					});
				}
				return undefined;
			}
		}

		function extractHeaderNames(rows) {
			const seen = Object.create(null);
			const result = [];
			(rows || []).forEach(function (row) {
				const name =
					typeof row === "string"
						? row.trim()
						: String((row && row.boq_header) || "").trim();
				if (name && !seen[name]) {
					seen[name] = true;
					result.push(name);
				}
			});
			return result;
		}

		function routeToCreatedCert(name, labelText) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			const linkHtml =
				'<a href="/app/ipc-contract-certificate/' +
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
				f.set_route("Form", "IPC Contract Certificate", name);
			}
		}

		function lockedHeaderQuery() {
			return { filters: { status: "Locked" } };
		}

		function makeHeadersTableField() {
			return {
				fieldname: "boq_headers",
				fieldtype: "Table",
				label: translate("Member BOQ Headers"),
				cannot_add_rows: false,
				reqd: 1,
				fields: [
					{
						fieldname: "boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: translate("BOQ Header"),
						in_list_view: 1,
						reqd: 1,
						get_query: lockedHeaderQuery,
					},
				],
			};
		}

		function openCreateContractOpeningDialog() {
			const f = root && root.frappe;
			if (!f || !f.ui || typeof f.ui.Dialog !== "function") {
				return;
			}
			const today =
				f.datetime && typeof f.datetime.get_today === "function"
					? f.datetime.get_today()
					: "";
			const dialog = new f.ui.Dialog({
				title: translate("Create Contract Opening Certificate"),
				fields: [
					makeHeadersTableField(),
					{
						fieldname: "lead_boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: translate("Lead BOQ Header (Optional)"),
						get_query: lockedHeaderQuery,
					},
					{
						fieldname: "contract_reference",
						fieldtype: "Data",
						label: translate("Contract Reference (Optional)"),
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
						fieldname: "items_payload_by_header",
						fieldtype: "Code",
						options: "JSON",
						label: translate("Opening Items Payload by Header (JSON)"),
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
				primary_action_label: translate("Create Contract Opening Certificate"),
				primary_action: function (values) {
					const opts = values || {};
					const headers = extractHeaderNames(opts.boq_headers);
					if (!headers.length) {
						f.msgprint({
							title: translate("Missing BOQ Headers"),
							message: translate("Select at least one BOQ Header."),
							indicator: "orange",
						});
						return;
					}
					let itemsPayload = null;
					let summaryPayload = null;
					if (opts.opening_mode === "Historical Opening") {
						itemsPayload = parseOptionalJson(
							opts.items_payload_by_header,
							translate("Opening Items Payload by Header (JSON)")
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
						boq_headers: JSON.stringify(headers),
						opening_date: opts.opening_date,
						opening_reference: opts.opening_reference || null,
						lead_boq_header: opts.lead_boq_header || null,
						contract_reference: opts.contract_reference || null,
					};
					if (itemsPayload !== null) {
						args.items_payload_by_header = JSON.stringify(itemsPayload);
					}
					if (summaryPayload !== null) {
						args.financial_summary_payload = JSON.stringify(summaryPayload);
					}
					f.call({
						method: "construction.api.ipc_api.create_contract_opening_certificate",
						type: "POST",
						freeze: true,
						freeze_message: translate("Creating Contract Opening Certificate..."),
						args: args,
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								routeToCreatedCert(
									r.message.name,
									translate("Created Contract Opening Certificate")
								);
							}
						},
					});
				},
			});
			dialog.show();
		}

		function openPrepareContractCertificateDialog() {
			const f = root && root.frappe;
			if (!f || !f.ui || typeof f.ui.Dialog !== "function") {
				return;
			}
			const today =
				f.datetime && typeof f.datetime.get_today === "function"
					? f.datetime.get_today()
					: "";
			const dialog = new f.ui.Dialog({
				title: translate("Prepare Contract Certificate"),
				fields: [
					makeHeadersTableField(),
					{
						fieldname: "lead_boq_header",
						fieldtype: "Link",
						options: "BOQ Header",
						label: translate("Lead BOQ Header (Optional)"),
						get_query: lockedHeaderQuery,
					},
					{
						fieldname: "contract_reference",
						fieldtype: "Data",
						label: translate("Contract Reference (Optional)"),
					},
					{
						fieldname: "ipc_period_start",
						fieldtype: "Date",
						label: translate("IPC Period Start"),
						reqd: 1,
					},
					{
						fieldname: "ipc_period_end",
						fieldtype: "Date",
						label: translate("IPC Period End"),
						default: today,
						reqd: 1,
					},
					{
						fieldname: "cutoff_date",
						fieldtype: "Date",
						label: translate("Measurement Cutoff Date"),
					},
					{
						fieldname: "cap_at_contract_qty",
						fieldtype: "Check",
						label: translate("Cap at Contract Qty"),
						default: 0,
					},
				],
				primary_action_label: translate("Prepare Contract Certificate"),
				primary_action: function (values) {
					const opts = values || {};
					const headers = extractHeaderNames(opts.boq_headers);
					if (!headers.length) {
						f.msgprint({
							title: translate("Missing BOQ Headers"),
							message: translate("Select at least one BOQ Header."),
							indicator: "orange",
						});
						return;
					}
					f.call({
						method: "construction.api.ipc_api.prepare_contract_certificate",
						type: "POST",
						freeze: true,
						freeze_message: translate("Preparing Contract Certificate..."),
						args: {
							boq_headers: JSON.stringify(headers),
							ipc_period_start: opts.ipc_period_start,
							ipc_period_end: opts.ipc_period_end,
							cutoff_date: opts.cutoff_date || null,
							cap_at_contract_qty: opts.cap_at_contract_qty ? 1 : 0,
							lead_boq_header: opts.lead_boq_header || null,
							contract_reference: opts.contract_reference || null,
						},
						callback: function (r) {
							if (r && r.message && r.message.name) {
								dialog.hide();
								routeToCreatedCert(
									r.message.name,
									translate("Prepared Contract Certificate")
								);
							}
						},
					});
				},
			});
			dialog.show();
		}

		function addListButton(listview, label, handler) {
			if (listview && listview.page && typeof listview.page.add_inner_button === "function") {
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
						addListButton(
							listview,
							translate("Create Contract Opening Certificate"),
							function () {
								openCreateContractOpeningDialog();
							}
						);
					}
					if (hasAnyRole(PREPARER_ROLES)) {
						addListButton(
							listview,
							translate("Prepare Contract Certificate"),
							function () {
								openPrepareContractCertificateDialog();
							}
						);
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
			f.listview_settings["IPC Contract Certificate"] = {
				onload: function (listview) {
					configureListView(listview);
				},
			};
		}

		return {
			OPENING_ROLES: OPENING_ROLES,
			PREPARER_ROLES: PREPARER_ROLES,
			extractHeaderNames: extractHeaderNames,
			openCreateContractOpeningDialog: openCreateContractOpeningDialog,
			openPrepareContractCertificateDialog: openPrepareContractCertificateDialog,
			configureListView: configureListView,
		};
	}
);
