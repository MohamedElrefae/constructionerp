// FD-21 F2 shared model standard actions. Approval recomputes the exact 2dp
// unit-plan invariant on the server; a stale basis is refused with a refresh
// prompt. Drafts are ordinary form saves; only the governed action can approve.

frappe.ui.form.on("Location Plan Standard", {
	refresh: function (frm) {
		if (frm.is_new()) {
			return;
		}
		if (frm.doc.status === "Superseded") {
			frm.dashboard.set_headline(
				__("This standard is superseded history. Revise it to create a new Draft.")
			);
		}
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Approve Plan"), function () {
				frappe.confirm(
					__(
						"Approve this shared standard? The applicable unit plans must equal the aggregate quantity exactly."
					),
					function () {
						frappe.call({
							method: "construction.api.location_plan_api.approve_location_plan_standard",
							args: { name: frm.doc.name },
							freeze: true,
							callback: function () {
								frm.reload_doc();
							},
						});
					}
				);
			});
			return;
		}
		frm.add_custom_button(__("Revise Plan"), function () {
			frappe.call({
				method: "construction.api.location_plan_api.revise_location_plan_standard",
				args: { name: frm.doc.name },
				freeze: true,
				callback: function (response) {
					const name = (response.message || {}).name;
					if (name) {
						frappe.set_route("Form", "Location Plan Standard", name);
					}
				},
			});
		});
	},
});
