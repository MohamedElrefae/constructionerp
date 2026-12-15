frappe.ui.form.on("Contract LG Reduction Request", {
	refresh(frm) {
		if (frm.is_new() || !["Requested", "Partially Endorsed"].includes(frm.doc.status)) return;
		frm.add_custom_button(
			__("Record Bank Endorsement"),
			() => {
				frappe.prompt(
					[
						{
							fieldname: "amount",
							fieldtype: "Currency",
							label: __("Bank-Endorsed Amount"),
							default: frm.doc.requested_amount - (frm.doc.endorsed_amount || 0),
							reqd: 1,
						},
						{
							fieldname: "bank_reference",
							fieldtype: "Data",
							label: __("Bank Advice Reference"),
							reqd: 1,
						},
						{
							fieldname: "evidence_reference",
							fieldtype: "Data",
							label: __("Evidence Reference"),
							reqd: 1,
						},
						{
							fieldname: "effective_date",
							fieldtype: "Date",
							label: __("Effective Date"),
							default: frappe.datetime.get_today(),
							reqd: 1,
						},
						{
							fieldname: "posting_date",
							fieldtype: "Date",
							label: __("Posting Date"),
							default: frappe.datetime.get_today(),
						},
					],
					(values) => {
						frappe.call({
							method: "construction.api.bank_guarantee_api.endorse_reduction_request",
							args: { request_name: frm.doc.name, ...values },
							callback: () => frm.reload_doc(),
						});
					},
					__("Bank Endorsement")
				);
			},
			__("Actions")
		);
	},
});
