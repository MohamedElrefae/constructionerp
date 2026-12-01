(function () {
	const TOLERANCE = 0.001;

	function recomputeTotals(frm) {
		let proposed = 0;
		let overPlanTotal = 0;
		(frm.doc.lines || []).forEach((row) => {
			if (row.action === "Mark Omitted") {
				row.new_planned_qty = 0;
			} else if (row.action === "Keep") {
				row.new_planned_qty = flt(row.previous_planned_qty);
			}
			const effNew = row.action === "Mark Omitted" ? 0 : flt(row.new_planned_qty);
			if (row.action !== "Mark Omitted") {
				proposed += effNew;
			}
			const overPlan = Math.max(0, flt(row.measured_qty_snapshot) - effNew);
			row.over_plan_qty = overPlan;
			overPlanTotal += overPlan;
		});
		const target = flt(frm.doc.target_total_qty);
		frm.set_value("proposed_allocated_qty", proposed);
		frm.set_value("variance_qty", proposed - target);
		frm.set_value("over_plan_warning_qty", overPlanTotal);
		frm.refresh_field("lines");
		renderSummaryBanner(frm);
	}

	function renderSummaryBanner(frm) {
		frm.dashboard.clear_headline();
		const target = flt(frm.doc.target_total_qty);
		const proposed = flt(frm.doc.proposed_allocated_qty);
		const variance = flt(frm.doc.variance_qty);
		const overPlan = flt(frm.doc.over_plan_warning_qty);
		const balanced = Math.abs(variance) <= TOLERANCE;

		const parts = [
			`${__("Effective Planning Quantity")}: ${target}`,
			`${__("Proposed Allocated Qty")}: ${proposed}`,
			`${__("Plan Variance")}: ${variance > 0 ? `+${variance}` : variance}`,
		];
		if (overPlan > TOLERANCE) {
			parts.push(`${__("Over-Plan Warning Qty")}: ${overPlan}`);
		}
		const color =
			frm.doc.status === "Applied"
				? "green"
				: frm.doc.status === "Rejected"
					? "red"
					: balanced
						? overPlan > TOLERANCE
							? "orange"
							: "green"
						: "orange";
		frm.dashboard.set_headline(parts.join(" · "), color);
	}

	frappe.ui.form.on("Stage Plan Revision", {
		refresh(frm) {
			renderSummaryBanner(frm);

			if (frm.doc.status === "Applied" || frm.doc.status === "Rejected") {
				frm.set_read_only();
				return;
			}

			if (!frm.is_new() && frm.doc.status === "Draft") {
				frm.add_custom_button(
					__("Apply Stage Plan Revision"),
					() => {
						if (frm.is_dirty()) {
							frappe.msgprint(__("Please save your draft changes before applying."));
							return;
						}
						frappe.call({
							method: "construction.api.stage_plan_revision_api.apply_stage_plan_revision",
							type: "POST",
							freeze: true,
							args: { name: frm.doc.name },
							callback(r) {
								if (r && r.message && r.message.success) {
									frappe.show_alert({
										message: __("Stage Plan Revision applied atomically."),
										indicator: "green",
									});
									frm.reload_doc();
								}
							},
						});
					}
				).addClass("btn-primary");

				frm.add_custom_button(__("Reject"), () => {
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
								method: "construction.api.stage_plan_revision_api.reject_stage_plan_revision",
								type: "POST",
								freeze: true,
								args: { name: frm.doc.name, reason: values.reason },
								callback() {
									frm.reload_doc();
								},
							});
						},
						__("Reject Stage Plan Revision"),
						__("Reject")
					);
				});
			}
		},
	});

	frappe.ui.form.on("Stage Plan Revision Line", {
		action(frm, cdt, cdn) {
			const row = locals[cdt][cdn];
			if (row.action === "Mark Omitted") {
				frappe.model.set_value(cdt, cdn, "new_planned_qty", 0);
			} else if (row.action === "Keep") {
				frappe.model.set_value(cdt, cdn, "new_planned_qty", flt(row.previous_planned_qty));
			}
			recomputeTotals(frm);
		},
		new_planned_qty(frm) {
			recomputeTotals(frm);
		},
		lines_remove(frm) {
			recomputeTotals(frm);
		},
	});
})();
