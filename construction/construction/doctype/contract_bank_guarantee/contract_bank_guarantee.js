frappe.ui.form.on("Contract Bank Guarantee", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Exposure Disclosure"), () => {
			frappe.call({
				method: "construction.api.bank_guarantee_api.get_guarantee_detail",
				args: { guarantee_name: frm.doc.name },
				callback: (r) => {
					if (!r.message) return;
					const rows = (r.message.events || []).map((e) => [
						e.name,
						e.event_type,
						e.status,
						e.bank_reference,
						format_currency(e.face_after, frm.doc.currency),
						e.journal_entry || "",
					]);
					frappe.msgprint({
						title: __("Bank-Confirmed Event Ledger"),
						message: rows.length
							? `<table class="table table-bordered"><thead><tr><th>${__(
									"Event"
							  )}</th><th>${__("Type")}</th><th>${__("Status")}</th><th>${__(
									"Bank Ref"
							  )}</th><th>${__("Face After")}</th><th>${__(
									"Voucher"
							  )}</th></tr></thead><tbody>${rows
									.map(
										(row) =>
											`<tr>${row
												.map(
													(cell) =>
														`<td>${frappe.utils.escape_html(
															String(cell)
														)}</td>`
												)
												.join("")}</tr>`
									)
									.join("")}</tbody></table>`
							: __("No bank-confirmed events yet."),
					});
				},
			});
		});

		if (frm.doc.status === "Draft") {
			frm.add_custom_button(
				__("Finance Verify & Classify Margin"),
				() => {
					frappe.prompt(
						[
							{
								fieldname: "margin_account",
								fieldtype: "Link",
								options: "Account",
								label: __("Restricted Margin Account"),
								default: frm.doc.margin_account,
								reqd: 1,
							},
							{
								fieldname: "margin_classification",
								fieldtype: "Select",
								options: ["Current Asset", "Non-current Asset"],
								label: __("Margin Classification"),
								default: frm.doc.margin_classification,
								reqd: 1,
							},
						],
						(values) => {
							frappe.call({
								method: "construction.api.bank_guarantee_api.verify_contract_bank_guarantee",
								args: { guarantee_name: frm.doc.name, ...values },
								callback: () => frm.reload_doc(),
							});
						},
						__("Finance Verify")
					);
				},
				__("Finance")
			);
		}

		if (frm.doc.status === "Draft") {
			frm.add_custom_button(
				__("Record Issuance"),
				() => bank_event_dialog(frm, "Issuance"),
				__("Bank Events")
			);
		}
		if (["Issued", "Partially Reduced", "Extended / Renewed"].includes(frm.doc.status)) {
			frm.add_custom_button(
				__("Renew / Extend"),
				() => bank_event_dialog(frm, "Quarterly Renewal / Extension"),
				__("Bank Events")
			);
			frm.add_custom_button(
				__("Bank-Endorsed Reduction"),
				() => bank_event_dialog(frm, "Progressive IPC Reduction"),
				__("Bank Events")
			);
			frm.add_custom_button(
				__("Confirmed Margin Refund"),
				() => bank_event_dialog(frm, "Cash Margin Release"),
				__("Bank Events")
			);
			frm.add_custom_button(
				__("Full Return"),
				() => bank_event_dialog(frm, "Full Release / Return of Original LG"),
				__("Bank Events")
			);
			frm.add_custom_button(
				__("Employer Call"),
				() => bank_event_dialog(frm, "Employer Liquidation (Call)"),
				__("Bank Events")
			);
			frm.add_custom_button(
				__("Expiry Reminder (No Release)"),
				() => bank_event_dialog(frm, "Expiry Lapse (No Release)"),
				__("Bank Events")
			);
		}
	},
});

function bank_event_dialog(frm, event_type) {
	const fields = [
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
		{ fieldname: "notes", fieldtype: "Small Text", label: __("Notes") },
	];
	if (event_type === "Issuance") {
		fields.push({
			fieldname: "commission_amount",
			fieldtype: "Currency",
			label: __("Issuance Commission"),
		});
	} else if (event_type === "Quarterly Renewal / Extension") {
		fields.push(
			{ fieldname: "new_expiry", fieldtype: "Date", label: __("New Expiry"), reqd: 1 },
			{
				fieldname: "commission_amount",
				fieldtype: "Currency",
				label: __("Confirmed Commission"),
			}
		);
	} else if (event_type === "Progressive IPC Reduction") {
		fields.push({
			fieldname: "amount",
			fieldtype: "Currency",
			label: __("Bank-Endorsed Reduction"),
			reqd: 1,
		});
	} else if (event_type === "Cash Margin Release") {
		fields.push({
			fieldname: "margin_amount",
			fieldtype: "Currency",
			label: __("Confirmed Margin Refund"),
			reqd: 1,
		});
	} else if (event_type === "Employer Liquidation (Call)") {
		fields.push(
			{
				fieldname: "called_amount",
				fieldtype: "Currency",
				label: __("Called Amount"),
				reqd: 1,
			},
			{
				fieldname: "margin_amount",
				fieldtype: "Currency",
				label: __("Margin Applied from Advice"),
				reqd: 1,
			}
		);
	}
	if (event_type === "Full Release / Return of Original LG") {
		fields.push({
			fieldname: "confirm_full",
			fieldtype: "Check",
			label: __("Confirm the bank returned the original LG"),
		});
	}
	frappe.prompt(
		fields,
		(values) => {
			if (event_type === "Full Release / Return of Original LG") {
				frappe.call({
					method: "construction.api.bank_guarantee_api.confirm_return",
					args: {
						guarantee_name: frm.doc.name,
						bank_reference: values.bank_reference,
						evidence_reference: values.evidence_reference,
						effective_date: values.effective_date,
						posting_date: values.posting_date,
					},
					callback: () => frm.reload_doc(),
				});
				return;
			}
			frappe.call({
				method: "construction.api.bank_guarantee_api.post_guarantee_event",
				args: { guarantee_name: frm.doc.name, event_type, ...values },
				callback: () => frm.reload_doc(),
			});
		},
		__(event_type)
	);
}
