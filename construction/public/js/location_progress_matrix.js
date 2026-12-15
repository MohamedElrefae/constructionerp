(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionLocationMatrix = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const __ =
			root && typeof root.__ === "function"
				? root.__
				: function (text, args) {
						if (!Array.isArray(args)) return text;
						return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
							return String(args[Number(idx)]);
						});
				  };
		function translate(text, args) {
			return __(text, args);
		}

		const FILTER_FIELDS = [
			"boq_header",
			"boq_item",
			"boq_item_stage",
			"execution_breakdown",
			"project_location",
			"measurement_date",
			"uom",
		];
		const SELECTOR_FIELDS = [
			"boq_header",
			"boq_item",
			"boq_item_stage",
			"execution_breakdown",
			"project_location",
		];
		const ENTRY_MODES = [
			"Incremental",
			"Cumulative",
			"Percent of Item Planned",
			"Percent of Stage Planned",
			"Percent of Unit Item Plan",
			"Percent of Unit Stage Plan",
		];

		function escapeHtml(value) {
			const utils = root && root.frappe && root.frappe.utils;
			if (utils && typeof utils.escape_html === "function") {
				return utils.escape_html(value);
			}
			return String(value == null ? "" : value)
				.replace(/&/g, "&amp;")
				.replace(/</g, "&lt;")
				.replace(/>/g, "&gt;")
				.replace(/"/g, "&quot;")
				.replace(/'/g, "&#39;");
		}

		function normalizeQty(value) {
			if (value === null || value === undefined) return "";
			return String(value).trim();
		}

		function resolveNode(target) {
			if (!target) return null;
			if (
				typeof target === "object" &&
				(typeof target.addEventListener === "function" ||
					typeof target.querySelector === "function" ||
					("innerHTML" in target && typeof target.html !== "function"))
			) {
				return target;
			}
			if (target[0]) return resolveNode(target[0]);
			if (typeof target.get === "function") {
				const node = target.get(0);
				if (node) return node;
			}
			return null;
		}

		function getAttr(el, name) {
			if (!el) return "";
			if (typeof el.getAttribute === "function") {
				const value = el.getAttribute(name);
				if (value !== null && value !== undefined) return String(value);
			}
			if (el.dataset) {
				const key = name.replace(/^data-/, "").replace(/-([a-z])/g, function (_m, char) {
					return char.toUpperCase();
				});
				if (el.dataset[key] !== undefined && el.dataset[key] !== null) {
					return String(el.dataset[key]);
				}
			}
			if (el[name] !== undefined && el[name] !== null) return String(el[name]);
			return "";
		}

		function readValue(el) {
			if (!el) return "";
			if (typeof el.val === "function") return normalizeQty(el.val());
			if (el.value !== undefined && el.value !== null) return normalizeQty(el.value);
			return normalizeQty(getAttr(el, "value"));
		}

		function matchesSelector(el, selector) {
			if (!el || !selector) return false;
			if (typeof el.matches === "function") {
				try {
					return el.matches(selector);
				} catch (_err) {
					// fall through to class matching
				}
			}
			const cls = selector.charAt(0) === "." ? selector.slice(1) : selector;
			if (el.classList && typeof el.classList.contains === "function") {
				return el.classList.contains(cls);
			}
			const className =
				el.className && typeof el.className === "string"
					? el.className
					: getAttr(el, "class");
			return (
				String(className || "")
					.split(/\s+/)
					.indexOf(cls) !== -1
			);
		}

		function findClosest(el, selector) {
			if (!el) return null;
			if (typeof el.closest === "function") {
				try {
					const found = el.closest(selector);
					if (found) return found;
				} catch (_err) {
					// fall through
				}
			}
			let current = el;
			let guard = 0;
			while (current && guard < 50) {
				if (matchesSelector(current, selector)) return current;
				current = current.parentNode || current.parent || null;
				guard += 1;
			}
			return null;
		}

		function findNode(scope, selector) {
			if (!scope) return null;
			if (typeof scope.querySelector === "function") {
				try {
					const found = scope.querySelector(selector);
					if (found) return found;
				} catch (_err) {
					// fall through
				}
			}
			if (typeof scope.find === "function") {
				try {
					const found = scope.find(selector);
					if (found) {
						if (found.nodeType || typeof found.addEventListener === "function") {
							return found;
						}
						if (found[0]) return found[0];
						if (typeof found.get === "function") return found.get(0);
						if ("innerHTML" in found) return found;
					}
				} catch (_err) {
					// ignore
				}
			}
			return null;
		}

		function bindDelegated(node, eventName, selector, handler) {
			if (!node) return false;
			if (typeof node.addEventListener === "function") {
				node.addEventListener(eventName, function (event) {
					const target = event && (event.target || event.currentTarget);
					const matched = findClosest(target, selector);
					if (matched) handler(event, matched);
				});
				return true;
			}
			if (typeof node.on === "function") {
				node.on(eventName, selector, function (event) {
					handler(event, (event && (event.currentTarget || event.target)) || this);
				});
				return true;
			}
			return false;
		}

		function isBlankCell(cell) {
			if (!cell) return true;
			if (cell.policy_mode === "Evidence Only") return true;
			if (cell.blank === true) return true;
			return !cell.has_entry && !cell.entered_value_raw && !cell.entered_value;
		}

		function isExplicitZeroCell(cell) {
			if (!cell || isBlankCell(cell)) return false;
			if (cell.is_explicit_zero === true) return true;
			return normalizeQty(cell.entered_value_raw) === "0.00";
		}

		function cellDisplayValue(cell) {
			if (isBlankCell(cell)) return "";
			const raw = normalizeQty(cell.entered_value_raw);
			if (raw !== "") return raw;
			return normalizeQty(cell.entered_value);
		}

		function assertUomGuard(payload) {
			if (!payload) throw new Error(__("Matrix data is unavailable."));
			const unitUom = normalizeQty(payload.uom);
			if (!unitUom) throw new Error(__("Matrix UOM is required before summing quantities."));
			(payload.stages || []).forEach(function (stage) {
				if (stage.uom && normalizeQty(stage.uom) !== unitUom) {
					throw new Error(__("Matrix rows cannot be summed across different UOMs."));
				}
			});
			(payload.rows || []).forEach(function (row) {
				Object.keys(row.cells || {}).forEach(function (stageId) {
					const cell = row.cells[stageId];
					if (cell && cell.uom && normalizeQty(cell.uom) !== unitUom) {
						throw new Error(__("Matrix rows cannot be summed across different UOMs."));
					}
				});
			});
			return unitUom;
		}

		function bilingualUnitLabel(unit) {
			if (!unit) return "";
			const en = normalizeQty(unit.title_en);
			const ar = normalizeQty(unit.title_ar);
			const code = normalizeQty(unit.location_code || unit.name);
			const parts = [escapeHtml(code)];
			if (en) parts.push('<span class="ct-lm-title-en">' + escapeHtml(en) + "</span>");
			if (ar)
				parts.push('<span class="ct-lm-title-ar" dir="rtl">' + escapeHtml(ar) + "</span>");
			return parts.join(" · ");
		}

		function allowedEntryModesForCell(cell) {
			const modes = Array.isArray(cell && cell.entry_modes) ? cell.entry_modes.slice() : [];
			if (modes.length) return modes;
			if (!cell) return [];
			if (cell.policy_mode === "Location Based") {
				return ["Cumulative", "Incremental", "Percent of Unit Stage Plan"];
			}
			if (cell.policy_mode === "Aggregate") {
				return ["Cumulative", "Incremental", "Percent of Stage Planned"];
			}
			if (cell.policy_mode === "Evidence Only") {
				return ["Cumulative", "Incremental"];
			}
			return [];
		}

		function makeEditKey(locationName, stageId) {
			return String(locationName || "") + "::" + String(stageId || "");
		}

		function getContextEdit(edits, contextKey, locationName, stageId) {
			if (!edits) return null;
			const edit = edits[makeEditKey(locationName, stageId)];
			if (!edit) return null;
			if (contextKey && edit.contextKey && edit.contextKey !== contextKey) return null;
			return edit;
		}

		function renderMatrix(payload, edits, contextKey) {
			const uom = assertUomGuard(payload);
			const stages = payload.stages || [];
			const rows = payload.rows || [];
			const subtotal = payload.subtotal || {};
			const html = [];
			html.push(
				'<div class="ct-location-matrix" data-visible-subtotal="true" data-uom="' +
					escapeHtml(uom) +
					'" data-boq-header="' +
					escapeHtml(payload.boq_header || "") +
					'" data-boq-item="' +
					escapeHtml(payload.boq_item || "") +
					'" data-measurement-date="' +
					escapeHtml(payload.measurement_date || "") +
					'" data-complete="' +
					(payload.complete ? "true" : "false") +
					'">'
			);
			html.push('<div class="ct-lm-toolbar">');
			html.push(
				'<span class="ct-lm-uom">' +
					escapeHtml(__("UOM")) +
					": " +
					escapeHtml(uom) +
					"</span>"
			);
			if (payload.visible_subtotal) {
				html.push(
					'<span class="ct-lm-visible-badge">' +
						escapeHtml(__("Visible subtotal")) +
						"</span>"
				);
			}
			html.push("</div>");
			html.push('<table class="ct-lm-table"><thead><tr>');
			html.push('<th class="ct-lm-unit-col">' + escapeHtml(__("Villa / unit")) + "</th>");
			stages.forEach(function (stage) {
				html.push(
					'<th class="ct-lm-stage-col" data-stage="' +
						escapeHtml(stage.name) +
						'" data-policy-mode="' +
						escapeHtml(stage.policy_mode || "") +
						'" data-policy-version="' +
						escapeHtml(stage.policy_version || 0) +
						'">'
				);
				html.push(escapeHtml(stage.stage_name || stage.stage_code || stage.name));
				if (stage.execution_node) {
					html.push(
						'<span class="ct-lm-stage-ebs">' +
							escapeHtml(stage.execution_node) +
							"</span>"
					);
				}
				if (stage.policy_mode) {
					html.push(
						'<span class="ct-lm-policy-mode">' +
							escapeHtml(__(stage.policy_mode)) +
							"</span>"
					);
				} else {
					html.push(
						'<span class="ct-lm-policy-mode">' +
							escapeHtml(__("No effective policy")) +
							"</span>"
					);
				}
				if (stage.policy_effective_date) {
					html.push(
						'<span class="ct-lm-policy-date">' +
							escapeHtml(stage.policy_effective_date) +
							"</span>"
					);
				}
				html.push("</th>");
			});
			html.push('<th class="ct-lm-total-col">' + escapeHtml(__("Total")) + "</th>");
			html.push("</tr></thead><tbody>");
			rows.forEach(function (row) {
				html.push(
					'<tr class="ct-lm-unit-row" data-project-location="' +
						escapeHtml(row.name) +
						'" data-location-code="' +
						escapeHtml(row.location_code || "") +
						'">'
				);
				html.push('<th class="ct-lm-unit-cell">' + bilingualUnitLabel(row) + "</th>");
				stages.forEach(function (stage) {
					const cell = (row.cells || {})[stage.name] || {};
					const edit = getContextEdit(edits, contextKey, row.name, stage.name);
					const blank =
						isBlankCell(cell) && !(edit && normalizeQty(edit.entered_value_raw));
					const explicitZero = edit
						? normalizeQty(edit.entered_value_raw) === "0.00"
						: isExplicitZeroCell(cell);
					const value = edit
						? normalizeQty(edit.entered_value_raw)
						: cellDisplayValue(cell);
					const evidenceOnly = cell.policy_mode === "Evidence Only";
					const editable =
						cell.policy_mode === "Location Based" && cell.editable !== false;
					const mode = (edit && edit.entry_mode) || "Cumulative";
					const modes = allowedEntryModesForCell(cell);
					const classes = ["ct-lm-cell"];
					if (blank) classes.push("is-blank");
					if (explicitZero) classes.push("is-explicit-zero");
					if (evidenceOnly) classes.push("is-evidence-only");
					if (!editable) classes.push("is-not-editable");
					if (cell.exception_badge) classes.push("has-exception");
					html.push(
						'<td class="' +
							classes.join(" ") +
							'" data-stage="' +
							escapeHtml(stage.name) +
							'" data-project-location="' +
							escapeHtml(row.name) +
							'" data-policy-mode="' +
							escapeHtml(cell.policy_mode || "") +
							'" data-policy-version="' +
							escapeHtml(cell.policy_version || 0) +
							'" data-editable="' +
							(editable ? "true" : "false") +
							'" data-explicit-zero="' +
							(explicitZero ? "true" : "false") +
							'" data-blank="' +
							(blank ? "true" : "false") +
							'" data-prior-accepted="' +
							escapeHtml(cell.prior_accepted_qty || "0.00") +
							'" data-effective-plan="' +
							escapeHtml(cell.effective_plan_qty || "0.00") +
							'" data-basis-qty="' +
							escapeHtml(
								cell.expected_basis_qty || cell.effective_plan_qty || "0.00"
							) +
							'" data-entered-value-raw="' +
							escapeHtml(value) +
							'" data-financial-contribution="' +
							escapeHtml(cell.financial_contribution_qty || "0.00") +
							'">'
					);
					if (editable) {
						html.push(
							'<input type="text" class="ct-lm-input" inputmode="decimal" autocomplete="off" ' +
								'data-stage="' +
								escapeHtml(stage.name) +
								'" data-project-location="' +
								escapeHtml(row.name) +
								'" value="' +
								escapeHtml(value) +
								'" placeholder="' +
								escapeHtml(__("Blank = unchanged")) +
								'" />'
						);
						html.push(
							'<select class="ct-lm-mode" data-stage="' +
								escapeHtml(stage.name) +
								'" data-project-location="' +
								escapeHtml(row.name) +
								'" aria-label="' +
								escapeHtml(__("Entry Mode")) +
								'">'
						);
						modes.forEach(function (entryMode) {
							html.push(
								'<option value="' +
									escapeHtml(entryMode) +
									'"' +
									(entryMode === mode ? " selected" : "") +
									">" +
									escapeHtml(__(entryMode)) +
									"</option>"
							);
						});
						html.push("</select>");
					} else if (evidenceOnly) {
						html.push(
							'<span class="ct-lm-evidence-label">' +
								escapeHtml(__("Evidence Only — reference only")) +
								"</span>"
						);
					} else if (cell.policy_mode === "Aggregate") {
						html.push(
							'<span class="ct-lm-aggregate-label">' +
								escapeHtml(__("Aggregate — not unit entry")) +
								"</span>"
						);
					} else {
						html.push(
							'<span class="ct-lm-no-policy-label">' +
								escapeHtml(
									__("No effective policy — villa claims are not editable")
								) +
								"</span>"
						);
					}
					if (cell.exception_badge) {
						html.push(
							'<span class="ct-lm-exception-badge" title="' +
								escapeHtml(__("Plan exception")) +
								'">' +
								escapeHtml(__("Exception")) +
								"</span>"
						);
					}
					html.push("</td>");
				});
				html.push(
					'<td class="ct-lm-row-total">' +
						escapeHtml(normalizeQty(row.accepted_total_qty)) +
						' <span class="ct-lm-plan">' +
						escapeHtml(normalizeQty(row.effective_plan_total_qty)) +
						'</span> <span class="ct-lm-percent">' +
						escapeHtml(normalizeQty(row.executed_percent)) +
						"</span></td>"
				);
				html.push("</tr>");
			});
			html.push("</tbody><tfoot>");
			html.push(
				'<tr class="ct-lm-subtotal-row" data-visible-subtotal="true" data-accepted-total="' +
					escapeHtml(normalizeQty(subtotal.accepted_total_qty)) +
					'" data-plan-total="' +
					escapeHtml(normalizeQty(subtotal.effective_plan_total_qty)) +
					'" data-executed-percent="' +
					escapeHtml(normalizeQty(subtotal.executed_percent)) +
					'">'
			);
			html.push(
				'<th class="ct-lm-subtotal-label">' +
					escapeHtml(subtotal.label || __("Visible subtotal")) +
					'<span class="ct-lm-subtotal-complete">' +
					escapeHtml(payload.complete ? __("Complete") : __("Visible subtotal only")) +
					"</span></th>"
			);
			stages.forEach(function (stage) {
				const st = (subtotal.by_stage || {})[stage.name] || {};
				html.push(
					'<td class="ct-lm-subtotal-cell" data-stage="' +
						escapeHtml(stage.name) +
						'">' +
						escapeHtml(normalizeQty(st.accepted_qty)) +
						' <span class="ct-lm-plan">' +
						escapeHtml(normalizeQty(st.effective_plan_qty)) +
						'</span> <span class="ct-lm-percent">' +
						escapeHtml(normalizeQty(st.executed_percent)) +
						"</span></td>"
				);
			});
			html.push(
				'<td class="ct-lm-subtotal-total">' +
					escapeHtml(normalizeQty(subtotal.accepted_total_qty)) +
					' <span class="ct-lm-plan">' +
					escapeHtml(normalizeQty(subtotal.effective_plan_total_qty)) +
					'</span> <span class="ct-lm-percent">' +
					escapeHtml(normalizeQty(subtotal.executed_percent)) +
					"</span></td>"
			);
			html.push("</tr></tfoot></table>");
			html.push('<div class="ct-lm-inspector" data-inspector="true"></div>');
			html.push("</div>");
			return html.join("");
		}

		function parsePreviewNumber(value) {
			const text = normalizeQty(value);
			if (text === "") return null;
			const parsed = Number(text);
			return Number.isFinite(parsed) ? parsed : null;
		}

		function round2(value) {
			return Math.round((value + Number.EPSILON) * 100) / 100;
		}

		function computePreviewDelta(cell, edit) {
			if (!edit || !cell || cell.policy_mode === "Evidence Only") return "";
			const entered = parsePreviewNumber(edit.entered_value_raw);
			if (entered === null) return "";
			const prior = parsePreviewNumber(cell.prior_accepted_qty) || 0;
			const basis =
				parsePreviewNumber(cell.expected_basis_qty || cell.effective_plan_qty) || 0;
			const mode = edit.entry_mode || "Cumulative";
			let delta;
			if (mode === "Incremental") {
				delta = entered;
			} else if (mode.indexOf("Percent") === 0) {
				delta = round2((entered / 100) * basis) - prior;
			} else {
				delta = entered - prior;
			}
			return round2(delta).toFixed(2);
		}

		function formatPlanSource(cell) {
			const source = cell.plan_source || {};
			const parts = [];
			if (source.standard_name) parts.push(String(source.standard_name));
			if (source.standard_qty)
				parts.push(__("Standard") + ": " + normalizeQty(source.standard_qty));
			if (source.exception_qty && normalizeQty(source.exception_qty) !== "0.00") {
				parts.push(__("Exception") + ": " + normalizeQty(source.exception_qty));
			}
			if (source.reason && source.reason !== "applicable") parts.push(String(source.reason));
			return parts.join(" · ");
		}

		function getCellInspector(payload, stageId, locationName, edit) {
			const rows = payload.rows || [];
			const row = rows.find(function (r) {
				return r.name === locationName;
			});
			if (!row) return null;
			const cell = (row.cells || {})[stageId];
			if (!cell) return null;
			const rawValue = edit
				? normalizeQty(edit.entered_value_raw)
				: normalizeQty(cell.entered_value_raw);
			const enteredValue = edit
				? normalizeQty(edit.entered_value_raw)
				: normalizeQty(cell.entered_value);
			const previewDelta = computePreviewDelta(cell, edit);
			const latestDelta = normalizeQty(cell.actual_new_delta || cell.latest_delta_qty);
			const explicitZero = edit ? rawValue === "0.00" : isExplicitZeroCell(cell);
			const blank = edit ? rawValue === "" && !cell.has_entry : isBlankCell(cell);
			const latestPrior = normalizeQty(
				cell.latest_prior_accepted_qty ||
					cell.previous_accepted_qty ||
					cell.prior_accepted_qty
			);
			return {
				project_location: locationName,
				boq_item_stage: stageId,
				unit_label: [row.location_code, row.title_en, row.title_ar]
					.filter(Boolean)
					.join(" / "),
				prior_accepted_qty: normalizeQty(cell.prior_accepted_qty),
				latest_prior: latestPrior,
				latest_prior_accepted_qty: latestPrior,
				previous_accepted_qty: latestPrior,
				entered_value_raw: rawValue,
				entered_value: enteredValue,
				latest_delta_qty: latestDelta,
				actual_new_delta: previewDelta !== "" ? previewDelta : latestDelta,
				effective_plan_qty: normalizeQty(cell.effective_plan_qty),
				plan_source: formatPlanSource(cell),
				exception_badge: Boolean(cell.exception_badge),
				exception_status: cell.exception_badge
					? __("Exception") + " " + normalizeQty(cell.exception_qty)
					: __("None"),
				exception_qty: normalizeQty(cell.exception_qty),
				qs_note: cell.qs_note || {},
				policy_mode: cell.policy_mode || "",
				financial_contribution_qty: normalizeQty(
					cell.financial_contribution_qty || "0.00"
				),
				blank: blank,
				explicit_zero: explicitZero,
				display_value: edit ? rawValue : cellDisplayValue(cell),
				entry_mode: (edit && edit.entry_mode) || "Cumulative",
			};
		}

		function renderCellInspector(payload, stageId, locationName, edit) {
			const detail = getCellInspector(payload, stageId, locationName, edit);
			if (!detail) return "";
			const note = detail.qs_note || {};
			const stateLabel = detail.blank
				? __("Blank — unchanged")
				: detail.explicit_zero
				? __("Explicit 0.00")
				: detail.display_value;
			const lines = [
				["Project Location", detail.unit_label],
				["Entry Mode", __(detail.entry_mode)],
				["Latest Prior", detail.latest_prior_accepted_qty],
				["Prior Accepted", detail.prior_accepted_qty],
				["Entered", detail.entered_value_raw || detail.entered_value || "—"],
				["Delta", detail.actual_new_delta],
				["Actual New Delta", detail.actual_new_delta],
				["Effective Plan", detail.effective_plan_qty],
				["Plan / Source", detail.plan_source],
				["Exception", detail.exception_badge ? detail.exception_qty : __("None")],
				["Exception Status", detail.exception_status],
				[
					"QS Note",
					String(note.percent_retention || "") +
						(note.retention_note_ref ? " · " + note.retention_note_ref : ""),
				],
				["Cell State", stateLabel],
				["Explicit Zero", detail.explicit_zero ? __("Yes") : __("No")],
				["Financial Contribution", detail.financial_contribution_qty],
			];
			return (
				'<div class="ct-lm-inspector-body" data-stage="' +
				escapeHtml(stageId) +
				'" data-project-location="' +
				escapeHtml(locationName) +
				'" data-explicit-zero="' +
				(detail.explicit_zero ? "true" : "false") +
				'">' +
				lines
					.map(function (pair) {
						return (
							'<div class="ct-lm-inspector-row"><span class="ct-lm-inspector-label">' +
							escapeHtml(__(pair[0])) +
							'</span><span class="ct-lm-inspector-value">' +
							escapeHtml(pair[1] || "") +
							"</span></div>"
						);
					})
					.join("") +
				"</div>"
			);
		}

		function collectMatrixRows(edits, entryModesByStage, contextKey) {
			const out = [];
			Object.keys(edits || {})
				.sort()
				.forEach(function (key) {
					const edit = edits[key];
					if (!edit) return;
					if (contextKey && edit.contextKey && edit.contextKey !== contextKey) return;
					const raw =
						edit && edit.entered_value_raw !== undefined ? edit.entered_value_raw : "";
					const text = raw === null || raw === undefined ? "" : String(raw).trim();
					// Blank cells mean unchanged and never create zero postings.
					if (text === "") return;
					const modes = entryModesByStage || {};
					const mode = edit.entry_mode || modes[edit.boq_item_stage] || "Cumulative";
					const row = {
						boq_item_stage: edit.boq_item_stage,
						project_location: edit.project_location,
						entry_mode: mode,
						entered_value_raw: text,
						percent_retention:
							edit.percent_retention === undefined
								? undefined
								: edit.percent_retention,
						retention_note_ref: edit.retention_note_ref,
						remarks: edit.remarks,
					};
					if (edit.expected_prior_accepted_qty !== undefined) {
						row.expected_prior_accepted_qty = edit.expected_prior_accepted_qty;
					}
					if (edit.expected_policy_version !== undefined) {
						row.expected_policy_version = edit.expected_policy_version;
					}
					if (edit.expected_basis_qty !== undefined) {
						row.expected_basis_qty = edit.expected_basis_qty;
					}
					out.push(row);
				});
			return out;
		}

		function entryModesByStageFromPayload(payload) {
			const out = {};
			(payload.stages || []).forEach(function (stage) {
				if (stage.policy_mode === "Location Based") out[stage.name] = "Cumulative";
			});
			return out;
		}

		function buildSelectorFields(payload) {
			const nodes = payload.execution_breakdowns || [];
			const units = payload.units || [];
			let items = payload.items || [];
			if (!items.length && payload.boq_item) {
				items = [
					{
						name: payload.boq_item,
						title: payload.boq_item_title || payload.boq_item,
						uom: payload.uom || "",
					},
				];
			}
			const stages = payload.stages || [];
			let headers = payload.headers || [];
			if (!headers.length && payload.boq_header) {
				headers = [{ name: payload.boq_header, label: payload.boq_header }];
			}
			return [
				{
					fieldname: "boq_header",
					fieldtype: "Select",
					label: __("BOQ Header"),
					options: headers.map(function (header) {
						return { label: header.label || header.name || "", value: header.name };
					}),
					default: payload.boq_header || "",
					reqd: 1,
				},
				{
					fieldname: "boq_item",
					fieldtype: "Select",
					label: __("BOQ Item"),
					options: [{ label: "", value: "" }].concat(
						items.map(function (item) {
							return {
								label: [item.name, item.title, item.uom]
									.filter(Boolean)
									.join(" · "),
								value: item.name,
							};
						})
					),
					default: payload.boq_item || "",
					reqd: 1,
				},
				{
					fieldname: "boq_item_stage",
					fieldtype: "Select",
					label: __("BOQ Item Stage"),
					options: [{ label: "", value: "" }].concat(
						stages.map(function (stage) {
							return {
								label:
									[stage.stage_code, stage.stage_name]
										.filter(Boolean)
										.join(" · ") || stage.name,
								value: stage.name,
							};
						})
					),
					default: payload.boq_item_stage || "",
				},
				{
					fieldname: "execution_breakdown",
					fieldtype: "Select",
					label: __("Execution breakdown"),
					options: [{ label: "", value: "" }].concat(
						nodes.map(function (node) {
							return {
								label:
									[node.ebs_code, node.title].filter(Boolean).join(" · ") ||
									node.name,
								value: node.name,
							};
						})
					),
					default: payload.execution_breakdown || "",
				},
				{
					fieldname: "project_location",
					fieldtype: "Select",
					label: __("Villa / unit"),
					options: [{ label: "", value: "" }].concat(
						units.map(function (unit) {
							return {
								label:
									[unit.location_code, unit.title_en, unit.title_ar]
										.filter(Boolean)
										.join(" · ") || unit.name,
								value: unit.name,
							};
						})
					),
					default: payload.project_location_filter || "",
				},
			];
		}

		function open(options) {
			const fr = root && root.frappe ? root.frappe : null;
			const opts = options || {};
			if (!fr || typeof fr.call !== "function") {
				throw new Error(__("Frappe is unavailable."));
			}
			if (!opts.project || !opts.boq_header) {
				fr.msgprint(__("Select a Project and Locked BOQ Header first."));
				return;
			}
			let d = null;
			let currentPayload = null;
			let currentContext = null;
			let currentContextKey = "";
			let selectedCell = null;
			let loadSeq = 0;
			let filtersSeq = 0;
			let syncingFields = false;
			let saving = false;
			let boundNode = null;
			const edits = {};
			const filterState = {
				project: opts.project,
				boq_header: opts.boq_header || "",
				boq_item: opts.boq_item || "",
				boq_item_stage: opts.boq_item_stage || "",
				execution_breakdown: opts.execution_breakdown || "",
				project_location: opts.project_location || "",
				measurement_date: opts.measurement_date || "",
				uom: opts.uom || "",
			};

			function buildContext(overrides) {
				return Object.assign({}, filterState, overrides || {});
			}

			function contextKey(ctx) {
				return JSON.stringify(
					FILTER_FIELDS.map(function (field) {
						return normalizeQty(ctx[field]);
					})
				);
			}

			function currentContextKeyValue() {
				return contextKey(buildContext());
			}

			function getMatrixWrapperRaw() {
				return (
					d &&
					d.fields_dict &&
					d.fields_dict.matrix_html &&
					(d.fields_dict.matrix_html.$wrapper ||
						d.fields_dict.matrix_html.wrapper ||
						d.fields_dict.matrix_html)
				);
			}

			function getMatrixWrapperNode() {
				const raw = getMatrixWrapperRaw();
				return resolveNode(raw) || (d ? resolveNode(d.$wrapper) : null);
			}

			function renderIntoWrap(html) {
				const raw = getMatrixWrapperRaw();
				if (raw && typeof raw.html === "function") {
					raw.html(html);
					return;
				}
				const node = resolveNode(raw) || getMatrixWrapperNode();
				if (node) node.innerHTML = html;
			}

			function getSelectedEdit() {
				if (!selectedCell) return null;
				return getContextEdit(
					edits,
					currentContextKey,
					selectedCell.location,
					selectedCell.stage
				);
			}

			function updateInspector() {
				if (!currentPayload || !selectedCell) return;
				const html = renderCellInspector(
					currentPayload,
					selectedCell.stage,
					selectedCell.location,
					getSelectedEdit()
				);
				if (!html) return;
				const wrapper = getMatrixWrapperRaw();
				const scope = resolveNode(wrapper) || getMatrixWrapperNode() || wrapper || null;
				const inspector = findNode(scope, ".ct-lm-inspector");
				if (inspector) inspector.innerHTML = html;
			}

			function setDialogFieldValue(fieldname, value) {
				if (!d) return;
				syncingFields = true;
				try {
					if (typeof d.set_value === "function") {
						d.set_value(fieldname, value);
					}
					const field = d.fields_dict && d.fields_dict[fieldname];
					if (field) {
						if (typeof field.set_value === "function") {
							field.set_value(value);
						}
						const input = resolveNode(field.$input) || field.input || null;
						if (input && "value" in input) input.value = value == null ? "" : value;
					}
				} finally {
					syncingFields = false;
				}
			}

			function readFieldValue(fieldname, control) {
				let value;
				if (control && typeof control.get_value === "function") {
					try {
						value = control.get_value();
					} catch (_err) {
						value = undefined;
					}
				}
				if ((value === undefined || value === null) && d) {
					if (typeof d.get_value === "function") {
						try {
							value = d.get_value(fieldname);
						} catch (_err) {
							value = undefined;
						}
					}
					if ((value === undefined || value === null) && d.fields_dict) {
						const field = d.fields_dict[fieldname];
						if (field) {
							if (typeof field.get_value === "function") {
								try {
									value = field.get_value();
								} catch (_err) {
									value = undefined;
								}
							}
							if (value === undefined || value === null) {
								const input = resolveNode(field.$input) || field.input || null;
								if (input && "value" in input) value = input.value;
							}
						}
					}
				}
				if (value === undefined || value === null) {
					value = filterState[fieldname] || "";
				}
				return normalizeQty(value);
			}

			function updateFieldOptions(fieldname, options) {
				if (!d) return;
				if (typeof d.set_df_property === "function") {
					d.set_df_property(fieldname, "options", options);
				}
				const field = d.fields_dict && d.fields_dict[fieldname];
				if (field) {
					if (field.df) field.df.options = options;
					if (typeof field.set_options === "function") {
						try {
							field.set_options(
								typeof field.get_value === "function"
									? field.get_value()
									: undefined
							);
						} catch (_err) {
							// ignore
						}
					}
					if (typeof field.refresh === "function") field.refresh();
				}
			}

			function syncSelectorOptions(filters) {
				if (!d) return;
				const fields = buildSelectorFields(filters);
				fields.forEach(function (field) {
					updateFieldOptions(field.fieldname, field.options);
				});
			}

			function syncFieldValuesFromState() {
				SELECTOR_FIELDS.concat(["measurement_date"]).forEach(function (fieldname) {
					if (filterState[fieldname] !== undefined) {
						setDialogFieldValue(fieldname, filterState[fieldname] || "");
					}
				});
			}

			function hasEdits() {
				return Object.keys(edits).length > 0;
			}

			function clearEdits() {
				Object.keys(edits).forEach(function (key) {
					delete edits[key];
				});
				selectedCell = null;
			}

			function confirmDiscardEdits(next, onCancel) {
				if (!hasEdits()) {
					clearEdits();
					next();
					return;
				}
				if (typeof fr.confirm === "function") {
					fr.confirm(
						__("Discard unsaved matrix edits?"),
						function (confirmed) {
							if (confirmed === false) {
								if (onCancel) onCancel();
								return;
							}
							clearEdits();
							next();
						},
						function () {
							if (onCancel) onCancel();
						}
					);
					return;
				}
				clearEdits();
				next();
			}

			function ensureMatrixEvents() {
				const raw = getMatrixWrapperRaw();
				let node = resolveNode(raw) || getMatrixWrapperNode();
				if (!node && raw && typeof raw.on === "function") node = raw;
				if (!node && d) {
					node = resolveNode(d.$wrapper);
					if (!node && d.$wrapper && typeof d.$wrapper.on === "function") {
						node = d.$wrapper;
					}
				}
				if (!node) return;
				if (boundNode === node) return;
				boundNode = node;
				bindDelegated(node, "input", ".ct-lm-input", handleInputEvent);
				bindDelegated(node, "change", ".ct-lm-input", handleInputEvent);
				bindDelegated(node, "change", ".ct-lm-mode", handleModeEvent);
				bindDelegated(node, "click", ".ct-lm-cell", handleCellClick);
			}

			function getCellData(stageId, locationName) {
				if (!currentPayload) return null;
				const row = (currentPayload.rows || []).find(function (r) {
					return r.name === locationName;
				});
				if (!row) return null;
				return (row.cells || {})[stageId] || null;
			}

			function findCellForTarget(target) {
				const cell = findClosest(target, ".ct-lm-cell");
				if (cell) return cell;
				const wrapper = resolveNode(getMatrixWrapperRaw());
				if (wrapper && target && typeof wrapper.querySelector === "function") {
					const stage = getAttr(target, "data-stage");
					const location = getAttr(target, "data-project-location");
					if (stage && location) {
						return wrapper.querySelector(
							'.ct-lm-cell[data-stage="' +
								stage +
								'"][data-project-location="' +
								location +
								'"]'
						);
					}
				}
				return null;
			}

			function findModeNodeForTarget(target) {
				const cell = findCellForTarget(target);
				if (cell) {
					const modeNode = findNode(cell, ".ct-lm-mode");
					if (modeNode) return modeNode;
				}
				const wrapper = resolveNode(getMatrixWrapperRaw());
				const stage = getAttr(target, "data-stage");
				const location = getAttr(target, "data-project-location");
				if (wrapper && wrapper !== target && stage && location) {
					return findNode(
						wrapper,
						'.ct-lm-mode[data-stage="' +
							stage +
							'"][data-project-location="' +
							location +
							'"]'
					);
				}
				return null;
			}

			function baselineFieldsForCell(cell) {
				return {
					expected_prior_accepted_qty: cell
						? cell.expected_prior_accepted_qty || cell.prior_accepted_qty || "0.00"
						: "",
					expected_policy_version: cell
						? cell.expected_policy_version || cell.policy_version || 0
						: 0,
					expected_basis_qty: cell
						? cell.expected_basis_qty || cell.effective_plan_qty || "0.00"
						: "",
				};
			}

			function recordInputValue(target) {
				const stage = getAttr(target, "data-stage");
				const location = getAttr(target, "data-project-location");
				if (!stage || !location) return;
				const key = makeEditKey(location, stage);
				const cell = getCellData(stage, location);
				const modeNode = findModeNodeForTarget(target);
				const existing = edits[key] || {};
				const mode =
					modeNode && readValue(modeNode)
						? readValue(modeNode)
						: existing.entry_mode || "Cumulative";
				edits[key] = Object.assign({}, existing, baselineFieldsForCell(cell), {
					boq_item_stage: stage,
					project_location: location,
					entered_value_raw: readValue(target),
					entry_mode: mode,
					contextKey: currentContextKey,
				});
				if (
					selectedCell &&
					selectedCell.stage === stage &&
					selectedCell.location === location
				) {
					updateInspector();
				}
			}

			function handleInputEvent(event, target) {
				if (syncingFields) return;
				recordInputValue(target);
			}

			function handleModeEvent(event, target) {
				if (syncingFields) return;
				const stage = getAttr(target, "data-stage");
				const location = getAttr(target, "data-project-location");
				if (!stage || !location) return;
				const key = makeEditKey(location, stage);
				const cell = getCellData(stage, location);
				const existing = edits[key] || {};
				const cellNode = findCellForTarget(target);
				const input = cellNode ? findNode(cellNode, ".ct-lm-input") : null;
				const raw =
					existing.entered_value_raw !== undefined
						? existing.entered_value_raw
						: input
						? readValue(input)
						: "";
				edits[key] = Object.assign({}, existing, baselineFieldsForCell(cell), {
					boq_item_stage: stage,
					project_location: location,
					entered_value_raw: raw,
					entry_mode: readValue(target) || "Cumulative",
					contextKey: currentContextKey,
				});
				if (
					selectedCell &&
					selectedCell.stage === stage &&
					selectedCell.location === location
				) {
					updateInspector();
				}
			}

			function handleCellClick(event, cell) {
				const stage = getAttr(cell, "data-stage");
				const location = getAttr(cell, "data-project-location");
				if (!stage || !location) return;
				selectedCell = { stage: stage, location: location };
				updateInspector();
			}

			function loadMatrix(overrides) {
				const ctx = buildContext(overrides);
				const itemName = normalizeQty(ctx.boq_item);
				if (!itemName) {
					fr.msgprint(__("Select a Project, BOQ Header and BOQ Item first."));
					return Promise.resolve(null);
				}
				const seq = ++loadSeq;
				const requestedKey = contextKey(ctx);
				currentPayload = null;
				currentContext = null;
				currentContextKey = "";
				const result = fr.call({
					method: "construction.api.location_matrix_api.get_location_matrix",
					type: "GET",
					args: {
						project: opts.project,
						boq_header: ctx.boq_header,
						boq_item: itemName,
						boq_item_stage: ctx.boq_item_stage || "",
						measurement_date: ctx.measurement_date || "",
						execution_breakdown: ctx.execution_breakdown || "",
						project_location: ctx.project_location || "",
						uom: ctx.uom || "",
					},
					callback: function (r) {
						if (seq !== loadSeq) return;
						const activeKey = currentContextKeyValue();
						if (
							activeKey !== requestedKey &&
							!(
								ctx.measurement_date === "" &&
								activeKey ===
									contextKey(
										Object.assign({}, ctx, {
											measurement_date: filterState.measurement_date,
										})
									)
							)
						) {
							return;
						}
						const payload = (r && r.message) || null;
						try {
							assertUomGuard(payload);
						} catch (err) {
							fr.msgprint(err.message);
							return;
						}
						const effectiveCtx = buildContext(overrides);
						if (!effectiveCtx.measurement_date && payload.measurement_date) {
							effectiveCtx.measurement_date = payload.measurement_date;
							filterState.measurement_date = payload.measurement_date;
							setDialogFieldValue("measurement_date", payload.measurement_date);
						}
						if (contextKey(buildContext()) !== contextKey(effectiveCtx)) {
							return;
						}
						currentPayload = payload;
						currentContext = effectiveCtx;
						currentContextKey = contextKey(effectiveCtx);
						renderIntoWrap(renderMatrix(payload, edits, currentContextKey));
						selectedCell = null;
						ensureMatrixEvents();
					},
				});
				return result;
			}

			function loadFilters(project, header, item, callback) {
				const seq = ++filtersSeq;
				return fr.call({
					method: "construction.api.location_matrix_api.get_location_matrix_filters",
					type: "GET",
					args: {
						project: project,
						boq_header: header,
						boq_item: item || "",
					},
					callback: function (r) {
						if (seq !== filtersSeq) return;
						const filters = Object.assign(
							{
								execution_breakdowns: [],
								units: [],
								items: [],
								stages: [],
								headers: [],
							},
							(r && r.message) || {}
						);
						filters.project = project;
						filters.boq_header = header;
						filters.boq_item = filters.boq_item || item || "";
						if (!filters.headers || !filters.headers.length) {
							filters.headers = [{ name: header, label: header }];
						}
						if (!filters.items || !filters.items.length) {
							const itemName = filters.boq_item || item || "";
							if (itemName) {
								filters.items = [
									{
										name: itemName,
										title: itemName,
										uom: filters.uom || "",
									},
								];
							}
						}
						if (!filters.boq_item && item) filters.boq_item = item;
						syncSelectorOptions(filters);
						if (typeof callback === "function") callback(filters);
					},
				});
			}

			function reloadForContextChange(fieldname, value) {
				if (!filterState.boq_item) {
					currentPayload = null;
					currentContextKey = "";
					renderIntoWrap(
						'<div class="ct-lm-empty">' +
							escapeHtml(__("Select a BOQ Item to load the matrix.")) +
							"</div>"
					);
					return;
				}
				if (fieldname === "boq_header" || fieldname === "boq_item") {
					loadFilters(
						opts.project,
						filterState.boq_header,
						fieldname === "boq_header" ? "" : filterState.boq_item,
						function () {
							if (filterState.boq_item) loadMatrix();
						}
					);
					return;
				}
				loadMatrix();
			}

			function onFilterChanged(fieldname, value) {
				if (syncingFields) return;
				const nextValue = normalizeQty(value);
				const previousValue = normalizeQty(filterState[fieldname]);
				if (nextValue === previousValue) return;
				const previous = Object.assign({}, filterState);
				confirmDiscardEdits(
					function () {
						filterState[fieldname] = nextValue;
						if (fieldname === "boq_header") {
							filterState.boq_item = "";
							filterState.boq_item_stage = "";
							filterState.execution_breakdown = "";
							filterState.project_location = "";
							syncFieldValuesFromState();
						} else if (fieldname === "boq_item") {
							filterState.boq_item_stage = "";
							syncFieldValuesFromState();
						}
						loadSeq += 1;
						reloadForContextChange(fieldname, nextValue);
					},
					function () {
						filterState[fieldname] = previousValue;
						setDialogFieldValue(fieldname, previousValue);
					}
				);
			}

			function bindSelectorEvents() {
				SELECTOR_FIELDS.concat(["measurement_date"]).forEach(function (fieldname) {
					const field = d && d.fields_dict && d.fields_dict[fieldname];
					if (!field) return;
					const input = resolveNode(field.$input) || field.input || null;
					if (input && typeof input.addEventListener === "function") {
						input.addEventListener("change", function () {
							onFilterChanged(fieldname, readValue(input));
						});
					}
				});
			}

			function handlePrimaryAction(values) {
				if (saving) return;
				const incoming = values && typeof values === "object" ? values : {};
				let externalChange = false;
				FILTER_FIELDS.forEach(function (fieldname) {
					if (!Object.prototype.hasOwnProperty.call(incoming, fieldname)) return;
					const val = normalizeQty(incoming[fieldname]);
					if (val !== normalizeQty(filterState[fieldname])) {
						externalChange = true;
					}
				});
				if (externalChange) {
					const previousHeader = filterState.boq_header;
					const previousItem = filterState.boq_item;
					FILTER_FIELDS.forEach(function (fieldname) {
						if (!Object.prototype.hasOwnProperty.call(incoming, fieldname)) return;
						filterState[fieldname] = normalizeQty(incoming[fieldname]);
					});
					if (filterState.boq_header !== previousHeader) {
						filterState.boq_item = "";
						filterState.boq_item_stage = "";
						filterState.execution_breakdown = "";
						filterState.project_location = "";
					} else if (filterState.boq_item !== previousItem) {
						filterState.boq_item_stage = "";
					}
					loadSeq += 1;
					clearEdits();
					reloadForContextChange("boq_item", filterState.boq_item);
					fr.msgprint(
						__(
							"Matrix filters changed; refreshed the matrix for the selected filters."
						)
					);
					return;
				}
				const ctx = buildContext();
				if (!ctx.boq_item) {
					fr.msgprint(__("Select a Project, BOQ Header and BOQ Item first."));
					return;
				}
				if (
					!currentPayload ||
					!currentContext ||
					contextKey(ctx) !== currentContextKey ||
					currentPayload.boq_item !== ctx.boq_item ||
					currentPayload.boq_header !== ctx.boq_header ||
					(currentPayload.measurement_date &&
						normalizeQty(ctx.measurement_date) !==
							normalizeQty(currentPayload.measurement_date))
				) {
					loadMatrix();
					fr.msgprint(
						__(
							"Matrix refreshed for the selected filters. Review entries before saving."
						)
					);
					return;
				}
				const rows = collectMatrixRows(
					edits,
					entryModesByStageFromPayload(currentPayload),
					currentContextKey
				);
				if (!rows.length) {
					fr.msgprint(__("At least one non-blank matrix entry is required."));
					return;
				}
				saving = true;
				try {
					fr.call({
						method: "construction.api.location_matrix_api.save_location_matrix_draft",
						type: "POST",
						args: {
							project: opts.project,
							boq_header: ctx.boq_header,
							boq_item: ctx.boq_item,
							rows: rows,
							measurement_date: ctx.measurement_date || "",
							boq_item_stage: ctx.boq_item_stage || "",
							execution_breakdown: ctx.execution_breakdown || "",
							project_location: ctx.project_location || "",
							uom: ctx.uom || "",
						},
						callback: function (saveResult) {
							saving = false;
							const saved = (saveResult && saveResult.message) || {};
							clearEdits();
							if (d && typeof d.hide === "function") d.hide();
							if (typeof opts.on_saved === "function") {
								opts.on_saved(saved);
							} else if (fr.show_alert) {
								fr.show_alert({
									message: __("Draft Progress Measurement {0} created.", [
										saved.progress_measurement || "",
									]),
									indicator: "green",
								});
							}
						},
						// A validation error must release the in-flight guard so
						// the operator can correct the cell and retry the save.
						error: function () {
							saving = false;
						},
					});
				} catch (err) {
					saving = false;
					throw err;
				}
			}

			loadFilters(
				opts.project,
				filterState.boq_header,
				filterState.boq_item,
				function (filters) {
					const fields = buildSelectorFields(filters).concat([
						{
							fieldname: "measurement_date",
							fieldtype: "Date",
							label: __("Measurement Date"),
							default: filterState.measurement_date || "",
						},
						{ fieldname: "matrix_html", fieldtype: "HTML" },
					]);
					SELECTOR_FIELDS.concat(["measurement_date"]).forEach(function (fieldname) {
						const field = fields.find(function (f) {
							return f.fieldname === fieldname;
						});
						if (!field) return;
						if (fieldname === "boq_header") {
							field.default = filterState.boq_header || field.default;
						} else if (fieldname === "boq_item") {
							field.default = filterState.boq_item || field.default;
						}
						field.onchange = function () {
							onFilterChanged(fieldname, readFieldValue(fieldname, this));
						};
					});
					d = new fr.ui.Dialog({
						title: __("Site Progress Matrix"),
						fields: fields,
						primary_action_label: __("Save Matrix Draft"),
						primary_action: handlePrimaryAction,
					});
					d.show();
					ensureMatrixEvents();
					bindSelectorEvents();
					if (filterState.boq_item) {
						loadMatrix();
					}
				}
			);
			return {
				get payload() {
					return currentPayload;
				},
				get context() {
					return currentContext;
				},
				get dialog() {
					return d;
				},
				edits: edits,
				filterState: filterState,
				reload: loadMatrix,
			};
		}

		return {
			translate: translate,
			escapeHtml: escapeHtml,
			normalizeQty: normalizeQty,
			isBlankCell: isBlankCell,
			isExplicitZeroCell: isExplicitZeroCell,
			cellDisplayValue: cellDisplayValue,
			assertUomGuard: assertUomGuard,
			allowedEntryModesForCell: allowedEntryModesForCell,
			renderMatrix: renderMatrix,
			getCellInspector: getCellInspector,
			renderCellInspector: renderCellInspector,
			collectMatrixRows: collectMatrixRows,
			buildSelectorFields: buildSelectorFields,
			open: open,
		};
	}
);
