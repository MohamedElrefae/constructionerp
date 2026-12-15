// FD-21 F3 governed Location Measurement Policy actions. Draft proposals are
// approved by Commercial/Contracts through the server service; Active policies
// are withdrawn through the governed endpoint so F1 suspension preserves
// scoped history.

(function () {
	if (typeof frappe === "undefined" || !frappe.ui || !frappe.ui.form) {
		return;
	}
	frappe.ui.form.on("Location Measurement Policy", {
		refresh: function (frm) {
			if (frm.is_new()) return;
			if (frm.doc.status === "Draft") {
				frm.add_custom_button(__("Approve Policy"), function () {
					frappe.call({
						method: "construction.api.location_matrix_api.approve_location_measurement_policy",
						type: "POST",
						freeze: true,
						args: { name: frm.doc.name },
						callback: function () {
							frm.reload_doc();
						},
					});
				});
				return;
			}
			if (frm.doc.status === "Active") {
				frm.add_custom_button(__("Withdraw Policy"), function () {
					frappe.confirm(
						__(
							"Withdraw this policy? Governed location history remains readable, but new work may be suspended."
						),
						function () {
							frappe.call({
								method: "construction.api.location_matrix_api.withdraw_location_measurement_policy",
								type: "POST",
								freeze: true,
								args: { name: frm.doc.name },
								callback: function () {
									frm.reload_doc();
								},
							});
						}
					);
				});
			}
		},
	});
})();
