frappe.ui.form.on("Bank Credit Facility", {
	refresh(frm) {
		if (!frm.is_new()) {
			frm.add_custom_button(__("Refresh Exposure"), () => {
				frappe.call({
					method: "construction.api.bank_guarantee_api.get_facility_capacity",
					type: "GET",
					args: { facility_name: frm.doc.name },
					callback: (r) => {
						if (!r.message) return;
						frm.reload_doc();
						frappe.msgprint({
							title: __("Facility Capacity"),
							message: __("Utilized {0} {1}; available {2} {1}.", [
								format_currency(r.message.utilized_exposure, r.message.currency),
								r.message.currency,
								format_currency(r.message.available_capacity, r.message.currency),
							]),
						});
					},
				});
			});
			if (frm.doc.status === "Draft") {
				frm.add_custom_button(
					__("Activate Facility"),
					() => {
						frappe.prompt(
							[
								{
									fieldname: "total_lg_facility_limit",
									fieldtype: "Currency",
									label: __("Total LG Facility Limit"),
									default: frm.doc.total_lg_facility_limit,
									reqd: 1,
								},
							],
							(values) => {
								frappe.call({
									method: "construction.api.bank_guarantee_api.activate_bank_credit_facility",
									args: {
										facility_name: frm.doc.name,
										total_lg_facility_limit: values.total_lg_facility_limit,
									},
									callback: () => frm.reload_doc(),
								});
							},
							__("Activate Facility"),
							__("Confirm")
						);
					},
					__("Actions")
				);
			}
		}
	},
});
