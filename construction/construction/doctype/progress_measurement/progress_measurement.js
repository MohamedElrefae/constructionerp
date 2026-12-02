(function () {
	function targetKey(boqItem, boqItemStage) {
		return `${boqItem || ""}::${boqItemStage || ""}`;
	}

	function isUntouchedBlankLine(row) {
		if (!row) return true;
		const hasRemarks = Boolean(row.remarks && String(row.remarks).trim());
		return (
			!row.boq_item &&
			!row.boq_item_stage &&
			Number(row.entered_value || 0) === 0 &&
			!hasRemarks &&
			!row.reference_measurement
		);
	}

	function pruneUntouchedBlankLines(frm) {
		const existingRows = Array.isArray(frm.doc.lines) ? frm.doc.lines : [];
		if (existingRows.length === 0) return [];
		const nonEmptyRows = existingRows.filter((row) => !isUntouchedBlankLine(row));
		if (nonEmptyRows.length === existingRows.length) {
			return nonEmptyRows;
		}
		if (nonEmptyRows.length === 0) {
			if (typeof frm.clear_table === "function") {
				frm.clear_table("lines");
			} else {
				frm.doc.lines = [];
			}
			return [];
		}
		for (const row of existingRows) {
			if (isUntouchedBlankLine(row) && row.doctype && row.name) {
				if (typeof frappe !== "undefined" && frappe.model && frappe.model.clear_doc) {
					frappe.model.clear_doc(row.doctype, row.name);
				}
			}
		}
		nonEmptyRows.forEach((row, index) => {
			row.idx = index + 1;
		});
		frm.doc.lines = nonEmptyRows;
		return nonEmptyRows;
	}

	function mergeBulkStagesIntoForm(frm, fetchedStages) {
		const stages = Array.isArray(fetchedStages) ? fetchedStages : [];
		if (stages.length === 0) {
			frappe.show_alert({
				message: __("No eligible active stages found under this execution location."),
				indicator: "orange",
			});
			return { added: 0, preserved: (frm.doc.lines || []).length };
		}

		const existingRows = pruneUntouchedBlankLines(frm);
		const existingKeys = new Set();
		let preservedExisting = 0;

		for (const row of existingRows) {
			if (row && (row.boq_item || row.boq_item_stage)) {
				existingKeys.add(targetKey(row.boq_item, row.boq_item_stage));
				preservedExisting += 1;
			}
		}

		let added = 0;
		for (const st of stages) {
			const key = targetKey(st.boq_item, st.boq_item_stage);
			if (existingKeys.has(key)) {
				continue;
			}
			const child = frm.add_child("lines", {
				boq_item: st.boq_item,
				boq_structure: st.boq_structure,
				boq_item_stage: st.boq_item_stage,
				execution_node: st.execution_node,
				uom: st.uom,
				entry_mode: st.entry_mode || "Incremental",
				entered_value: 0,
				previous_accepted_qty: st.previous_accepted_qty || 0,
				stage_planned_qty_snapshot: st.stage_planned_qty_snapshot || st.planned_qty || 0,
				source_drawing_revision: st.source_drawing_revision || null,
				pricing_revision_snapshot: st.pricing_revision_snapshot || null,
			});
			if (child) {
				existingKeys.add(key);
				added += 1;
			}
		}

		if (added > 0) {
			frm.refresh_field("lines");
			if (typeof frm.dirty === "function") {
				frm.dirty();
			}
		}

		if (added === 0) {
			frappe.show_alert({
				message: __(
					"All {0} stage(s) for this location are already loaded; existing entries were preserved.",
					[stages.length]
				),
				indicator: "blue",
			});
		} else if (preservedExisting > 0) {
			frappe.show_alert({
				message: __(
					"Loaded {0} new stage(s) for location; preserved {1} existing row(s).",
					[added, preservedExisting]
				),
				indicator: "green",
			});
		} else {
			frappe.show_alert({
				message: __("Loaded {0} stage(s) for location.", [added]),
				indicator: "green",
			});
		}

		return { added, preserved: preservedExisting };
	}

	function formatLocationOptionLabel(node) {
		if (!node) return "";
		const ebs = (node.ebs_code || "").trim();
		const display = (node.path || node.title || node.name || "").trim();
		if (ebs && display) {
			return `${ebs} · ${display}`;
		}
		return display || node.name || "";
	}

	function openExecutionLocationPicker(frm) {
		if (!frm.doc.boq_header) {
			frappe.msgprint(__("Please select a Locked BOQ Header first."));
			return;
		}
		frappe.call({
			method: "construction.api.progress_measurement_api.get_execution_locations_for_filter",
			type: "GET",
			freeze: true,
			args: {
				project: frm.doc.project || "",
				boq_header: frm.doc.boq_header || "",
			},
			callback(r) {
				const nodes = Array.isArray(r && r.message) ? r.message : [];
				if (nodes.length === 0) {
					frappe.show_alert({
						message: __(
							"No eligible active execution locations found for this project."
						),
						indicator: "orange",
					});
					return;
				}
				const titleByName = Object.create(null);
				const escapeFn =
					frappe.utils && typeof frappe.utils.escape_html === "function"
						? frappe.utils.escape_html
						: (s) => String(s);
				const options = [{ label: "", value: "" }].concat(
					nodes.map((node) => {
						titleByName[node.name] = node.title || node.name;
						return {
							label: escapeFn(formatLocationOptionLabel(node)),
							value: node.name,
						};
					})
				);
				const d = new frappe.ui.Dialog({
					title: frm.doc.execution_node_filter
						? __("Change Execution Location")
						: __("Select Execution Location"),
					fields: [
						{
							fieldname: "execution_node",
							fieldtype: "Select",
							label: __("Execution Location"),
							options,
							default: frm.doc.execution_node_filter || "",
							reqd: 1,
						},
					],
					primary_action_label: __("Select Execution Location"),
					primary_action(values) {
						const chosen = ((values && values.execution_node) || "").trim();
						if (!chosen) {
							frappe.msgprint(__("Please select an execution location."));
							return;
						}
						d.hide();
						if (frappe.utils && typeof frappe.utils.add_link_title === "function") {
							frappe.utils.add_link_title(
								"Execution Breakdown Node",
								chosen,
								titleByName[chosen] || chosen
							);
						}
						const setResult = frm.set_value("execution_node_filter", chosen);
						if (setResult && typeof setResult.then === "function") {
							setResult.then(() => {
								frm.refresh_field("execution_node_filter");
							});
						} else {
							frm.refresh_field("execution_node_filter");
						}
					},
				});
				d.show();
			},
		});
	}

	function loadStagesForLocation(frm) {
		if (!frm.doc.boq_header) {
			frappe.msgprint(__("Please select a Locked BOQ Header first."));
			return;
		}
		if (!frm.doc.execution_node_filter) {
			frappe.msgprint(__("Please select an Execution Location Filter first."));
			return;
		}
		frappe.call({
			method: "construction.api.progress_measurement_api.get_stages_for_execution_location",
			type: "GET",
			freeze: true,
			args: {
				boq_header: frm.doc.boq_header,
				execution_node: frm.doc.execution_node_filter,
			},
			callback(r) {
				const payload = (r && r.message) || {};
				mergeBulkStagesIntoForm(frm, payload.stages || []);
			},
		});
	}

	frappe.ui.form.on("Progress Measurement", {
		refresh(frm) {
			if (frm.doc.status && frm.doc.status !== "Draft") {
				frm.set_read_only();
			}

			// Numeric and check controls cannot render a per-row mask reliably.
			// Hide any masked column for this sheet, leaving the period delta visible.
			const grid = frm.fields_dict?.lines?.grid;
			if (grid && typeof grid.toggle_display === "function") {
				for (const field of [
					"previous_accepted_qty",
					"resulting_cumulative_qty",
					"exceeds_approved_scope",
					"entered_value",
				]) {
					const masked = (frm.doc.lines || []).some(
						(line) => line[field] === "XXXXXXXX"
					);
					grid.toggle_display(field, !masked);
				}
			}

			const isDraft = !frm.doc.status || frm.doc.status === "Draft";
			const isRegular =
				!frm.doc.measurement_type || frm.doc.measurement_type === "Regular Period";

			if (isDraft && isRegular) {
				if (typeof frm.set_df_property === "function") {
					frm.set_df_property("execution_node_filter", "read_only", 1);
				}
				frm.add_custom_button(__("Select Execution Location"), () => {
					openExecutionLocationPicker(frm);
				});
				frm.add_custom_button(__("Load Stages for Location"), () => {
					loadStagesForLocation(frm);
				});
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
									message: __(
										"Progress Measurement accepted and rollups updated."
									),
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

			frm.set_query("boq_header", () => {
				const filters = { status: "Locked" };
				if (frm.doc.project) {
					filters.project = frm.doc.project;
				}
				return { filters };
			});
			frm.set_query("execution_node_filter", () => ({
				query: "construction.api.progress_measurement_api.search_execution_location_filter",
				filters: {
					project: frm.doc.project || "",
					boq_header: frm.doc.boq_header || "",
				},
			}));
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
