// FD-21 F2 signed unit exception actions. Approval freezes the signed lines;
// apply commits the whole effect (unit deltas, and for a contractual scope
// change the linked BOQ Quantity Revision + Stage Plan Revision) in one
// server-side transaction. A below-accepted/certified deduction stops for
// reconciliation and is never auto-divided.

frappe.ui.form.on("Location Unit Exception", {
	refresh: function (frm) {
		if (frm.is_new()) {
			return;
		}
		const net = flt(frm.doc.net_delta_qty);
		frm.dashboard.add_indicator(
			__("Net Delta Qty") + ": " + format_number(net, null, 2),
			net < 0 ? "orange" : "blue"
		);
		if (frm.doc.status === "Applied") {
			frm.dashboard.set_headline(
				__(
					"This exception is applied; signed unit deltas and linked revisions are immutable."
				)
			);
			return;
		}
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Approve Exception"), function () {
				frappe.call({
					method: "construction.api.location_plan_api.approve_location_unit_exception",
					args: { name: frm.doc.name },
					freeze: true,
					callback: function () {
						frm.reload_doc();
					},
				});
			});
			return;
		}
		frm.add_custom_button(__("Apply Exception"), function () {
			frappe.confirm(
				__(
					"Apply this exception? A contractual scope change will also create linked aggregate revisions."
				),
				function () {
					frappe.call({
						method: "construction.api.location_plan_api.apply_location_unit_exception",
						args: { name: frm.doc.name },
						freeze: true,
						callback: function () {
							frm.reload_doc();
						},
					});
				}
			);
		});
	},
});
