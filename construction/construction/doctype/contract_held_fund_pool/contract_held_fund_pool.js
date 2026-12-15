// Slice 3C stage one — held-fund pool actions. All money movement is service-side.
frappe.ui.form.on("Contract Held-Fund Pool", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Reconcile to GL"), () => {
			frappe.call({
				method: "construction.api.held_fund_api.reconcile_held_fund_pool",
				args: { pool_name: frm.doc.name },
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		});
		if (frm.doc.status === "Draft Opening") {
			frm.add_custom_button(__("Finance Verify Opening"), () => {
				frappe.prompt(
					[
						{
							fieldname: "opening_evidence",
							fieldtype: "Data",
							label: __("Private opening evidence file URL"),
							reqd: 1,
						},
					],
					(values) => {
						frappe.call({
							method: "construction.api.held_fund_api.verify_held_fund_pool",
							args: {
								pool_name: frm.doc.name,
								opening_evidence: values.opening_evidence,
							},
							freeze: true,
							callback: () => frm.reload_doc(),
						});
					},
					__("Verify Opening Reconciliation")
				);
			});
		}
		frm.add_custom_button(__("Pool Ledger"), () => {
			frappe.call({
				method: "construction.api.held_fund_api.get_held_fund_pool_ledger",
				args: { pool_name: frm.doc.name },
				callback: (r) => {
					const d = r.message || {};
					frappe.msgprint({
						title: __("Held-Fund Pool Ledger"),
						indicator: "blue",
						message: [
							__("Opening") + ": " + (d.opening_booked_balance || "0"),
							__("Booked") + ": " + (d.booked_withholdings || "0"),
							__("Settled") + ": " + (d.settled_releases || "0"),
							__("Reserved") + ": " + (d.active_reservations || "0"),
							__("Available") + ": " + (d.available_amount || "0"),
							__("GL balance") + ": " + (d.gl_balance || "0"),
							__("Difference") + ": " + (d.reconciliation_difference || "0"),
							__("Certified awaiting booking") +
								": " +
								(d.certified_awaiting_booking || "0"),
						].join("<br>"),
					});
				},
			});
		});
	},
});
