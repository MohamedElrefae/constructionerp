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

	const RAW_ENTRY_MODES = [
		"Incremental",
		"Cumulative",
		"Percent of Item Planned",
		"Percent of Stage Planned",
		"Percent of Unit Item Plan",
		"Percent of Unit Stage Plan",
	];

	const capturedEnteredValueRaw = Object.create(null);

	function nodeAttribute(node, name) {
		if (!node) return "";
		if (typeof node.getAttribute === "function") {
			const value = node.getAttribute(name);
			if (value !== null && value !== undefined) return String(value);
		}
		const dataset = node.dataset || {};
		const key = String(name || "")
			.replace(/^data-/, "")
			.replace(/-([a-z])/g, (_match, char) => char.toUpperCase());
		if (dataset[key] !== undefined && dataset[key] !== null) return String(dataset[key]);
		return "";
	}

	function nodeHasClass(node, className) {
		if (!node) return false;
		if (node.classList && typeof node.classList.contains === "function") {
			return node.classList.contains(className);
		}
		return (
			String(node.className || "")
				.split(/\s+/)
				.indexOf(className) !== -1
		);
	}

	function findAncestorNode(node, predicate) {
		let current = node;
		let guard = 0;
		while (current && guard < 100) {
			if (predicate(current)) return current;
			current = current.parentNode || current.parent || null;
			guard += 1;
		}
		return null;
	}

	function captureGridEnteredValueRaw(event) {
		const target = event && event.target;
		if (!target) return;
		const control = findAncestorNode(
			target,
			(node) => nodeAttribute(node, "data-fieldname") === "entered_value"
		);
		if (!control) return;
		const rowNode = findAncestorNode(target, (node) => nodeHasClass(node, "grid-row"));
		const cdn = nodeAttribute(rowNode, "data-name");
		if (!cdn) return;
		const table =
			typeof locals !== "undefined" && locals ? locals["Progress Measurement Line"] : null;
		const row = table && table[cdn];
		if (!row) return;
		// Preserve the exact operator text (including 3rd decimals and 0.00)
		// before Frappe's Float control coerces or rounds it.
		const raw =
			target.value === null || target.value === undefined ? "" : String(target.value).trim();
		row.entered_value_raw = raw;
		capturedEnteredValueRaw[cdn] = raw;
		if (typeof setTimeout === "function") {
			setTimeout(() => {
				if (capturedEnteredValueRaw[cdn] === raw) {
					delete capturedEnteredValueRaw[cdn];
				}
			}, 0);
		}
	}

	function bindGridRawCapture(frm) {
		const grid = frm && frm.fields_dict && frm.fields_dict.lines && frm.fields_dict.lines.grid;
		if (!grid) return;
		const rawWrapper = grid.wrapper;
		const wrapper =
			rawWrapper && typeof rawWrapper.get === "function"
				? rawWrapper.get(0)
				: rawWrapper && rawWrapper[0]
				? rawWrapper[0]
				: rawWrapper;
		if (!wrapper || typeof wrapper.addEventListener !== "function") return;
		if (wrapper.__fd21RawCaptureBound) return;
		wrapper.__fd21RawCaptureBound = true;
		wrapper.addEventListener("change", captureGridEnteredValueRaw, true);
	}

	function distinctLineItems(frm) {
		return Array.from(
			new Set(
				(frm.doc.lines || []).map((line) => (line && line.boq_item) || "").filter(Boolean)
			)
		);
	}

	function openRawMeasurementEntryDialog(frm) {
		if (!frm.doc.boq_header) {
			frappe.msgprint(__("Please select a Locked BOQ Header first."));
			return;
		}
		const itemNames = distinctLineItems(frm);
		const defaultItem =
			(frm.doc.lines || []).length === 1
				? (frm.doc.lines[0] && frm.doc.lines[0].boq_item) || ""
				: itemNames.length === 1
				? itemNames[0]
				: "";
		const d = new frappe.ui.Dialog({
			title: __("Add Raw Measurement Entry"),
			fields: [
				{
					fieldname: "boq_item",
					fieldtype: "Link",
					options: "BOQ Item",
					label: __("BOQ Item"),
					default: defaultItem,
					reqd: 1,
				},
				{
					fieldname: "boq_item_stage",
					fieldtype: "Link",
					options: "BOQ Item Stage",
					label: __("BOQ Item Stage"),
				},
				{
					fieldname: "project_location",
					fieldtype: "Link",
					options: "Project Location",
					label: __("Project Location"),
				},
				{
					fieldname: "entry_mode",
					fieldtype: "Select",
					label: __("Entry Mode"),
					options: RAW_ENTRY_MODES.join("\n"),
					default: "Incremental",
					reqd: 1,
				},
				{
					fieldname: "entered_value_raw",
					fieldtype: "Data",
					label: __("Entered Value Raw"),
					description: __("Exact decimal text (maximum 2 decimal places)"),
					reqd: 1,
				},
				{
					fieldname: "percent_retention",
					fieldtype: "Percent",
					label: __("Progress Deduction % (تعلية)"),
				},
				{
					fieldname: "retention_note_ref",
					fieldtype: "Data",
					label: __("QS Note Ref"),
				},
				{
					fieldname: "remarks",
					fieldtype: "Data",
					label: __("Remarks"),
				},
			],
			primary_action_label: __("Add Entry"),
			primary_action(values) {
				const data = values || {};
				const raw = String(
					data.entered_value_raw == null ? "" : data.entered_value_raw
				).trim();
				const boqItem = String(data.boq_item || "").trim();
				if (!boqItem || !raw) {
					frappe.msgprint(__("Please enter a BOQ Item and a raw entered value."));
					return;
				}
				const entryMode = String(data.entry_mode || "").trim();
				if (RAW_ENTRY_MODES.indexOf(entryMode) === -1) {
					frappe.msgprint(__("Select a valid Entry Mode."));
					return;
				}
				const numeric = Number(raw);
				const row = {
					boq_item: boqItem,
					boq_item_stage: String(data.boq_item_stage || "").trim() || null,
					project_location: String(data.project_location || "").trim() || null,
					entry_mode: entryMode,
					entered_value_raw: raw,
					entered_value: Number.isFinite(numeric) ? numeric : 0,
				};
				if (data.percent_retention !== undefined && data.percent_retention !== "") {
					row.percent_retention = data.percent_retention;
					row.retention_is_explicit = 1;
				} else {
					row.retention_is_explicit = 0;
				}
				if (data.retention_note_ref) {
					row.retention_note_ref = String(data.retention_note_ref);
				}
				if (data.remarks) {
					row.remarks = String(data.remarks);
				}
				const child = frm.add_child("lines", row);
				if (child) {
					child.entered_value_raw = raw;
				}
				if (typeof frm.refresh_field === "function") {
					frm.refresh_field("lines");
				}
				if (typeof frm.dirty === "function") {
					frm.dirty();
				}
				d.hide();
				if (frappe.show_alert) {
					frappe.show_alert({
						message: __("Added raw measurement entry."),
						indicator: "green",
					});
				}
			},
		});
		if (typeof d.set_query === "function") {
			d.set_query("boq_item", () => ({
				filters: { boq_header: frm.doc.boq_header || "" },
			}));
			d.set_query("boq_item_stage", () => ({
				filters: {
					boq_item: (typeof d.get_value === "function" && d.get_value("boq_item")) || "",
					stage_plan_status: ["!=", "Omitted / Closed"],
				},
			}));
			d.set_query("project_location", () => ({
				filters: {
					project: frm.doc.project || "",
					boq_header: frm.doc.boq_header || "",
				},
			}));
		}
		d.show();
	}

	if (
		typeof frappe !== "undefined" &&
		frappe.ui &&
		frappe.ui.form &&
		typeof frappe.ui.form.on === "function"
	) {
		frappe.ui.form.on("Progress Measurement Line", {
			percent_retention(frm, cdt, cdn) {
				const row = typeof locals !== "undefined" && locals[cdt] ? locals[cdt][cdn] : null;
				if (!row) return;
				const value = row.percent_retention;
				const explicit = value !== null && value !== undefined && value !== "" ? 1 : 0;
				if (
					typeof frappe.model !== "undefined" &&
					frappe.model &&
					typeof frappe.model.set_value === "function"
				) {
					frappe.model.set_value(cdt, cdn, "retention_is_explicit", explicit);
				} else {
					row.retention_is_explicit = explicit;
				}
			},
			entered_value(frm, cdt, cdn) {
				const row = typeof locals !== "undefined" && locals[cdt] ? locals[cdt][cdn] : null;
				if (!row) return;
				let value;
				if (Object.prototype.hasOwnProperty.call(capturedEnteredValueRaw, cdn)) {
					value = capturedEnteredValueRaw[cdn];
					delete capturedEnteredValueRaw[cdn];
				} else {
					value =
						row.entered_value === null || row.entered_value === undefined
							? ""
							: String(row.entered_value);
				}
				if (
					typeof frappe.model !== "undefined" &&
					frappe.model &&
					typeof frappe.model.set_value === "function"
				) {
					frappe.model.set_value(cdt, cdn, "entered_value_raw", value);
				} else {
					row.entered_value_raw = value;
				}
			},
		});
	}

	frappe.ui.form.on("Progress Measurement", {
		refresh(frm) {
			bindGridRawCapture(frm);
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
				frm.add_custom_button(__("Add Raw Measurement Entry"), () => {
					openRawMeasurementEntryDialog(frm);
				});
				if (typeof window !== "undefined" && window.ConstructionLocationMatrix) {
					frm.add_custom_button(__("Open Site Matrix"), () => {
						if (!frm.doc.project || !frm.doc.boq_header) {
							frappe.msgprint(
								__("Please select a Project and Locked BOQ Header first.")
							);
							return;
						}
						const itemNames = Array.from(
							new Set(
								(frm.doc.lines || [])
									.map((line) => (line && line.boq_item) || "")
									.filter(Boolean)
							)
						);
						window.ConstructionLocationMatrix.open({
							project: frm.doc.project,
							boq_header: frm.doc.boq_header,
							boq_item:
								frm.doc.boq_item || (itemNames.length === 1 ? itemNames[0] : ""),
							measurement_date: frm.doc.measurement_date || "",
							on_saved: function (saved) {
								if (saved && saved.progress_measurement) {
									frappe.set_route(
										"Form",
										"Progress Measurement",
										saved.progress_measurement
									);
								}
							},
						});
					});
				}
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
