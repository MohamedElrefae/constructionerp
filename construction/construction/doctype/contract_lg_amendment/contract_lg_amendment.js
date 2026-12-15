frappe.ui.form.on("Contract LG Amendment", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Posted") return;
		frm.add_custom_button(
			__("Reverse Event"),
			() => {
				frappe.prompt(
					[
						{
							fieldname: "reason",
							fieldtype: "Small Text",
							label: __("Reversal Reason"),
							reqd: 1,
						},
					],
					(values) => {
						frappe.call({
							method: "construction.api.bank_guarantee_api.reverse_guarantee_event",
							args: { event_name: frm.doc.name, reason: values.reason },
							callback: () => frm.reload_doc(),
						});
					},
					__("Reverse Guarantee Event")
				);
			},
			__("Actions")
		);
	},
});
