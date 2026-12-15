// Slice 3C stage one — held-fund release actions. Approval, reservation and settlement
// are service-only; the form merely calls the governed whitelisted endpoints.
frappe.ui.form.on("Contract Held-Fund Release", {
	refresh(frm) {
		if (frm.is_new()) return;
		const status = frm.doc.status || "";
		const call = (method, args, label) => {
			frappe.call({
				method,
				args,
				freeze: true,
				freeze_message: label,
				callback: () => frm.reload_doc(),
			});
		};
		if (status === "Draft" || status === "Pending Finance Verification") {
			frm.add_custom_button(__("Finance Verify"), () =>
				call(
					"construction.api.held_fund_api.verify_held_fund_release",
					{ release_name: frm.doc.name },
					__("Verifying evidence")
				)
			);
		}
		if (status === "Finance Verified") {
			frm.add_custom_button(__("Commercial Approve & Reserve"), () =>
				call(
					"construction.api.held_fund_api.approve_held_fund_release",
					{ release_name: frm.doc.name },
					__("Reserving the tranche")
				)
			);
		}
		if (status === "Approved") {
			frm.add_custom_button(__("Post Settlement"), () => {
				frappe.prompt(
					[
						{
							fieldname: "posting_date",
							fieldtype: "Date",
							label: __("Posting Date"),
							default: frm.doc.posting_date,
							reqd: 1,
						},
						{
							fieldname: "bank_account",
							fieldtype: "Link",
							options: "Account",
							label: __("Bank / Cash Account"),
							default: frm.doc.bank_account,
							depends_on: "eval:doc.settlement_path !== 'Defect Offset' || true",
						},
						{
							fieldname: "offset_expense_account",
							fieldtype: "Link",
							options: "Account",
							label: __("Offset Expense Account"),
							default: frm.doc.offset_expense_account,
						},
					],
					(values) => {
						call(
							"construction.api.held_fund_api.settle_held_fund_release",
							{
								release_name: frm.doc.name,
								posting_date: values.posting_date,
								bank_account: values.bank_account,
								offset_expense_account: values.offset_expense_account,
							},
							__("Posting settlement Journal Entry")
						);
					},
					__("Settle Release")
				);
			});
			frm.add_custom_button(__("Cancel Approval"), () => {
				frappe.prompt(
					[
						{
							fieldname: "reason",
							fieldtype: "Small Text",
							label: __("Reason"),
							reqd: 1,
						},
					],
					(values) =>
						call(
							"construction.api.held_fund_api.cancel_held_fund_release",
							{ release_name: frm.doc.name, reason: values.reason },
							__("Cancelling the reservation")
						),
					__("Cancel Held-Fund Release")
				);
			});
		}
		if (frm.doc.settlement_voucher_no) {
			frm.add_custom_button(__("Open Settlement Voucher"), () => {
				frappe.set_route(
					"Form",
					frm.doc.settlement_voucher_type,
					frm.doc.settlement_voucher_no
				);
			});
		}
	},
});
