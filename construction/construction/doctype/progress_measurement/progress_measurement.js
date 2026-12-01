(function () {
	frappe.ui.form.on("Progress Measurement", {
		refresh(frm) {
			if (frm.doc.status && frm.doc.status !== "Draft") {
				frm.set_read_only();
			}

			if (!frm.is_new() && frm.doc.status === "Draft") {
				frm.add_custom_button(__("Submit for QS Review"), () => {
					if (frm.is_dirty()) {
						frappe.msgprint(__("Please save your draft changes before submitting."));
						return;
					}
					frappe.call({
						method: "construction.api.progress_measurement_api.submit_progress_measurement",
						type: "POST",
						freeze: true,
						args: { name: frm.doc.name },
						callback(r) {
							if (r && r.message && r.message.success) {
								frappe.show_alert({
									message: __("Progress Measurement submitted for QS review."),
									indicator: "blue",
								});
								frm.reload_doc();
							}
						},
					});
				}).addClass("btn-primary");
			}

			if (!frm.is_new() && frm.doc.status === "Submitted") {
				frm.add_custom_button(__("Accept Measurement"), () => {
					frappe.call({
						method: "construction.api.progress_measurement_api.accept_progress_measurement",
						type: "POST",
						freeze: true,
						args: { name: frm.doc.name },
						callback(r) {
							if (r && r.message && r.message.success) {
								frappe.show_alert({
									message: __("Progress Measurement accepted and rollups updated."),
									indicator: "green",
								});
								frm.reload_doc();
							}
						},
					});
				}).addClass("btn-primary");

				frm.add_custom_button(__("Reject Measurement"), () => {
					frappe.prompt(
						[
							{
								fieldname: "reason",
								fieldtype: "Small Text",
								label: __("Rejection Reason"),
								reqd: 1,
							},
						],
						(values) => {
							frappe.call({
								method: "construction.api.progress_measurement_api.reject_progress_measurement",
								type: "POST",
								freeze: true,
								args: { name: frm.doc.name, reason: values.reason },
								callback() {
									frm.reload_doc();
								},
							});
						},
						__("Reject Progress Measurement"),
						__("Reject")
					);
				});
			}

			frm.set_query("boq_item", "lines", () => ({
				filters: { boq_header: frm.doc.boq_header || "" },
			}));
			frm.set_query("boq_item_stage", "lines", (_doc, cdt, cdn) => {
				const row = locals[cdt][cdn];
				return {
					filters: {
						boq_item: (row && row.boq_item) || "",
						stage_plan_status: ["!=", "Omitted / Closed"],
					},
				};
			});
			frm.set_query("reference_measurement", "lines", () => ({
				filters: {
					boq_header: frm.doc.boq_header || "",
					status: "Accepted",
				},
			}));
		},
	});
})();
