// FD-21 F1 — controlled roster generation/import from the Desk list view.
// Preview is server-validated; only the returned server-bound token can be
// confirmed, and confirmation is all-or-nothing.

frappe.listview_settings["Project Location"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Generate Roster"), () =>
			open_generate_dialog(listview)
		);
		listview.page.add_inner_button(__("Import Roster"), () => open_import_dialog(listview));
		if (window.ConstructionLocationReport) {
			listview.page.add_inner_button(__("Location Progress Report"), () =>
				window.ConstructionLocationReport.openReportDialog({})
			);
			listview.page.add_inner_button(__("Location Quantity Audit"), () =>
				window.ConstructionLocationReport.openAuditDialog({})
			);
			listview.page.add_inner_button(__("Legacy Location Cutover Dry Run"), () =>
				window.ConstructionLocationReport.openCutoverDialog({})
			);
		}
	},
};

function escape_html(value) {
	return frappe.utils.escape_html(String(value == null ? "" : value));
}

function call_preview(method, args, dialog, listview) {
	return frappe
		.call({ method: method, args: args, freeze: true })
		.then((response) => {
			dialog.hide();
			show_preview(response.message, listview);
		})
		.catch(() => {
			dialog.get_primary_btn().prop("disabled", false);
		});
}

function open_generate_dialog(listview) {
	const dialog = new frappe.ui.Dialog({
		title: __("Generate Roster"),
		fields: [
			{
				fieldname: "project",
				fieldtype: "Link",
				options: "Project",
				label: __("Project"),
				reqd: 1,
			},
			{
				fieldname: "boq_header",
				fieldtype: "Link",
				options: "BOQ Header",
				label: __("BOQ Header"),
				reqd: 1,
				get_query: () => ({
					filters: { project: dialog.get_value("project") },
				}),
			},
			{
				fieldname: "prefix",
				fieldtype: "Data",
				label: __("Model Prefix"),
				description: __("Example: SA"),
				reqd: 1,
			},
			{
				fieldname: "start_number",
				fieldtype: "Int",
				label: __("Start Number"),
				default: 1,
				reqd: 1,
			},
			{ fieldname: "end_number", fieldtype: "Int", label: __("End Number"), reqd: 1 },
			{
				fieldname: "code_padding",
				fieldtype: "Int",
				label: __("Code Padding"),
				default: 3,
			},
			{ fieldname: "actual_villa_start", fieldtype: "Int", label: __("Actual Villa Start") },
			{ fieldname: "zone", fieldtype: "Data", label: __("Zone") },
			{ fieldname: "effective_from", fieldtype: "Date", label: __("Effective From") },
			{ fieldname: "effective_to", fieldtype: "Date", label: __("Effective To") },
		],
		primary_action_label: __("Preview"),
		primary_action(values) {
			dialog.get_primary_btn().prop("disabled", true);
			call_preview(
				"construction.api.project_location_api.preview_generate_locations",
				values,
				dialog,
				listview
			);
		},
	});
	dialog.show();
}

function open_import_dialog(listview) {
	const dialog = new frappe.ui.Dialog({
		title: __("Import Roster"),
		fields: [
			{
				fieldname: "project",
				fieldtype: "Link",
				options: "Project",
				label: __("Project"),
				reqd: 1,
			},
			{
				fieldname: "default_boq_header",
				fieldtype: "Link",
				options: "BOQ Header",
				label: __("BOQ Header"),
				reqd: 1,
				get_query: () => ({
					filters: { project: dialog.get_value("project") },
				}),
			},
			{
				fieldname: "file_format",
				fieldtype: "Select",
				label: __("File Format"),
				options: "CSV\nJSON",
				default: "CSV",
				reqd: 1,
			},
			{
				fieldname: "file_html",
				fieldtype: "HTML",
				options:
					'<input type="file" accept=".csv,.json,text/csv,application/json" class="form-control">',
			},
		],
		primary_action_label: __("Preview"),
		primary_action(values) {
			const input = dialog.$wrapper.find('input[type="file"]')[0];
			const file = input && input.files && input.files[0];
			if (!file) {
				frappe.msgprint(__("Select a CSV or JSON file."));
				return;
			}
			const reader = new FileReader();
			reader.onerror = () => frappe.msgprint(__("The selected file could not be read."));
			reader.onload = () => {
				dialog.get_primary_btn().prop("disabled", true);
				call_preview(
					"construction.api.project_location_api.preview_import_locations",
					{
						project: values.project,
						default_boq_header: values.default_boq_header,
						file_format: values.file_format,
						content: String(reader.result || ""),
					},
					dialog,
					listview
				);
			};
			reader.readAsText(file, "utf-8");
		},
	});
	dialog.show();
}

function show_preview(result, listview) {
	const counts = result.counts || {};
	let message =
		"<p>" +
		__("To create") +
		": <b>" +
		escape_html(counts.to_create) +
		"</b> &nbsp; " +
		__("Unchanged") +
		": <b>" +
		escape_html(counts.unchanged) +
		"</b> &nbsp; " +
		__("Conflicts") +
		": <b>" +
		escape_html(counts.conflicts) +
		"</b></p>";

	if (result.additions && result.additions.length) {
		message +=
			"<table class='table table-condensed'><thead><tr><th>" +
			__("Location Code") +
			"</th><th>" +
			__("Actual Villa No") +
			"</th><th>" +
			__("BOQ Header") +
			"</th></tr></thead><tbody>";
		result.additions.slice(0, 20).forEach((row) => {
			message +=
				"<tr><td>" +
				escape_html(row.location_code) +
				"</td><td>" +
				escape_html(row.actual_villa_no) +
				"</td><td>" +
				escape_html(row.boq_header) +
				"</td></tr>";
		});
		message += "</tbody></table>";
	}
	if (result.conflicts && result.conflicts.length) {
		message +=
			"<table class='table table-condensed'><thead><tr><th>" +
			__("Row") +
			"</th><th>" +
			__("Location Code") +
			"</th><th>" +
			__("Reason") +
			"</th></tr></thead><tbody>";
		result.conflicts.slice(0, 20).forEach((row) => {
			message +=
				"<tr><td>" +
				escape_html(row.row) +
				"</td><td>" +
				escape_html(row.location_code) +
				"</td><td>" +
				escape_html(row.message || row.reason) +
				"</td></tr>";
		});
		message += "</tbody></table>";
	}

	if ((result.counts || {}).conflicts) {
		frappe.msgprint({
			title: __("Roster Preview"),
			indicator: "red",
			message:
				message + "<p>" + __("Conflicts must be resolved before confirming.") + "</p>",
		});
		return;
	}
	if (!(result.counts || {}).to_create) {
		frappe.msgprint({
			title: __("Roster Preview"),
			message: message + "<p>" + __("No additions to create.") + "</p>",
		});
		return;
	}
	frappe.confirm(message, () =>
		commit_preview(result.operation, result.preview_token, listview)
	);
}

function commit_preview(operation, previewToken, listview) {
	const method =
		operation === "import"
			? "construction.api.project_location_api.commit_import_locations"
			: "construction.api.project_location_api.commit_generate_locations";
	frappe
		.call({ method: method, args: { preview_token: previewToken }, freeze: true })
		.then((response) => {
			const created = (response.message || {}).created || 0;
			frappe.show_alert({
				message: __("Roster created") + ": " + created,
				indicator: "green",
			});
			listview.refresh();
		});
}
