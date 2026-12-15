// FD-21 F5 scoped bilingual Desk reporting, quantity audit and read-only
// legacy cutover dry-run entry points.  All authorization and scope filtering
// is performed server-side; this client only renders the scoped payload.

(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionLocationReport = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const __ =
			root && typeof root.__ === "function"
				? root.__
				: function (text, args) {
						if (!Array.isArray(args)) return text;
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

		function rowSubtotalText(row) {
			if (row.accepted_total_qty !== null && row.accepted_total_qty !== undefined) {
				return (
					escapeHtml(row.accepted_total_qty) +
					" " +
					escapeHtml(__("Unit")) +
					" " +
					escapeHtml(row.uom || "")
				);
			}
			const groups = row.totals_by_uom || {};
			const parts = Object.keys(groups)
				.sort()
				.map(function (key) {
					const group = groups[key] || {};
					return (
						escapeHtml(key) +
						": " +
						escapeHtml(group.accepted_total_qty || "0.00") +
						" / " +
						escapeHtml(group.effective_plan_total_qty || "0.00")
					);
				});
			return parts.join(" | ");
		}

		function renderReport(payload) {
			if (!payload) {
				return '<div class="text-muted">' + escapeHtml(__("No data.")) + "</div>";
			}
			const subtotal = payload.subtotal || {};
			const label = __(subtotal.label || "Visible subtotal");
			const complete = payload.complete ? __("Complete view") : __("Visible subtotal only");
			let html = '<div class="ct-f5-report">';
			html += "<h4>" + escapeHtml(__("Location Progress Report")) + "</h4>";
			html +=
				'<p class="text-muted">' +
				escapeHtml(__("Project")) +
				": " +
				escapeHtml(payload.project_name || payload.project || "") +
				" &middot; " +
				escapeHtml(__("Measurement Date")) +
				": " +
				escapeHtml(payload.measurement_date || "") +
				" &middot; " +
				escapeHtml(__("Unit")) +
				": " +
				escapeHtml(payload.uom || "—") +
				"</p>";
			html +=
				'<p class="ct-f5-subtotal-label"><strong>' +
				escapeHtml(label) +
				"</strong> &mdash; " +
				escapeHtml(complete) +
				"</p>";
			if (payload.cross_uom_sum_blocked) {
				html +=
					'<p class="text-warning">' +
					escapeHtml(__("Matrix rows cannot be summed across different UOMs.")) +
					"</p>";
			}
			const byUom = subtotal.by_uom || {};
			const uomKeys = Object.keys(byUom).sort();
			if (uomKeys.length) {
				html += '<ul class="ct-f5-uom-subtotals">';
				uomKeys.forEach(function (key) {
					const bucket = byUom[key] || {};
					html +=
						"<li>" +
						escapeHtml(key) +
						": " +
						escapeHtml(bucket.accepted_total_qty || "0.00") +
						" / " +
						escapeHtml(bucket.effective_plan_total_qty || "0.00") +
						" (" +
						escapeHtml(bucket.executed_percent || "0.00%") +
						")</li>";
				});
				html += "</ul>";
			}
			html +=
				'<p class="text-muted">' +
				escapeHtml(
					__("Page {0}: {1} of {2} rows.", [
						payload.page || 1,
						(payload.rows || []).length,
						payload.row_count || 0,
					])
				) +
				"</p>";
			const rows = payload.rows || [];
			if (!rows.length) {
				html +=
					'<p class="text-muted">' +
					escapeHtml(__("No rows for these filters.")) +
					"</p>";
				html += "</div>";
				return html;
			}
			html +=
				'<div class="table-responsive"><table class="table table-bordered ct-f5-table">';
			html +=
				"<thead><tr>" +
				"<th>" +
				escapeHtml(__("Location Code")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Villa / unit")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Title (English)")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Title (Arabic)")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("BOQ Header")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Accepted Qty")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Effective Plan Qty")) +
				"</th>" +
				"<th>" +
				escapeHtml(__("Executed %")) +
				"</th>" +
				"</tr></thead><tbody>";
			rows.forEach(function (row) {
				html +=
					"<tr>" +
					"<td>" +
					escapeHtml(row.location_code || "") +
					"</td>" +
					"<td>" +
					escapeHtml(row.name || "") +
					"</td>" +
					"<td>" +
					escapeHtml(row.title_en || "") +
					"</td>" +
					'<td dir="rtl">' +
					escapeHtml(row.title_ar || "") +
					"</td>" +
					"<td>" +
					escapeHtml(row.boq_header || "") +
					"</td>" +
					"<td>" +
					rowSubtotalText(row) +
					"</td>" +
					"<td>" +
					escapeHtml(row.effective_plan_total_qty || "") +
					"</td>" +
					"<td>" +
					escapeHtml(row.executed_percent || "") +
					"</td>" +
					"</tr>";
				const details = (row.items || []).map(function (item) {
					const stageParts = (item.stages || []).map(function (stage) {
						const audits = (stage.audit_trail || [])
							.map(function (audit) {
								return (
									escapeHtml(audit.progress_measurement || "") +
									"/" +
									escapeHtml(audit.measurement_line || "") +
									" " +
									escapeHtml(audit.period_qty_delta || "")
								);
							})
							.join(", ");
						return (
							"<span>" +
							escapeHtml(stage.stage_name || stage.stage_code || "") +
							": " +
							escapeHtml(stage.accepted_qty || "0.00") +
							" / " +
							escapeHtml(stage.effective_plan_qty || "0.00") +
							(audits
								? " (" +
								  escapeHtml(__("Progress Measurement")) +
								  " " +
								  audits +
								  ")"
								: "") +
							"</span>"
						);
					});
					return (
						"<div>" +
						escapeHtml(item.boq_item_title || item.boq_item || "") +
						": " +
						stageParts.join(" | ") +
						"</div>"
					);
				});
				if (details.length) {
					html +=
						'<tr class="ct-f5-drilldown"><td colspan="8">' +
						details.join("") +
						"</td></tr>";
				}
			});
			html += "</tbody></table></div>";
			if (payload.aggregate_items && payload.aggregate_items.length) {
				html +=
					'<p class="text-muted">' +
					escapeHtml(__("Aggregate items are not attributed to villas.")) +
					"</p>";
			}
			html += "</div>";
			return html;
		}

		function renderAudit(payload) {
			if (!payload) {
				return '<div class="text-muted">' + escapeHtml(__("No data.")) + "</div>";
			}
			const summary = payload.summary || {};
			let html = '<div class="ct-f5-audit">';
			html += "<h4>" + escapeHtml(__("Location Quantity Audit")) + "</h4>";
			html +=
				'<p class="text-muted">' +
				escapeHtml(__("As-of Date")) +
				": " +
				escapeHtml(payload.as_of_date || "") +
				" &middot; " +
				escapeHtml(__("Visible subtotal")) +
				"</p>";
			html +=
				"<p><strong>" +
				escapeHtml(__("Discrepancies")) +
				": " +
				escapeHtml(summary.discrepancy_count || 0) +
				" &middot; " +
				escapeHtml(__("Precision Exceptions")) +
				": " +
				escapeHtml(summary.precision_exception_count || 0) +
				"</strong></p>";
			const discrepancies = payload.discrepancies || [];
			if (!discrepancies.length) {
				html += '<p class="text-success">' + escapeHtml(__("No discrepancies.")) + "</p>";
			} else {
				html += '<div class="table-responsive"><table class="table table-bordered">';
				html +=
					"<thead><tr><th>" +
					escapeHtml(__("Discrepancy Type")) +
					"</th><th>" +
					escapeHtml(__("BOQ Item")) +
					"</th><th>" +
					escapeHtml(__("BOQ Item Stage")) +
					"</th><th>" +
					escapeHtml(__("Villa / unit")) +
					"</th><th>" +
					escapeHtml(__("Stored Qty")) +
					"</th><th>" +
					escapeHtml(__("Independent Qty")) +
					"</th><th>" +
					escapeHtml(__("Variance")) +
					"</th></tr></thead><tbody>";
				discrepancies.forEach(function (row) {
					html +=
						"<tr><td>" +
						escapeHtml(row.discrepancy_type || "") +
						"</td><td>" +
						escapeHtml(row.boq_item || "") +
						"</td><td>" +
						escapeHtml(row.boq_item_stage || "") +
						"</td><td>" +
						escapeHtml(row.location_code || row.project_location || "") +
						"</td><td>" +
						escapeHtml(row.stored_qty || "") +
						"</td><td>" +
						escapeHtml(row.independent_qty || "") +
						"</td><td>" +
						escapeHtml(row.variance || "") +
						"</td></tr>";
				});
				html += "</tbody></table></div>";
			}
			const exceptions = payload.precision_exceptions || [];
			if (exceptions.length) {
				html +=
					'<p class="text-warning">' +
					escapeHtml(__("Precision Exceptions")) +
					": " +
					escapeHtml(exceptions.length) +
					"</p>";
			}
			html += '<p class="text-muted">' + escapeHtml(__("Read Only")) + "</p>";
			html += "</div>";
			return html;
		}

		function renderCutoverDryRun(payload) {
			if (!payload) {
				return '<div class="text-muted">' + escapeHtml(__("No data.")) + "</div>";
			}
			const inventory = payload.inventory || {};
			const precision = payload.precision_audit || {};
			const blockers = payload.blocking_reasons || [];
			const guidance = payload.rollback_guidance || {};
			let html = '<div class="ct-f5-cutover">';
			html += "<h4>" + escapeHtml(__("Legacy Location Cutover Dry Run")) + "</h4>";
			html +=
				'<div class="alert alert-info">' +
				escapeHtml(__("Read-only dry run. No cutover or data mutation was performed.")) +
				"</div>";
			html +=
				"<p>" +
				escapeHtml(__("Legacy location_ref groups")) +
				": " +
				escapeHtml((inventory.groups || []).length) +
				" &middot; " +
				escapeHtml(__("Approved history lines")) +
				": " +
				escapeHtml(inventory.approved_history_line_count || 0) +
				" &middot; " +
				escapeHtml(__("Precision exceptions")) +
				": " +
				escapeHtml((precision.precision_exceptions || []).length) +
				"</p>";
			html +=
				'<p class="text-muted">' +
				escapeHtml(
					__("Human confirmation and separately signed unit splits are required.")
				) +
				"</p>";
			if (blockers.length) {
				html += '<ul class="text-warning ct-f5-blockers">';
				blockers.forEach(function (reason) {
					html += "<li>" + escapeHtml(reason) + "</li>";
				});
				html += "</ul>";
			}
			if (guidance.steps && guidance.steps.length) {
				html += "<h5>" + escapeHtml(__("Rollback Guidance")) + "</h5><ol>";
				guidance.steps.forEach(function (step) {
					html += "<li>" + escapeHtml(step) + "</li>";
				});
				html += "</ol>";
			}
			html += "</div>";
			return html;
		}

		const GET_METHODS = new Set([
			"construction.api.location_matrix_api.get_location_progress_report",
			"construction.api.location_matrix_api.get_location_quantity_audit",
			"construction.api.location_matrix_api.get_location_cutover_inventory",
			"construction.api.location_matrix_api.get_location_legacy_precision_audit",
		]);

		function callMethod(method, args) {
			const fr = (root && root.frappe) || (typeof frappe !== "undefined" ? frappe : null);
			if (!fr || typeof fr.call !== "function") {
				throw new Error(__("Frappe is unavailable."));
			}
			return fr.call({
				method: method,
				args: args,
				type: GET_METHODS.has(method) ? "GET" : "POST",
			});
		}

		function readField(field) {
			if (!field) return "";
			if (typeof field.get_value === "function") return field.get_value() || "";
			if (field.input && field.input.value !== undefined) return field.input.value || "";
			return "";
		}

		function fieldValue(dialog, name) {
			if (!dialog) return "";
			if (dialog.fields_dict && dialog.fields_dict[name]) {
				return readField(dialog.fields_dict[name]);
			}
			if (typeof dialog.get_value === "function") return dialog.get_value(name) || "";
			return "";
		}

		function openReportDialog(opts) {
			const options = opts || {};
			const fr = (root && root.frappe) || (typeof frappe !== "undefined" ? frappe : null);
			if (!fr || !fr.ui || typeof fr.ui.Dialog !== "function") return null;
			let dialog = null;
			let saving = false;
			const fields = [
				{
					fieldname: "project",
					fieldtype: "Link",
					options: "Project",
					label: __("Project"),
					reqd: 1,
					default: options.project || "",
				},
				{
					fieldname: "boq_header",
					fieldtype: "Link",
					options: "BOQ Header",
					label: __("BOQ Header"),
					default: options.boq_header || "",
				},
				{
					fieldname: "boq_item",
					fieldtype: "Link",
					options: "BOQ Item",
					label: __("BOQ Item"),
				},
				{
					fieldname: "boq_item_stage",
					fieldtype: "Link",
					options: "BOQ Item Stage",
					label: __("BOQ Item Stage"),
				},
				{
					fieldname: "execution_breakdown",
					fieldtype: "Link",
					options: "Execution Breakdown Node",
					label: __("Execution breakdown"),
				},
				{
					fieldname: "project_location",
					fieldtype: "Link",
					options: "Project Location",
					label: __("Villa / unit"),
				},
				{
					fieldname: "measurement_date",
					fieldtype: "Date",
					label: __("Measurement Date"),
				},
				{
					fieldname: "uom",
					fieldtype: "Link",
					options: "UOM",
					label: __("Unit"),
				},
				{
					fieldname: "search",
					fieldtype: "Data",
					label: __("Search"),
				},
				{
					fieldname: "page_size",
					fieldtype: "Int",
					label: __("Page Size"),
					default: 50,
				},
				{ fieldname: "report_html", fieldtype: "HTML" },
			];
			function args() {
				return {
					project: fieldValue(dialog, "project"),
					boq_header: fieldValue(dialog, "boq_header"),
					boq_item: fieldValue(dialog, "boq_item"),
					boq_item_stage: fieldValue(dialog, "boq_item_stage"),
					execution_breakdown: fieldValue(dialog, "execution_breakdown"),
					project_location: fieldValue(dialog, "project_location"),
					measurement_date: fieldValue(dialog, "measurement_date"),
					uom: fieldValue(dialog, "uom"),
					search: fieldValue(dialog, "search"),
					page_size: fieldValue(dialog, "page_size") || 50,
				};
			}
			function renderArea(html) {
				const field = dialog && dialog.fields_dict && dialog.fields_dict.report_html;
				const wrapper =
					(field && field.$wrapper && field.$wrapper[0]) ||
					(field && field.wrapper) ||
					(typeof dialog.$wrapper === "object" && dialog.$wrapper.find
						? dialog.$wrapper.find(".frappe-control[data-fieldname='report_html']")[0]
						: null);
				if (wrapper && typeof wrapper.innerHTML === "string") {
					wrapper.innerHTML = html;
				} else if (field) {
					field.html = html;
				}
				return html;
			}
			function run() {
				const current = args();
				if (!current.project) {
					renderArea(
						'<div class="text-warning">' +
							escapeHtml(__("Select a Project first.")) +
							"</div>"
					);
					return Promise.resolve(null);
				}
				return callMethod(
					"construction.api.location_matrix_api.get_location_progress_report",
					current
				).then(function (response) {
					const payload = response && response.message;
					renderArea(renderReport(payload));
					return payload;
				});
			}
			function exportReport() {
				if (saving) return Promise.resolve(null);
				const current = args();
				if (!current.project) {
					fr.msgprint(__("Select a Project first."));
					return Promise.resolve(null);
				}
				saving = true;
				return callMethod(
					"construction.api.location_matrix_api.export_location_progress_report",
					current
				)
					.then(function (response) {
						saving = false;
						const result = response && response.message;
						if (result && result.file_url) {
							if (root && typeof root.open === "function")
								root.open(result.file_url);
							if (typeof fr.show_alert === "function") {
								fr.show_alert({
									message: __("Location progress report exported."),
									indicator: "green",
								});
							}
						} else if (typeof fr.msgprint === "function") {
							fr.msgprint(__("Export refused."));
						}
						return result;
					})
					.catch(function (err) {
						saving = false;
						if (typeof fr.msgprint === "function") {
							fr.msgprint(__("Export request failed."));
						}
						throw err;
					});
			}
			dialog = new fr.ui.Dialog({
				title: __("Location Progress Report"),
				fields: fields,
				primary_action_label: __("View"),
				primary_action: run,
				secondary_action_label: __("Export"),
				secondary_action: exportReport,
			});
			if (typeof dialog.show === "function") dialog.show();
			return {
				dialog: dialog,
				run: run,
				exportReport: exportReport,
				args: args,
				render: renderReport,
				renderArea: renderArea,
			};
		}

		function openAuditDialog(opts) {
			const options = opts || {};
			const fr = (root && root.frappe) || (typeof frappe !== "undefined" ? frappe : null);
			if (!fr || !fr.ui || typeof fr.ui.Dialog !== "function") return null;
			let dialog = null;
			const fields = [
				{
					fieldname: "project",
					fieldtype: "Link",
					options: "Project",
					label: __("Project"),
					reqd: 1,
					default: options.project || "",
				},
				{
					fieldname: "boq_header",
					fieldtype: "Link",
					options: "BOQ Header",
					label: __("BOQ Header"),
					reqd: 1,
					default: options.boq_header || "",
				},
				{
					fieldname: "boq_item",
					fieldtype: "Link",
					options: "BOQ Item",
					label: __("BOQ Item"),
				},
				{
					fieldname: "boq_item_stage",
					fieldtype: "Link",
					options: "BOQ Item Stage",
					label: __("BOQ Item Stage"),
				},
				{
					fieldname: "execution_breakdown",
					fieldtype: "Link",
					options: "Execution Breakdown Node",
					label: __("Execution breakdown"),
				},
				{
					fieldname: "as_of_date",
					fieldtype: "Date",
					label: __("As-of Date"),
				},
				{ fieldname: "audit_html", fieldtype: "HTML" },
			];
			function args() {
				return {
					project: fieldValue(dialog, "project"),
					boq_header: fieldValue(dialog, "boq_header"),
					boq_item: fieldValue(dialog, "boq_item"),
					boq_item_stage: fieldValue(dialog, "boq_item_stage"),
					execution_breakdown: fieldValue(dialog, "execution_breakdown"),
					as_of_date: fieldValue(dialog, "as_of_date"),
				};
			}
			function renderArea(html) {
				const field = dialog && dialog.fields_dict && dialog.fields_dict.audit_html;
				const wrapper =
					(field && field.$wrapper && field.$wrapper[0]) ||
					(field && field.wrapper) ||
					null;
				if (wrapper && typeof wrapper.innerHTML === "string") wrapper.innerHTML = html;
				else if (field) field.html = html;
				return html;
			}
			function run() {
				const current = args();
				if (!current.project || !current.boq_header) {
					renderArea(
						'<div class="text-warning">' +
							escapeHtml(__("Select a Project and BOQ Header first.")) +
							"</div>"
					);
					return Promise.resolve(null);
				}
				return callMethod(
					"construction.api.location_matrix_api.get_location_quantity_audit",
					current
				).then(function (response) {
					const payload = response && response.message;
					renderArea(renderAudit(payload));
					return payload;
				});
			}
			dialog = new fr.ui.Dialog({
				title: __("Location Quantity Audit"),
				fields: fields,
				primary_action_label: __("Run Audit"),
				primary_action: run,
			});
			if (typeof dialog.show === "function") dialog.show();
			return {
				dialog: dialog,
				run: run,
				args: args,
				render: renderAudit,
				renderArea: renderArea,
			};
		}

		function openCutoverDialog(opts) {
			const options = opts || {};
			const fr = (root && root.frappe) || (typeof frappe !== "undefined" ? frappe : null);
			if (!fr || !fr.ui || typeof fr.ui.Dialog !== "function") return null;
			let dialog = null;
			const fields = [
				{
					fieldname: "project",
					fieldtype: "Link",
					options: "Project",
					label: __("Project"),
					reqd: 1,
					default: options.project || "",
				},
				{
					fieldname: "boq_header",
					fieldtype: "Link",
					options: "BOQ Header",
					label: __("BOQ Header"),
					reqd: 1,
					default: options.boq_header || "",
				},
				{
					fieldname: "as_of_date",
					fieldtype: "Date",
					label: __("As-of Date"),
				},
				{
					fieldname: "mapping_confirmation",
					fieldtype: "Long Text",
					label: __("Human Confirmation JSON"),
				},
				{
					fieldname: "unit_split",
					fieldtype: "Long Text",
					label: __("Signed Unit Split JSON"),
				},
				{
					fieldname: "precision_exceptions",
					fieldtype: "Long Text",
					label: __("Precision Exceptions JSON"),
				},
				{
					fieldname: "parity_evidence",
					fieldtype: "Long Text",
					label: __("Two-Period Parity JSON"),
				},
				{ fieldname: "cutover_html", fieldtype: "HTML" },
			];
			function parseMaybeJson(raw) {
				const text = String(raw == null ? "" : raw).trim();
				if (!text) return null;
				try {
					return JSON.parse(text);
				} catch (_err) {
					if (typeof fr.msgprint === "function") {
						fr.msgprint(__("Invalid JSON input."));
					}
					throw new Error(__("Invalid JSON input."));
				}
			}
			function args() {
				return {
					project: fieldValue(dialog, "project"),
					boq_header: fieldValue(dialog, "boq_header"),
					as_of_date: fieldValue(dialog, "as_of_date"),
					mapping_confirmation: parseMaybeJson(
						fieldValue(dialog, "mapping_confirmation")
					),
					unit_split: parseMaybeJson(fieldValue(dialog, "unit_split")),
					precision_exceptions: parseMaybeJson(
						fieldValue(dialog, "precision_exceptions")
					),
					parity_evidence: parseMaybeJson(fieldValue(dialog, "parity_evidence")),
				};
			}
			function renderArea(html) {
				const field = dialog && dialog.fields_dict && dialog.fields_dict.cutover_html;
				const wrapper =
					(field && field.$wrapper && field.$wrapper[0]) ||
					(field && field.wrapper) ||
					null;
				if (wrapper && typeof wrapper.innerHTML === "string") wrapper.innerHTML = html;
				else if (field) field.html = html;
				return html;
			}
			function run() {
				const current = args();
				if (!current.project || !current.boq_header) {
					renderArea(
						'<div class="text-warning">' +
							escapeHtml(__("Select a Project and BOQ Header first.")) +
							"</div>"
					);
					return Promise.resolve(null);
				}
				return callMethod(
					"construction.api.location_matrix_api.run_location_cutover_dry_run",
					current
				).then(function (response) {
					const payload = response && response.message;
					renderArea(renderCutoverDryRun(payload));
					return payload;
				});
			}
			dialog = new fr.ui.Dialog({
				title: __("Legacy Location Cutover Dry Run"),
				fields: fields,
				primary_action_label: __("Run Dry Run"),
				primary_action: run,
			});
			if (typeof dialog.show === "function") dialog.show();
			return {
				dialog: dialog,
				run: run,
				args: args,
				render: renderCutoverDryRun,
				renderArea: renderArea,
			};
		}

		function unwrap(response) {
			return response && response.message !== undefined ? response.message : response;
		}

		function validateConfirmation(project, boqHeader, confirmation) {
			return callMethod(
				"construction.api.location_matrix_api.validate_location_cutover_confirmation",
				{ project: project, boq_header: boqHeader, confirmation: confirmation }
			).then(unwrap);
		}

		function validateSplit(project, boqHeader, split) {
			return callMethod(
				"construction.api.location_matrix_api.validate_location_cutover_split",
				{
					project: project,
					boq_header: boqHeader,
					split: split,
				}
			).then(unwrap);
		}

		function validatePrecisionExceptions(project, boqHeader, exceptions) {
			return callMethod(
				"construction.api.location_matrix_api.validate_location_cutover_precision_exceptions",
				{ project: project, boq_header: boqHeader, exceptions: exceptions }
			).then(unwrap);
		}

		function comparePeriods(project, boqHeader, evidence, asOfDate) {
			return callMethod(
				"construction.api.location_matrix_api.compare_location_cutover_periods",
				{
					project: project,
					boq_header: boqHeader,
					evidence: evidence,
					as_of_date: asOfDate || "",
				}
			).then(unwrap);
		}

		function renderLegacyPrecisionAudit(payload) {
			if (!payload) {
				return '<div class="text-muted">' + escapeHtml(__("No data.")) + "</div>";
			}
			const issues = payload.precision_exceptions || [];
			const violations = payload.new_precision_violations || [];
			let html = '<div class="ct-f5-precision">';
			html += "<h4>" + escapeHtml(__("Legacy Precision")) + "</h4>";
			html +=
				"<p>" +
				escapeHtml(__("Legacy 3dp read-only rows")) +
				": " +
				escapeHtml((payload.legacy_3dp_read_only || []).length) +
				" &middot; " +
				escapeHtml(__("New 2dp violations")) +
				": " +
				escapeHtml(violations.length) +
				"</p>";
			if (issues.length || violations.length) {
				html += '<ul class="text-warning">';
				issues.concat(violations).forEach(function (row) {
					html +=
						"<li>" +
						escapeHtml(row.measurement_line || "") +
						" " +
						escapeHtml(row.field || "") +
						": " +
						escapeHtml(row.raw_value || "") +
						" (" +
						escapeHtml(row.classification || "") +
						")</li>";
				});
				html += "</ul>";
			}
			html += '<p class="text-muted">' + escapeHtml(__("Read Only")) + "</p></div>";
			return html;
		}

		return {
			translate: __,
			escapeHtml: escapeHtml,
			renderReport: renderReport,
			renderAudit: renderAudit,
			renderCutoverDryRun: renderCutoverDryRun,
			renderLegacyPrecisionAudit: renderLegacyPrecisionAudit,
			openReportDialog: openReportDialog,
			openAuditDialog: openAuditDialog,
			openCutoverDialog: openCutoverDialog,
			validateConfirmation: validateConfirmation,
			validateSplit: validateSplit,
			validatePrecisionExceptions: validatePrecisionExceptions,
			comparePeriods: comparePeriods,
		};
	}
);
