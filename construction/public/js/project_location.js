// FD-21 Project Location form actions: safe deactivation and governed identity
// correction before first use. Label edits are ordinary form saves and are
// audited server-side.

frappe.ui.form.on("Project Location", {
	refresh: function (frm) {
		if (frm.is_new()) {
			return;
		}
		if (frm.doc.status === "Inactive") {
			frm.dashboard.set_headline(
				__(
					"This unit is inactive; history is preserved. Create a new unit for replacement."
				)
			);
			return;
		}
		if (!frm.doc.is_referenced) {
			frm.add_custom_button(__("Correct Identity"), function () {
				correct_identity(frm);
			});
		}
		frm.add_custom_button(__("Deactivate Unit"), function () {
			deactivate_unit(frm);
		});
	},
});

function correct_identity(frm) {
	frappe.prompt(
		[
			{
				fieldname: "boq_header",
				fieldtype: "Link",
				label: __("BOQ Header"),
				options: "BOQ Header",
				default: frm.doc.boq_header,
				reqd: 1,
			},
			{
				fieldname: "location_code",
				fieldtype: "Data",
				label: __("Location Code"),
				default: frm.doc.location_code,
				reqd: 1,
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
			},
		],
		function (values) {
			frappe.call({
				method: "construction.api.project_location_api.correct_unused_location",
				args: {
					name: frm.doc.name,
					boq_header: values.boq_header,
					location_code: values.location_code,
					reason: values.reason,
				},
				freeze: true,
				callback: function () {
					frm.reload_doc();
				},
			});
		},
		__("Correct Identity"),
		__("Correct")
	);
}

function deactivate_unit(frm) {
	frappe.prompt(
		[
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
			},
			{
				fieldname: "effective_to",
				fieldtype: "Date",
				label: __("Effective To"),
				default: frappe.datetime.get_today(),
			},
		],
		function (values) {
			frappe.call({
				method: "construction.api.project_location_api.deactivate_project_location",
				args: {
					name: frm.doc.name,
					reason: values.reason,
					effective_to: values.effective_to,
				},
				freeze: true,
				callback: function () {
					frm.reload_doc();
				},
			});
		},
		__("Deactivate Unit"),
		__("Deactivate")
	);
}
