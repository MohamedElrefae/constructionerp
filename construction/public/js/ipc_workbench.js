/* Phase 2 Slice 2C Commercial Reconciliation Workbench (Section 18 & D12) */
(function (root) {
	"use strict";

	const ALLOWED_SANITIZER_ELEMENTS = [
		"div",
		"section",
		"header",
		"h1",
		"h2",
		"h3",
		"h4",
		"p",
		"span",
		"strong",
		"em",
		"code",
		"ul",
		"ol",
		"li",
		"table",
		"caption",
		"thead",
		"tbody",
		"tr",
		"th",
		"td",
		"a",
		"button",
		"label",
		"input",
		"select",
		"option",
		"textarea",
		"form",
		"fieldset",
		"legend",
		"br",
	];
	const ALLOWED_SANITIZER_ATTRIBUTES = [
		"class",
		"id",
		"role",
		"tabindex",
		"type",
		"value",
		"name",
		"for",
		"href",
		"target",
		"rel",
		"scope",
		"colspan",
		"disabled",
		"required",
		"selected",
		"checked",
		"rows",
		"step",
		"placeholder",
		"aria-label",
		"aria-labelledby",
		"aria-describedby",
		"aria-pressed",
		"data-label",
		"data-action",
		"data-boq-item",
		"data-boq-header",
		"data-filter-key",
		"data-tone",
		"data-role-type",
		"data-source-type",
		"data-cert-name",
		"data-rule-code",
		"data-field",
		"data-component-type",
	];

	const __ =
		typeof root !== "undefined" && typeof root.__ === "function"
			? root.__
			: function (text, args) {
					if (!Array.isArray(args)) {
						return text;
					}
					return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
						return args[Number(idx)] !== undefined ? String(args[Number(idx)]) : "";
					});
			  };

	function escapeHtml(val) {
		if (val === null || val === undefined) {
			return "";
		}
		return String(val)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	function sanitizeUntrustedHtml(rawHtml) {
		let html = String(rawHtml || "");
		html = html.replace(
			/<\s*(script|object|embed|applet|base|meta)\b[\s\S]*?<\/\s*\1\s*>/gi,
			""
		);
		html = html.replace(/<\s*(script|object|embed|applet|base|meta|iframe)\b[^>]*\/?>/gi, "");
		html = html.replace(/\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "");
		html = html.replace(/(href|src)\s*=\s*(['"])\s*javascript:[\s\S]*?\2/gi, "$1=$2#$2");
		return html;
	}

	function safeSetHtml(el, rawHtml) {
		if (!el) return;
		const clean = sanitizeUntrustedHtml(rawHtml);
		if (
			typeof Element !== "undefined" &&
			"setHTML" in Element.prototype &&
			typeof el.setHTML === "function"
		) {
			try {
				el.setHTML(clean, {
					sanitizer: {
						elements: ALLOWED_SANITIZER_ELEMENTS,
						attributes: ALLOWED_SANITIZER_ATTRIBUTES,
					},
				});
				return;
			} catch (_err) {
				// Fallback to strict pre-escaped DOM assignment below
			}
		}
		el.innerHTML = clean;
	}

	function isSafeSameOriginUrl(url) {
		if (!url || typeof url !== "string") return false;
		const trimmed = url.trim();
		if (trimmed.startsWith("/files/") || trimmed.startsWith("/private/files/")) {
			return true;
		}
		return trimmed.startsWith("/api/method/");
	}

	function formatAmount(val, currency, precision) {
		if (val === null || val === undefined || val === "") {
			return "—";
		}
		const str = String(val);
		if (Number.isNaN(Number(str))) {
			return escapeHtml(str);
		}
		const prec = Number.isInteger(precision) ? precision : 2;
		const num = Number(str);
		const formatted = num.toLocaleString("en-US", {
			minimumFractionDigits: prec,
			maximumFractionDigits: prec,
		});
		return currency ? `${escapeHtml(currency)} ${formatted}` : formatted;
	}

	function filterWorkbenchItems(items, activeFilters) {
		const list = Array.isArray(items) ? items : [];
		const f = activeFilters || {};
		const query = (f.searchText || "").trim().toLowerCase();
		return list.filter(function (row) {
			if (f.varianceOnly && !row.has_variance) return false;
			if (f.wipOnly && !row.has_wip) return false;
			if (f.voAttentionOnly && !row.is_vo_attention) return false;
			if (f.negativeOnly && !row.is_negative_line) return false;
			if (query) {
				const haystack = [
					row.boq_item,
					row.boq_header,
					row.boq_structure,
					row.wbs_path_summary,
					row.override_reason_code,
				]
					.join(" ")
					.toLowerCase();
				if (!haystack.includes(query)) return false;
			}
			return true;
		});
	}

	function computeWorkbenchBadgeSummary(data) {
		const items = Array.isArray(data && data.items) ? data.items : [];
		return {
			total: items.length,
			variance: items.filter((r) => !!r.has_variance).length,
			wip: items.filter((r) => !!r.has_wip).length,
			voAttention: items.filter((r) => !!r.is_vo_attention).length,
			negative: items.filter((r) => !!r.is_negative_line).length,
		};
	}

	function renderKpiRibbonHtml(data) {
		const k = (data && data.kpis) || {};
		const cur = k.currency || "EGP";
		const prec = Number(k.rounding_precision || 2);
		const cards = [
			{
				label: __("Contract Revised Value"),
				value: formatAmount(k.contract_revised_value, cur, prec),
				tone: "info",
			},
			{
				label: __("Cumulative Accepted Measured Value"),
				value: formatAmount(k.cumulative_accepted_measured_value, cur, prec),
				tone: "info",
			},
			{
				label: __("System Calculated Gross"),
				value: formatAmount(k.system_calculated_gross, cur, prec),
				tone: "info",
			},
			{
				label: __("Owner Certified Gross"),
				value: formatAmount(k.owner_certified_gross, cur, prec),
				tone: "info",
			},
			{
				label: __("Approved Gross"),
				value: formatAmount(k.approved_gross, cur, prec),
				tone: "success",
			},
			{
				label: __("Total Override Variance"),
				value: formatAmount(k.gross_override_variance, cur, prec),
				tone: Number(k.gross_override_variance || 0) !== 0 ? "warning" : "info",
			},
			{
				label: __("Approved Net Payable"),
				value: formatAmount(k.approved_net_payable, cur, prec),
				tone: Number(k.approved_net_payable || 0) < 0 ? "danger" : "success",
			},
			{
				label: __("Total Uncertified WIP Value"),
				value: formatAmount(k.total_uncertified_wip_value, cur, prec),
				tone: Number(k.total_uncertified_wip_value || 0) > 0 ? "warning" : "info",
			},
			{
				label: __("Remaining Advance Balance"),
				value: k.remaining_advance_balance_available
					? formatAmount(k.remaining_advance_balance, cur, prec)
					: escapeHtml(k.remaining_advance_balance),
				tone: k.remaining_advance_balance_available ? "info" : "warning",
			},
			{
				label: __("Initial Retention Held"),
				value: k.initial_retention_held_available
					? formatAmount(k.initial_retention_held, cur, prec)
					: escapeHtml(k.initial_retention_held),
				tone: k.initial_retention_held_available ? "info" : "warning",
			},
			{
				label: __("Final Retention Held"),
				value: k.final_retention_held_available
					? formatAmount(k.final_retention_held, cur, prec)
					: escapeHtml(k.final_retention_held),
				tone: k.final_retention_held_available ? "info" : "warning",
			},
		];
		return (
			'<section class="ct-ipc-kpi-grid" aria-label="' +
			escapeHtml(__("Commercial Reconciliation KPIs")) +
			'">' +
			cards
				.map(function (c) {
					return (
						'<div class="ct-ipc-kpi-card" data-tone="' +
						escapeHtml(c.tone) +
						'">' +
						'<div class="ct-ipc-kpi-label">' +
						escapeHtml(c.label) +
						"</div>" +
						'<div class="ct-ipc-kpi-value">' +
						c.value +
						"</div>" +
						"</div>"
					);
				})
				.join("") +
			"</section>"
		);
	}

	function renderItemsTableHtml(items, options) {
		const list = Array.isArray(items) ? items : [];
		const opts = options || {};
		const cur = opts.currency || "EGP";
		const prec = Number(opts.precision || 2);
		const canEdit = Boolean(opts.canEditOverrides);

		if (list.length === 0) {
			return (
				'<p class="text-muted">' +
				escapeHtml(__("No BOQ items match the active filters.")) +
				"</p>"
			);
		}

		const rowsHtml = list
			.map(function (row) {
				const rowClasses = [
					row.has_variance ? "is-variance" : "",
					row.is_negative_line ? "is-negative" : "",
				]
					.filter(Boolean)
					.join(" ");
				const badges = [];
				if (row.is_vo_attention) {
					badges.push(
						'<span class="ct-ipc-badge is-vo">' +
							escapeHtml(__("VO Attention Required")) +
							"</span>"
					);
				}
				if (row.is_negative_line) {
					badges.push(
						'<span class="ct-ipc-badge is-neg">' +
							escapeHtml(row.negative_classification || __("Negative Line")) +
							"</span>"
					);
				}
				const overrideBtn = canEdit
					? '<button type="button" class="ct-ipc-action-btn" data-action="edit-override" data-boq-item="' +
					  escapeHtml(row.boq_item) +
					  '" data-boq-header="' +
					  escapeHtml(row.boq_header) +
					  '">' +
					  escapeHtml(__("Override")) +
					  "</button>"
					: "";

				return (
					'<tr class="' +
					rowClasses +
					'">' +
					'<th scope="row">' +
					escapeHtml(row.boq_item) +
					(row.boq_header
						? ' <div class="text-muted">' + escapeHtml(row.boq_header) + "</div>"
						: "") +
					(badges.length ? "<div>" + badges.join(" ") + "</div>" : "") +
					"</th>" +
					'<td data-label="' +
					escapeHtml(__("Measured / Prior / Certified")) +
					'" class="is-num">' +
					escapeHtml(row.accepted_measured_cum_qty) +
					" / " +
					escapeHtml(row.prior_certified_cum_qty) +
					" / <strong>" +
					escapeHtml(row.current_certified_cum_qty) +
					"</strong></td>" +
					'<td data-label="' +
					escapeHtml(__("Uncertified WIP")) +
					'" class="is-num">' +
					escapeHtml(row.uncertified_wip_qty) +
					" (" +
					formatAmount(row.uncertified_wip_value, cur, prec) +
					")</td>" +
					'<td data-label="' +
					escapeHtml(__("Tolerance Ceiling")) +
					'" class="is-num">' +
					escapeHtml(row.tolerance_reference_qty) +
					" / " +
					escapeHtml(row.tolerance_ceiling_qty) +
					(Number(row.beyond_tolerance_exposure_qty || 0) > 0
						? ' <span class="ct-ipc-badge is-vo">+' +
						  escapeHtml(row.beyond_tolerance_exposure_qty) +
						  "</span>"
						: "") +
					"</td>" +
					'<td data-label="' +
					escapeHtml(__("System / Owner / Approved")) +
					'" class="is-num">' +
					formatAmount(row.system_calculated_value, cur, prec) +
					" / " +
					formatAmount(row.owner_certified_value, cur, prec) +
					" / <strong>" +
					formatAmount(row.approved_value, cur, prec) +
					"</strong></td>" +
					'<td data-label="' +
					escapeHtml(__("Variance")) +
					'" class="is-num">' +
					escapeHtml(row.variance_qty) +
					" qty / " +
					formatAmount(row.variance_value, cur, prec) +
					(row.override_reason_code
						? "<div>" + escapeHtml(row.override_reason_code) + "</div>"
						: "") +
					"</td>" +
					'<td data-label="' +
					escapeHtml(__("Actions")) +
					'">' +
					'<button type="button" class="ct-ipc-action-btn" data-action="inspect-evidence" data-boq-item="' +
					escapeHtml(row.boq_item) +
					'">' +
					escapeHtml(__("Evidence")) +
					"</button> " +
					'<button type="button" class="ct-ipc-action-btn" data-action="inspect-bands" data-boq-item="' +
					escapeHtml(row.boq_item) +
					'">' +
					escapeHtml(__("Rate Bands")) +
					"</button> " +
					overrideBtn +
					"</td>" +
					"</tr>"
				);
			})
			.join("");

		return (
			'<div tabindex="0" role="region" aria-labelledby="ct-ipc-items-caption" class="ct-ipc-table-wrapper">' +
			'<table class="ct-ipc-table">' +
			'<caption id="ct-ipc-items-caption">' +
			escapeHtml(__("BOQ Item Reconciliation Schedule")) +
			"</caption>" +
			"<thead><tr>" +
			'<th scope="col">' +
			escapeHtml(__("BOQ Item & Header")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Measured / Prior / Certified")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Uncertified WIP")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Tolerance Ref / Ceiling")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("System / Owner / Approved")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Variance")) +
			"</th>" +
			'<th scope="col">' +
			escapeHtml(__("Actions")) +
			"</th>" +
			"</tr></thead>" +
			"<tbody>" +
			rowsHtml +
			"</tbody></table></div>"
		);
	}

	function renderOpeningExternalReconciliationHtml(
		docContext,
		currency,
		precision,
		headerDoctype
	) {
		if (!docContext || Number(docContext.is_opening_baseline || 0) !== 1) {
			return "";
		}
		if (headerDoctype === "IPC Contract Certificate") {
			return "";
		}
		if (docContext.doctype && docContext.doctype !== "IPC Calculation") {
			return "";
		}
		const cur = currency || docContext.currency || "EGP";
		const prec = Number(precision || 2);
		const invoiced = docContext.opening_external_invoiced_total || 0;
		const collected = docContext.opening_external_collected_total || 0;
		const arBalance = docContext.opening_external_ar_balance || 0;
		const refText = String(docContext.opening_external_reconciliation_ref || "").trim();
		const evidenceRaw = String(
			docContext.opening_external_reconciliation_evidence || ""
		).trim();
		const hasPositiveTotals = Number(invoiced || 0) > 0 || Number(collected || 0) > 0;
		const hasRef = refText.length > 0;
		const isLocked = String(docContext.status || "") === "Opening Locked";

		let evidenceHtml = "—";
		if (evidenceRaw) {
			if (isSafeSameOriginUrl(evidenceRaw)) {
				const safeHref = escapeHtml(evidenceRaw);
				evidenceHtml =
					'<a href="' +
					safeHref +
					'" target="_blank" rel="noopener">' +
					safeHref +
					"</a>";
			} else {
				evidenceHtml = escapeHtml(evidenceRaw);
			}
		}

		const refTone = hasPositiveTotals ? (hasRef ? "success" : "warning") : "info";
		const badgeClass =
			hasPositiveTotals && !hasRef ? "is-vo" : isLocked ? "is-ok" : "is-blocked";
		const statusMsg =
			hasPositiveTotals && !hasRef
				? __(
						"Opening external reconciliation reference is required before locking IPC-000. Save and reload after editing opening fields."
				  )
				: isLocked
				? __("Opening external reconciliation is locked with IPC-000.")
				: __(
						"Save and reload IPC-000 after editing opening external totals so the server derives the AR balance before verification or locking."
				  );

		return (
			'<section class="ct-ipc-panel ct-ipc-opening-external-panel">' +
			"<h3>" +
			escapeHtml(__("Opening External Reconciliation (IPC-000)")) +
			"</h3>" +
			'<div class="ct-ipc-kpi-grid">' +
			'<div class="ct-ipc-kpi-card" data-tone="info">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(__("Opening External Invoiced Total")) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			formatAmount(invoiced, cur, prec) +
			"</div></div>" +
			'<div class="ct-ipc-kpi-card" data-tone="info">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(__("Opening External Collected Total")) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			formatAmount(collected, cur, prec) +
			"</div></div>" +
			'<div class="ct-ipc-kpi-card" data-tone="' +
			(Number(arBalance || 0) > 0 ? "warning" : "info") +
			'">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(__("Opening External AR Balance")) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			formatAmount(arBalance, cur, prec) +
			"</div></div>" +
			'<div class="ct-ipc-kpi-card" data-tone="' +
			refTone +
			'">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(__("Opening External Reconciliation Ref")) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			escapeHtml(refText || "—") +
			"</div></div>" +
			'<div class="ct-ipc-kpi-card" data-tone="info">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(__("Opening External Reconciliation Evidence")) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			evidenceHtml +
			"</div></div>" +
			"</div>" +
			'<p class="ct-ipc-badge ' +
			badgeClass +
			'" role="status">' +
			escapeHtml(statusMsg) +
			"</p>" +
			"</section>"
		);
	}

	function renderCommercialAdjustmentCalloutHtml(summaryRows, currency, precision) {
		const rows = Array.isArray(summaryRows) ? summaryRows : [];
		const row = rows.find(function (r) {
			return r && r.component_type === "Commercial Adjustment";
		});
		if (!row) {
			return "";
		}
		const cur = currency || "EGP";
		const prec = Number(precision || 2);
		const approved = Number(row.approved_amount || 0);
		const approvedText = formatAmount(row.approved_amount, cur, prec);
		const systemText = formatAmount(row.system_calculated_amount, cur, prec);
		const ownerText = formatAmount(row.owner_certified_amount, cur, prec);

		let toneAttr = "";
		let titleText = "";
		let detailText = "";
		if (approved > 0) {
			toneAttr = ' data-tone="warning"';
			titleText = __("Positive Commercial Adjustment — Taxable Invoice Base");
			detailText = __(
				"Approved {0} (System {1}, Owner {2}). Enters the Sales Invoice taxable base (expected invoice net before VAT).",
				[approvedText, systemText, ownerText]
			);
		} else if (approved < 0) {
			toneAttr = ' data-tone="danger"';
			titleText = __("Negative Commercial Adjustment — Settlement Deduction");
			detailText = __(
				"Approved {0} (System {1}, Owner {2}). Applied as a settlement deduction and excluded from the taxable invoice base.",
				[approvedText, systemText, ownerText]
			);
		} else {
			titleText = __("Zero Commercial Adjustment — Neutral");
			detailText = __(
				"Approved {0} (System {1}, Owner {2}). No impact on the taxable invoice base or settlement deductions.",
				[approvedText, systemText, ownerText]
			);
		}

		return (
			'<div class="ct-ipc-kpi-card ct-ipc-commercial-adj-callout"' +
			toneAttr +
			' role="status">' +
			'<div class="ct-ipc-kpi-label">' +
			escapeHtml(titleText) +
			"</div>" +
			'<div class="ct-ipc-kpi-value">' +
			escapeHtml(detailText) +
			"</div></div>"
		);
	}

	const TERMINAL_WORKBENCH_STATUSES = new Set([
		"Commercial Approved",
		"Opening Locked",
		"Rejected",
		"Superseded",
	]);
	const NON_EDITABLE_SUMMARY_COMPONENTS = new Set([
		"Gross Certified Work (Original)",
		"Gross Certified Work (Variations)",
		"Gross Certified Value (Total)",
		"Approved Net Payable",
	]);

	function isEditableSummaryComponent(componentType) {
		const comp = String(componentType || "").trim();
		return Boolean(comp) && !NON_EDITABLE_SUMMARY_COMPONENTS.has(comp);
	}

	function canEditFinancialSummary(data) {
		const h = (data && data.header) || {};
		if (!h.can_edit_overrides) return false;
		if (Number(h.is_opening_baseline || 0) === 1) return false;
		if (TERMINAL_WORKBENCH_STATUSES.has(String(h.status || ""))) return false;
		if (h.doctype === "IPC Calculation" && h.contract_certificate) return false;
		const mode = String((data && data.deduction_mode) || "Manual Verified Summary");
		if (mode && mode !== "Manual Verified Summary") return false;
		return true;
	}

	function buildItemOverridePayload(isCert, row, values) {
		const v = values || {};
		const qtyVal =
			v.current_certified_cum_qty === undefined ? "" : v.current_certified_cum_qty;
		const capVal = v.committee_cap_qty;
		const valVal = v.owner_certified_value === undefined ? "" : v.owner_certified_value;
		const entry = {
			boq_item: row.boq_item,
			current_certified_cum_qty: qtyVal,
			committee_cap_qty:
				capVal === "" || capVal === null || capVal === undefined ? null : capVal,
			owner_certified_value: valVal,
			approved_value: valVal,
			override_reason_code: v.override_reason_code || "",
			override_reason: v.override_reason || "",
			supporting_evidence: v.supporting_evidence || "",
			negative_classification: v.negative_classification || "None",
		};
		return isCert ? { [row.boq_header]: [entry] } : [entry];
	}

	function buildSummaryOverridesPayload(summaryRows, input) {
		const rows = Array.isArray(summaryRows) ? summaryRows : [];
		const opts = input || {};
		const amounts = opts.amounts || {};
		const initialAmounts = opts.initialAmounts || null;
		const reasonCode = String(
			opts.reasonCode !== undefined ? opts.reasonCode : opts.reason_code || ""
		).trim();
		const reason = String(
			opts.reason !== undefined ? opts.reason : opts.reason_text || ""
		).trim();
		const evidence = String(
			opts.supportingEvidence !== undefined
				? opts.supportingEvidence
				: opts.supporting_evidence || ""
		).trim();
		const overrides = [];
		rows.forEach(function (row) {
			const comp = row && row.component_type;
			if (!isEditableSummaryComponent(comp)) return;
			if (!Object.prototype.hasOwnProperty.call(amounts, comp)) return;
			const rawAmount = amounts[comp];
			const amount =
				rawAmount === null || rawAmount === undefined ? "" : String(rawAmount).trim();
			if (amount === "" || !Number.isFinite(Number(amount))) return;
			if (initialAmounts && Object.prototype.hasOwnProperty.call(initialAmounts, comp)) {
				const rawInitial = initialAmounts[comp];
				const initial =
					rawInitial === null || rawInitial === undefined
						? ""
						: String(rawInitial).trim();
				if (initial === amount) return;
			}
			overrides.push({
				component_type: comp,
				owner_certified_amount: amount,
				approved_amount: amount,
				variance_reason_code: reasonCode,
				variance_reason: reason,
				supporting_evidence: evidence,
			});
		});
		return {
			summary_overrides: overrides,
			net_override_reason_code: reasonCode,
			net_override_reason: reason,
		};
	}

	function renderFinancialSummaryHtml(summaryRows, currency, precision, options) {
		const rows = Array.isArray(summaryRows) ? summaryRows : [];
		const cur = currency || "EGP";
		const prec = Number(precision || 2);
		const canEdit =
			typeof options === "boolean" ? options : Boolean(options && options.canEdit);
		const editActionHtml = canEdit
			? '<div class="ct-ipc-wb-toolbar">' +
			  '<button type="button" class="ct-ipc-action-btn" data-action="edit-summary-overrides">' +
			  escapeHtml(__("Edit Financial Summary Overrides")) +
			  "</button></div>"
			: "";
		return (
			'<section class="ct-ipc-panel">' +
			"<h3>" +
			escapeHtml(__("Financial Summary Reconciliation (AD-07)")) +
			"</h3>" +
			editActionHtml +
			'<div tabindex="0" role="region" aria-label="' +
			escapeHtml(__("Financial Summary Reconciliation")) +
			'" class="ct-ipc-table-wrapper">' +
			'<table class="ct-ipc-table">' +
			"<thead><tr>" +
			'<th scope="col">' +
			escapeHtml(__("Component")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("System")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Owner")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Approved")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Variance")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Prior -> Current Cum")) +
			"</th>" +
			"</tr></thead><tbody>" +
			rows
				.map(function (r) {
					return (
						"<tr>" +
						'<th scope="row">' +
						escapeHtml(r.component_type) +
						"</th>" +
						'<td data-label="' +
						escapeHtml(__("System")) +
						'" class="is-num">' +
						formatAmount(r.system_calculated_amount, cur, prec) +
						"</td>" +
						'<td data-label="' +
						escapeHtml(__("Owner")) +
						'" class="is-num">' +
						formatAmount(r.owner_certified_amount, cur, prec) +
						"</td>" +
						'<td data-label="' +
						escapeHtml(__("Approved")) +
						'" class="is-num"><strong>' +
						formatAmount(r.approved_amount, cur, prec) +
						"</strong></td>" +
						'<td data-label="' +
						escapeHtml(__("Variance")) +
						'" class="is-num">' +
						formatAmount(r.variance_amount, cur, prec) +
						"</td>" +
						'<td data-label="' +
						escapeHtml(__("Prior -> Current Cum")) +
						'" class="is-num">' +
						formatAmount(r.cumulative_previous_amount, cur, prec) +
						" -> " +
						formatAmount(r.cumulative_current_amount, cur, prec) +
						"</td></tr>"
					);
				})
				.join("") +
			"</tbody></table></div>" +
			renderCommercialAdjustmentCalloutHtml(rows, cur, prec) +
			"</section>"
		);
	}

	function renderD12StatusPanelHtml(data) {
		const header = (data && data.header) || {};
		const d12 = (data && data.d12_summary) || {};
		const adjustments = Array.isArray(data && data.adjustments) ? data.adjustments : [];
		const canStamp = header.status === "Pending Reconciliation" && d12.is_negative_net;

		const fd06Notice = d12.fd06_invoicing_blocked
			? '<p class="ct-ipc-badge is-neg" role="status">' +
			  escapeHtml(d12.fd06_block_message) +
			  "</p>"
			: "";

		const stampButtons = canStamp
			? '<div class="ct-ipc-wb-toolbar">' +
			  '<button type="button" class="ct-ipc-action-btn" data-action="d12-stamp" data-role-type="QS">' +
			  escapeHtml(__("Record QS Stamp")) +
			  "</button>" +
			  '<button type="button" class="ct-ipc-action-btn" data-action="d12-stamp" data-role-type="Commercial">' +
			  escapeHtml(__("Record Commercial Stamp")) +
			  "</button>" +
			  '<button type="button" class="ct-ipc-action-btn" data-action="d12-stamp" data-role-type="Finance">' +
			  escapeHtml(__("Record Finance Stamp")) +
			  "</button>" +
			  "</div>"
			: "";

		const adjHtml =
			adjustments.length > 0
				? "<ul>" +
				  adjustments
						.map(function (a) {
							return (
								'<li><a href="/app/ipc-adjustment/' +
								encodeURIComponent(a.name) +
								'">' +
								escapeHtml(a.name) +
								"</a> — " +
								escapeHtml(a.adjustment_type) +
								" (" +
								escapeHtml(a.status) +
								", " +
								escapeHtml(a.variance) +
								")</li>"
							);
						})
						.join("") +
				  "</ul>"
				: '<p class="text-muted">' +
				  escapeHtml(__("No governed IPC Adjustments linked.")) +
				  "</p>";

		return (
			'<section class="ct-ipc-panel">' +
			"<h3>" +
			escapeHtml(__("D12 Negative & Adjustment Governance")) +
			"</h3>" +
			"<ul>" +
			"<li>" +
			escapeHtml(__("Case 1 Negative Lines: {0}", [d12.negative_line_count || 0])) +
			"</li>" +
			"<li>" +
			escapeHtml(
				__("Case 2 Negative Net Status: {0}", [
					d12.is_negative_net
						? __("Pending 3-Party Reconciliation")
						: __("Not Triggered"),
				])
			) +
			" (QS: " +
			escapeHtml(d12.qs_reconciled_by || "—") +
			" | Comm: " +
			escapeHtml(d12.commercial_approver || "—") +
			" | Fin: " +
			escapeHtml(d12.finance_verified_by || "—") +
			")</li>" +
			"<li>" +
			escapeHtml(
				__("Case 3 Zero-Net / FD-12 Status: {0}", [
					header.invoicing_status || "Pending Invoice",
				])
			) +
			"</li>" +
			"</ul>" +
			fd06Notice +
			stampButtons +
			"<h4>" +
			escapeHtml(__("Case 4 Linked IPC Adjustments ({0})", [adjustments.length])) +
			"</h4>" +
			adjHtml +
			"</section>"
		);
	}

	function renderEvidenceDrawerContent(item, snapshots, header) {
		const snapList = Array.isArray(snapshots) ? snapshots : [];
		const h = header || {};
		const snapRows = snapList
			.map(function (s) {
				const pmLinks = (s.progress_measurement_ids || [])
					.map(function (pm) {
						return (
							'<a href="/app/progress-measurement/' +
							encodeURIComponent(pm) +
							'" target="_blank" rel="noopener">' +
							escapeHtml(pm) +
							"</a>"
						);
					})
					.join(", ");
				const revLinks = (s.revision_ids || [])
					.map(function (rev) {
						return (
							'<a href="/app/boq-quantity-revision/' +
							encodeURIComponent(rev) +
							'" target="_blank" rel="noopener">' +
							escapeHtml(rev) +
							"</a>"
						);
					})
					.join(", ");
				return (
					"<tr>" +
					'<th scope="row">' +
					escapeHtml(s.boq_item_stage || s.node_type) +
					"</th>" +
					"<td>" +
					escapeHtml(s.location_ref || s.wbs_path_snapshot || "—") +
					"</td>" +
					'<td class="is-num">' +
					escapeHtml(s.cum_accepted_qty) +
					"</td>" +
					'<td class="is-num">' +
					escapeHtml(s.percent_retention) +
					"%</td>" +
					"<td>" +
					(pmLinks || "—") +
					"</td>" +
					"<td>" +
					(revLinks || "—") +
					"</td></tr>"
				);
			})
			.join("");

		const pdfMeta = h.owner_ipc_document
			? "<p><strong>" +
			  escapeHtml(__("Owner Signed PDF Reference")) +
			  ":</strong> " +
			  escapeHtml(h.owner_ipc_reference || "—") +
			  "<br><strong>SHA-256:</strong> <code>" +
			  escapeHtml(h.owner_ipc_document_hash || "—") +
			  "</code></p>"
			: '<p class="text-muted">' +
			  escapeHtml(__("No signed consultant PDF attached yet.")) +
			  "</p>";

		return (
			"<p><strong>" +
			escapeHtml(item ? item.boq_item : "") +
			"</strong> — " +
			escapeHtml((item && item.wbs_path_summary) || "") +
			"</p>" +
			'<div tabindex="0" role="region" aria-label="' +
			escapeHtml(__("Frozen Measurement Snapshot")) +
			'" class="ct-ipc-table-wrapper">' +
			'<table class="ct-ipc-table"><thead><tr>' +
			'<th scope="col">' +
			escapeHtml(__("Stage / Node")) +
			"</th>" +
			'<th scope="col">' +
			escapeHtml(__("Location / WBS")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Cum Accepted")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Progress Ded %")) +
			"</th>" +
			'<th scope="col">' +
			escapeHtml(__("Progress Measurements")) +
			"</th>" +
			'<th scope="col">' +
			escapeHtml(__("BOQ Revisions")) +
			"</th>" +
			"</tr></thead><tbody>" +
			(snapRows ||
				'<tr><td colspan="6">' +
					escapeHtml(__("No measurement snapshot rows recorded.")) +
					"</td></tr>") +
			"</tbody></table></div>" +
			pdfMeta +
			'<div class="ct-ipc-pdf-slot"></div>'
		);
	}

	function renderRateBandsContent(item) {
		const bands = Array.isArray(item && item.rate_bands) ? item.rate_bands : [];
		if (bands.length === 0) {
			return (
				"<p>" +
				escapeHtml(
					__("Uniform contract rate: {0} ({1})", [
						(item && item.applicable_rate) || "0",
						(item && item.rate_basis_snapshot) || "Contract Rate Unchanged",
					])
				) +
				"</p>"
			);
		}
		return (
			"<p><strong>" +
			escapeHtml((item && item.rate_basis_snapshot) || "") +
			"</strong></p>" +
			'<table class="ct-ipc-table"><thead><tr>' +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("From Qty")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("To Qty")) +
			"</th>" +
			'<th scope="col" class="is-num">' +
			escapeHtml(__("Unit Rate")) +
			"</th>" +
			"</tr></thead><tbody>" +
			bands
				.map(function (b) {
					return (
						"<tr>" +
						'<td class="is-num">' +
						escapeHtml(b.from_qty !== undefined ? b.from_qty : b.start_qty || "0") +
						"</td>" +
						'<td class="is-num">' +
						escapeHtml(b.to_qty !== undefined && b.to_qty !== null ? b.to_qty : "∞") +
						"</td>" +
						'<td class="is-num">' +
						escapeHtml(b.rate !== undefined ? b.rate : b.unit_price || "0") +
						"</td></tr>"
					);
				})
				.join("") +
			"</tbody></table>"
		);
	}

	function attachPdfIframeSafe(containerEl, pdfUrl, titleText) {
		if (!containerEl || !isSafeSameOriginUrl(pdfUrl)) return;
		const slot = containerEl.querySelector(".ct-ipc-pdf-slot");
		if (!slot) return;
		slot.textContent = "";
		const iframe = document.createElement("iframe");
		iframe.title = titleText || "Owner Signed IPC Document";
		iframe.src = pdfUrl;
		iframe.style.width = "100%";
		iframe.style.height = "360px";
		iframe.style.border = "1px solid var(--border-color, #cbd5e1)";
		iframe.style.borderRadius = "6px";
		slot.appendChild(iframe);
	}

	function openNativeDialog(opts) {
		const doc = typeof document !== "undefined" ? document : null;
		if (!doc || !doc.body || typeof doc.createElement !== "function") {
			return null;
		}
		const dialogId = (opts && opts.id) || "ct-ipc-modal-dialog";
		const existing = doc.getElementById(dialogId);
		if (existing) existing.remove();

		const dialog = doc.createElement("dialog");
		dialog.id = dialogId;
		dialog.className = "ct-ipc-dialog";
		const titleId = `${dialogId}-title`;
		dialog.setAttribute("aria-labelledby", titleId);
		if (opts && opts.allowBackdropClose) {
			dialog.setAttribute("closedby", "any");
		}

		const headerEl = doc.createElement("div");
		headerEl.className = "ct-ipc-dialog-header";
		const h1 = doc.createElement("h1");
		h1.id = titleId;
		h1.textContent = (opts && opts.title) || "";
		const closeBtn = doc.createElement("button");
		closeBtn.type = "button";
		closeBtn.className = "ct-ipc-action-btn";
		closeBtn.textContent = __("Close");
		closeBtn.addEventListener("click", function () {
			if (typeof dialog.close === "function") dialog.close("close");
		});
		headerEl.appendChild(h1);
		headerEl.appendChild(closeBtn);

		const bodyEl = doc.createElement("div");
		bodyEl.className = "ct-ipc-dialog-body";
		if (opts && opts.bodyHtml) {
			safeSetHtml(bodyEl, opts.bodyHtml);
		}
		if (opts && typeof opts.onBuildDom === "function") {
			opts.onBuildDom(bodyEl, dialog);
		}

		dialog.appendChild(headerEl);
		dialog.appendChild(bodyEl);
		doc.body.appendChild(dialog);

		if (
			opts &&
			opts.allowBackdropClose &&
			typeof HTMLDialogElement !== "undefined" &&
			!("closedBy" in HTMLDialogElement.prototype)
		) {
			let pressedOutside = false;
			const outside = function (e) {
				const r = dialog.getBoundingClientRect();
				return (
					e.clientX < r.left ||
					e.clientX > r.right ||
					e.clientY < r.top ||
					e.clientY > r.bottom
				);
			};
			dialog.addEventListener("pointerdown", function (e) {
				pressedOutside = outside(e);
			});
			dialog.addEventListener("pointerup", function (e) {
				if (pressedOutside && outside(e) && typeof dialog.close === "function") {
					dialog.close("backdrop");
				}
			});
		}

		dialog.addEventListener("close", function () {
			const retVal = dialog.returnValue || "";
			dialog.returnValue = "";
			if (opts && typeof opts.onClose === "function") {
				opts.onClose(retVal);
			}
			dialog.remove();
		});

		if (typeof dialog.showModal === "function") {
			dialog.showModal();
		} else {
			dialog.setAttribute("open", "");
		}
		return dialog;
	}

	function renderDeductionScheduleHtml(data) {
		const lines = Array.isArray(data && data.deduction_lines) ? data.deduction_lines : [];
		const rules = Array.isArray(data && data.deduction_rules) ? data.deduction_rules : [];
		const neg = (data && data.negative_supply) || {};
		const h = (data && data.header) || {};
		const cur = (data && data.kpis && data.kpis.currency) || h.currency || "EGP";
		const prec = Number((data && data.kpis && data.kpis.rounding_precision) || 2);
		if (!rules.length) {
			return "";
		}
		const governed = lines.length > 0;
		return (
			'<section class="ct-ipc-panel ct-ipc-deduction-panel">' +
			"<h3>" +
			escapeHtml(__("Contract Deduction Schedule (3B)")) +
			"</h3>" +
			'<p class="text-muted">' +
			escapeHtml(__("Mode: {0}", [data.deduction_mode || "Manual Verified Summary"])) +
			" · " +
			escapeHtml(
				__("Schedule Hash: {0}", [(data.deduction_schedule_hash || "").slice(0, 16)])
			) +
			" · " +
			escapeHtml(
				__("Taxable Base (period): {0} / effective {1}", [
					formatAmount(data.taxable_base_period_snapshot || "0", cur, prec),
					formatAmount(data.taxable_base_period_effective_snapshot || "0", cur, prec),
				])
			) +
			"</p>" +
			(governed
				? '<div class="ct-ipc-table-wrapper" tabindex="0" role="region" aria-label="' +
				  escapeHtml(__("Contract Deduction Schedule")) +
				  '"><table class="ct-ipc-table"><thead><tr>' +
				  "<th>" +
				  escapeHtml(__("Rule")) +
				  "</th><th>" +
				  escapeHtml(__("Bucket")) +
				  "</th><th>" +
				  escapeHtml(__("Basis")) +
				  '</th><th class="is-num">' +
				  escapeHtml(__("Prior Cum")) +
				  '</th><th class="is-num">' +
				  escapeHtml(__("System")) +
				  '</th><th class="is-num">' +
				  escapeHtml(__("Owner")) +
				  '</th><th class="is-num">' +
				  escapeHtml(__("Approved")) +
				  '</th><th class="is-num">' +
				  escapeHtml(__("Variance")) +
				  "</th><th>" +
				  escapeHtml(__("Reason / Evidence")) +
				  "</th></tr></thead><tbody>" +
				  lines
						.map(function (l) {
							const reason = [
								l.variance_reason_code,
								l.variance_reason,
								l.supporting_evidence,
							]
								.filter(Boolean)
								.join(" — ");
							return (
								'<tr><th scope="row">' +
								escapeHtml(l.rule_code) +
								"</th><td>" +
								escapeHtml(l.summary_bucket) +
								"</td><td>" +
								escapeHtml(
									[l.basis_amount_used, l.applied_rate_or_fixed]
										.filter(Boolean)
										.join(" @ ")
								) +
								'</td><td class="is-num">' +
								formatAmount(l.prior_approved_cum_amount, cur, prec) +
								'</td><td class="is-num">' +
								formatAmount(l.system_cum_amount, cur, prec) +
								'</td><td class="is-num">' +
								formatAmount(l.owner_cum_amount, cur, prec) +
								'</td><td class="is-num"><strong>' +
								formatAmount(l.approved_cum_amount, cur, prec) +
								'</strong></td><td class="is-num">' +
								formatAmount(l.variance_amount, cur, prec) +
								"</td><td>" +
								escapeHtml(reason || "—") +
								"</td></tr>"
							);
						})
						.join("") +
				  "</tbody></table></div>"
				: '<p class="text-muted">' +
				  escapeHtml(
						__(
							"This certificate uses the manual verified summary; the schedule is not applied."
						)
				  ) +
				  "</p>") +
			(neg && neg.route && neg.route !== "None"
				? '<p class="text-warning">' +
				  escapeHtml(
						__(
							"Negative supply base route: {0}; applied carry {1}; pending carry {2}",
							[neg.route, neg.applied_amount, neg.pending_amount]
						)
				  ) +
				  "</p>"
				: "") +
			(h.can_edit_deductions
				? '<button type="button" class="btn btn-default btn-sm" data-action="edit-deductions">' +
				  escapeHtml(__("Edit Deduction Inputs / Overrides")) +
				  "</button>"
				: "") +
			"</section>"
		);
	}

	function openDeductionModal(frm, doctype, data, onSaved) {
		const rules = Array.isArray(data && data.deduction_rules) ? data.deduction_rules : [];
		const lines = {};
		(data && data.deduction_lines ? data.deduction_lines : []).forEach(function (l) {
			lines[l.rule_code] = l;
		});
		const cur = (data && data.kpis && data.kpis.currency) || "EGP";
		const prec = Number((data && data.kpis && data.kpis.rounding_precision) || 2);
		const rows = rules
			.map(function (rule) {
				const line = lines[rule.rule_code] || {};
				const isManual = rule.formula_mode === "Manual Verified";
				const manualValue = isManual
					? line.period_approved_amount &&
					  rule.calculation_method !== "Cumulative-to-Date Delta"
						? line.period_approved_amount
						: line.approved_cum_amount || ""
					: "";
				const hasVariance =
					Number(line.variance_amount || 0) !== 0 ||
					(line.owner_cum_amount &&
						line.system_cum_amount &&
						line.owner_cum_amount !== line.system_cum_amount);
				return (
					'<fieldset class="ct-ipc-deduction-rule" data-rule-code="' +
					escapeHtml(rule.rule_code) +
					'">' +
					"<legend>" +
					escapeHtml(rule.rule_code + " · " + rule.summary_bucket) +
					"</legend>" +
					'<p class="text-muted">' +
					escapeHtml(
						[
							rule.calculation_method,
							rule.formula_mode,
							rule.override_policy,
							__("System: {0}", [
								formatAmount(line.system_cum_amount || "0", cur, prec),
							]),
						].join(" · ")
					) +
					"</p>" +
					(isManual
						? '<div class="form-group"><label>' +
						  escapeHtml(
								rule.calculation_method === "Cumulative-to-Date Delta"
									? __("Manual cumulative amount")
									: __("Manual period amount")
						  ) +
						  '</label><input type="number" step="any" class="form-control" data-field="manual_amount" value="' +
						  escapeHtml(manualValue) +
						  '"></div>'
						: "") +
					'<div class="form-group"><label>' +
					escapeHtml(__("Owner cumulative override")) +
					'</label><input type="number" step="any" class="form-control" data-field="owner_cum_amount" value="' +
					escapeHtml(hasVariance ? line.owner_cum_amount || "" : "") +
					'"></div>' +
					'<div class="form-group"><label>' +
					escapeHtml(__("Approved cumulative override")) +
					'</label><input type="number" step="any" class="form-control" data-field="approved_cum_amount" value="' +
					escapeHtml(hasVariance ? line.approved_cum_amount || "" : "") +
					'"></div>' +
					'<div class="form-group"><label>' +
					escapeHtml(__("Variance reason code")) +
					'</label><input type="text" class="form-control" data-field="variance_reason_code" value="' +
					escapeHtml(line.variance_reason_code || "") +
					'"></div>' +
					'<div class="form-group"><label>' +
					escapeHtml(__("Variance reason")) +
					'</label><input type="text" class="form-control" data-field="variance_reason" value="' +
					escapeHtml(line.variance_reason || "") +
					'"></div>' +
					'<div class="form-group"><label>' +
					escapeHtml(__("Supporting evidence reference")) +
					'</label><input type="text" class="form-control" data-field="supporting_evidence" value="' +
					escapeHtml(line.supporting_evidence || "") +
					'"></div>' +
					"</fieldset>"
				);
			})
			.join("");
		const bodyHtml =
			'<form class="ct-ipc-deduction-form">' +
			'<p class="text-muted">' +
			escapeHtml(
				__(
					"Rule-level changes record the system, Owner and approved amounts separately. Every change requires a reason code, reason and supporting evidence."
				)
			) +
			"</p>" +
			rows +
			'<button type="submit" class="btn btn-primary btn-sm">' +
			escapeHtml(__("Recompute & Save Deductions")) +
			"</button></form>";
		openNativeDialog({
			id: "ct-ipc-deduction-dialog",
			title: __("Edit Deduction Inputs / Overrides"),
			bodyHtml,
			allowBackdropClose: false,
			onBuildDom: function (bodyEl, dialogEl) {
				const form = bodyEl.querySelector(".ct-ipc-deduction-form");
				if (!form) return;
				form.addEventListener("submit", function (e) {
					e.preventDefault();
					const inputs = {};
					const overrides = {};
					form.querySelectorAll(".ct-ipc-deduction-rule").forEach(function (fs) {
						const code = fs.getAttribute("data-rule-code");
						const val = function (name) {
							const el = fs.querySelector('[data-field="' + name + '"]');
							return el ? String(el.value || "").trim() : "";
						};
						const manual = val("manual_amount");
						if (manual !== "") {
							const rule = rules.find(function (r) {
								return r.rule_code === code;
							});
							inputs[code] =
								rule && rule.calculation_method === "Cumulative-to-Date Delta"
									? { cum_amount: manual }
									: { period_amount: manual };
						}
						const override = {
							owner_cum_amount: val("owner_cum_amount"),
							approved_cum_amount: val("approved_cum_amount"),
							variance_reason_code: val("variance_reason_code"),
							variance_reason: val("variance_reason"),
							supporting_evidence: val("supporting_evidence"),
						};
						if (
							override.owner_cum_amount ||
							override.approved_cum_amount ||
							override.variance_reason_code ||
							override.supporting_evidence
						) {
							overrides[code] = override;
						}
					});
					frappe.call({
						method: "construction.api.ipc_api.save_ipc_workbench_overrides",
						args: {
							doctype,
							docname: frm.doc.name,
							deduction_inputs: JSON.stringify(inputs),
							deduction_overrides: JSON.stringify(overrides),
						},
						callback: function (r) {
							if (typeof dialogEl.close === "function") dialogEl.close("saved");
							if (r && r.message && typeof onSaved === "function") {
								onSaved(r.message);
							}
							if (typeof frm.reload_doc === "function") {
								frm.reload_doc();
							}
						},
					});
				});
			},
		});
	}

	function renderWorkbenchShellHtml(data, activeFilters, docContext) {
		const counts = computeWorkbenchBadgeSummary(data);
		const filtered = filterWorkbenchItems(data.items, activeFilters);
		const f = activeFilters || {};
		const h = (data && data.header) || {};
		const cur = (data && data.kpis && data.kpis.currency) || h.currency || "EGP";
		const prec = Number((data && data.kpis && data.kpis.rounding_precision) || 2);

		const filterBtn = function (key, label, count) {
			const pressed = f[key] ? "true" : "false";
			return (
				'<button type="button" class="ct-ipc-filter-btn" data-filter-key="' +
				key +
				'" aria-pressed="' +
				pressed +
				'">' +
				escapeHtml(label) +
				" (" +
				count +
				")</button>"
			);
		};

		return (
			'<div class="ct-ipc-wb-header">' +
			'<h2 class="ct-ipc-wb-title">' +
			escapeHtml(__("Commercial Reconciliation Workbench")) +
			" — " +
			escapeHtml(h.certificate_number || h.name || "") +
			"</h2>" +
			'<span class="text-muted">' +
			escapeHtml(__("Showing {0} of {1} items", [filtered.length, counts.total])) +
			"</span>" +
			"</div>" +
			renderKpiRibbonHtml(data) +
			renderOpeningExternalReconciliationHtml(docContext, cur, prec, h.doctype) +
			'<div class="ct-ipc-wb-toolbar" role="toolbar" aria-label="' +
			escapeHtml(__("Workbench Item Filters")) +
			'">' +
			filterBtn("varianceOnly", __("Show Only Items With Variance"), counts.variance) +
			filterBtn("wipOnly", __("Show Only Uncertified WIP > 0"), counts.wip) +
			filterBtn(
				"voAttentionOnly",
				__("Show Only VO Attention Required"),
				counts.voAttention
			) +
			filterBtn("negativeOnly", __("Show Only Negative / D12 Lines"), counts.negative) +
			'<label class="sr-only" for="ct-ipc-wb-search">' +
			escapeHtml(__("Search BOQ items")) +
			"</label>" +
			'<input id="ct-ipc-wb-search" class="ct-ipc-search-input" type="search" value="' +
			escapeHtml(f.searchText || "") +
			'" placeholder="' +
			escapeHtml(__("Filter by item or structure...")) +
			'">' +
			"</div>" +
			renderItemsTableHtml(filtered, {
				currency: cur,
				precision: prec,
				canEditOverrides: h.can_edit_overrides,
			}) +
			'<div class="ct-ipc-panels-grid">' +
			renderFinancialSummaryHtml(data.financial_summary, cur, prec, {
				canEdit: canEditFinancialSummary(data),
			}) +
			renderD12StatusPanelHtml(data) +
			"</div>" +
			renderDeductionScheduleHtml(data)
		);
	}

	function getWorkbenchMountNode(frm) {
		if (!frm || !frm.fields_dict || typeof document === "undefined") return null;
		const anchor =
			(frm.layout && frm.layout.wrapper && frm.layout.wrapper[0]) ||
			(frm.$wrapper && frm.$wrapper[0]);
		if (!anchor) return null;
		let host = anchor.querySelector(".ct-ipc-workbench");
		if (!host) {
			host = document.createElement("div");
			host.className = "ct-ipc-workbench";
			const formMain = anchor.querySelector(".form-page") || anchor;
			formMain.prepend(host);
		}
		return host;
	}

	function openSummaryOverrideModal(frm, doctype, data, onSaved) {
		if (!canEditFinancialSummary(data)) {
			return;
		}
		const rows = Array.isArray(data && data.financial_summary) ? data.financial_summary : [];
		const editableRows = rows
			.filter(function (row) {
				return row && isEditableSummaryComponent(row.component_type);
			})
			.slice()
			.sort(function (a, b) {
				if (a.component_type === "Commercial Adjustment") return -1;
				if (b.component_type === "Commercial Adjustment") return 1;
				return 0;
			});
		if (!editableRows.length) {
			return;
		}
		const cur =
			(data && data.kpis && data.kpis.currency) ||
			(data && data.header && data.header.currency) ||
			"EGP";
		const initialAmounts = {};
		const rowsHtml = editableRows
			.map(function (row, idx) {
				initialAmounts[row.component_type] =
					row.approved_amount === null || row.approved_amount === undefined
						? ""
						: String(row.approved_amount);
				const isCommercial = row.component_type === "Commercial Adjustment";
				const inputId = "ct-sum-amount-" + idx;
				return (
					'<fieldset class="ct-ipc-summary-row" data-component-type="' +
					escapeHtml(row.component_type) +
					'">' +
					"<legend>" +
					escapeHtml(row.component_type) +
					"</legend>" +
					(isCommercial
						? '<p class="text-muted">' +
						  escapeHtml(
								__(
									"Positive values enter the taxable invoice base; negative values are applied as settlement deductions. Enter 0 to reset."
								)
						  ) +
						  "</p>"
						: "") +
					'<div class="form-group"><label for="' +
					inputId +
					'">' +
					escapeHtml(__("Approved Override Amount")) +
					" (" +
					escapeHtml(cur) +
					")</label>" +
					'<input id="' +
					inputId +
					'" data-field="amount" type="number" step="any" class="form-control" value="' +
					escapeHtml(
						row.approved_amount === null || row.approved_amount === undefined
							? ""
							: row.approved_amount
					) +
					'"></div></fieldset>'
				);
			})
			.join("");
		const prefillSource =
			editableRows.find(function (row) {
				return row.component_type === "Commercial Adjustment";
			}) ||
			editableRows[0] ||
			{};
		const bodyHtml =
			'<form class="ct-ipc-summary-override-form">' +
			'<p class="text-muted">' +
			escapeHtml(
				__(
					"Financial Summary overrides set both Owner and Approved amounts. System-computed rows and Approved Net Payable are derived automatically."
				)
			) +
			"</p>" +
			rowsHtml +
			'<div class="form-group"><label for="ct-sum-reason-code">' +
			escapeHtml(__("Override Reason Code")) +
			'</label><input id="ct-sum-reason-code" data-field="reason_code" type="text" class="form-control" value="' +
			escapeHtml(prefillSource.variance_reason_code || "") +
			'"></div>' +
			'<div class="form-group"><label for="ct-sum-reason">' +
			escapeHtml(__("Override Reason")) +
			'</label><textarea id="ct-sum-reason" data-field="reason" rows="2" class="form-control">' +
			escapeHtml(prefillSource.variance_reason || "") +
			"</textarea></div>" +
			'<div class="form-group"><label for="ct-sum-evidence">' +
			escapeHtml(__("Supporting Evidence")) +
			'</label><input id="ct-sum-evidence" data-field="supporting_evidence" type="text" class="form-control" value=""></div>' +
			'<button type="submit" class="btn btn-primary btn-sm">' +
			escapeHtml(__("Save Override")) +
			"</button></form>";
		openNativeDialog({
			id: "ct-ipc-summary-override-dialog",
			title: __("Edit Financial Summary Overrides"),
			bodyHtml,
			allowBackdropClose: false,
			onBuildDom: function (bodyEl, dialogEl) {
				const form = bodyEl.querySelector(".ct-ipc-summary-override-form");
				if (!form) return;
				form.addEventListener("submit", function (e) {
					e.preventDefault();
					if (!canEditFinancialSummary(data)) return;
					const amounts = {};
					let invalidComp = "";
					form.querySelectorAll(".ct-ipc-summary-row").forEach(function (fs) {
						const comp = fs.getAttribute("data-component-type");
						const el = fs.querySelector('[data-field="amount"]');
						const raw = el ? String(el.value || "").trim() : "";
						if (raw !== "" && !Number.isFinite(Number(raw)) && !invalidComp) {
							invalidComp = comp || "";
						}
						amounts[comp] = raw;
					});
					if (invalidComp) {
						frappe.msgprint(__("{0} must be a valid number.", [invalidComp]));
						return;
					}
					const reasonCodeEl = form.querySelector("#ct-sum-reason-code");
					const reasonEl = form.querySelector("#ct-sum-reason");
					const evidenceEl = form.querySelector("#ct-sum-evidence");
					const payload = buildSummaryOverridesPayload(rows, {
						amounts,
						initialAmounts,
						reasonCode: reasonCodeEl ? reasonCodeEl.value : "",
						reason: reasonEl ? reasonEl.value : "",
						supportingEvidence: evidenceEl ? evidenceEl.value : "",
					});
					if (!payload.summary_overrides.length) {
						frappe.msgprint(
							__("Enter at least one changed Financial Summary amount.")
						);
						return;
					}
					const hasNonZero = payload.summary_overrides.some(function (row) {
						return Number(row.approved_amount) !== 0;
					});
					if (
						hasNonZero &&
						(!payload.net_override_reason_code || !payload.net_override_reason)
					) {
						frappe.msgprint(
							__(
								"Override reason code and override reason are required for Financial Summary overrides."
							)
						);
						return;
					}
					const args = {
						doctype,
						docname: frm.doc.name,
						summary_overrides: JSON.stringify(payload.summary_overrides),
					};
					if (payload.net_override_reason_code || payload.net_override_reason) {
						args.net_override_reason_code = payload.net_override_reason_code;
						args.net_override_reason = payload.net_override_reason;
					}
					frappe.call({
						method: "construction.api.ipc_api.save_ipc_workbench_overrides",
						args,
						callback: function (r) {
							if (typeof dialogEl.close === "function") dialogEl.close("saved");
							if (r && r.message && typeof onSaved === "function") {
								onSaved(r.message);
							}
							if (typeof frm.reload_doc === "function") {
								frm.reload_doc();
							}
						},
					});
				});
			},
		});
	}

	function openInlineOverrideModal(frm, doctype, row, onSaved) {
		const isCert = doctype === "IPC Contract Certificate";
		const bodyHtml =
			'<form class="ct-ipc-override-form">' +
			"<p><strong>" +
			escapeHtml(row.boq_item) +
			"</strong> (" +
			escapeHtml(row.boq_header) +
			")</p>" +
			'<div class="form-group">' +
			'<label for="ct-ov-qty">' +
			escapeHtml(__("Certified Cum Qty")) +
			"</label>" +
			'<input id="ct-ov-qty" name="current_certified_cum_qty" type="number" step="any" class="form-control" value="' +
			escapeHtml(row.current_certified_cum_qty) +
			'"></div>' +
			'<div class="form-group">' +
			'<label for="ct-ov-cap">' +
			escapeHtml(__("Committee Cap Qty (leave blank to clear)")) +
			"</label>" +
			'<input id="ct-ov-cap" name="committee_cap_qty" type="number" step="any" class="form-control" value="' +
			escapeHtml(row.committee_cap_qty === null ? "" : row.committee_cap_qty) +
			'"></div>' +
			'<div class="form-group">' +
			'<label for="ct-ov-val">' +
			escapeHtml(__("Owner Certified Value")) +
			"</label>" +
			'<input id="ct-ov-val" name="owner_certified_value" type="number" step="any" class="form-control" value="' +
			escapeHtml(row.owner_certified_value) +
			'"></div>' +
			'<div class="form-group">' +
			'<label for="ct-ov-code">' +
			escapeHtml(__("Override Reason Code")) +
			"</label>" +
			'<select id="ct-ov-code" name="override_reason_code" class="form-control">' +
			[
				"",
				"Consultant Disputed Qty",
				"Rate Pending",
				"Owner Deduction Format",
				"Retention Adjustment",
				"Rounding",
				"Committee Cap",
				"Advance Adjustment",
				"Other",
			]
				.map(function (c) {
					const sel = c === (row.override_reason_code || "") ? " selected" : "";
					return (
						'<option value="' +
						escapeHtml(c) +
						'"' +
						sel +
						">" +
						escapeHtml(c || "—") +
						"</option>"
					);
				})
				.join("") +
			"</select></div>" +
			'<div class="form-group">' +
			'<label for="ct-ov-reason">' +
			escapeHtml(__("Override Reason")) +
			"</label>" +
			'<textarea id="ct-ov-reason" name="override_reason" rows="2" class="form-control">' +
			escapeHtml(row.override_reason || "") +
			"</textarea></div>" +
			'<div class="form-group">' +
			'<label for="ct-ov-evidence">' +
			escapeHtml(__("Supporting Evidence")) +
			"</label>" +
			'<input id="ct-ov-evidence" name="supporting_evidence" type="text" class="form-control" data-field="supporting_evidence" aria-describedby="ct-ov-evidence-help" value="' +
			escapeHtml(row.supporting_evidence || "") +
			'">' +
			'<p id="ct-ov-evidence-help" class="text-muted">' +
			escapeHtml(
				__(
					"Required when increasing above accepted measured quantity or tolerance ceiling."
				)
			) +
			"</p></div>" +
			'<div class="form-group">' +
			'<label for="ct-ov-neg">' +
			escapeHtml(__("D12 Negative Classification")) +
			"</label>" +
			'<select id="ct-ov-neg" name="negative_classification" class="form-control">' +
			["None", "Quantity Movement", "Value Movement", "Commercial Adjustment"]
				.map(function (c) {
					const sel = c === (row.negative_classification || "None") ? " selected" : "";
					return (
						'<option value="' +
						escapeHtml(c) +
						'"' +
						sel +
						">" +
						escapeHtml(c) +
						"</option>"
					);
				})
				.join("") +
			"</select></div>" +
			'<button type="submit" class="btn btn-primary btn-sm">' +
			escapeHtml(__("Save Override")) +
			"</button>" +
			"</form>";

		openNativeDialog({
			id: "ct-ipc-override-dialog",
			title: __("Edit Item Override"),
			bodyHtml,
			allowBackdropClose: false,
			onBuildDom: function (bodyEl, dialogEl) {
				const form = bodyEl.querySelector(".ct-ipc-override-form");
				if (!form) return;
				form.addEventListener("submit", function (e) {
					e.preventDefault();
					const qtyVal = form.querySelector("#ct-ov-qty").value;
					const capVal = form.querySelector("#ct-ov-cap").value;
					const valVal = form.querySelector("#ct-ov-val").value;
					const evidenceVal = form.querySelector("#ct-ov-evidence").value;
					const reasonCodeVal = form.querySelector("#ct-ov-code").value;
					const reasonVal = form.querySelector("#ct-ov-reason").value;
					const negativeVal = form.querySelector("#ct-ov-neg").value;
					const targetQty = String(qtyVal).trim() === "" ? null : Number(qtyVal);
					const acceptedQty =
						row.accepted_measured_cum_qty === null ||
						row.accepted_measured_cum_qty === undefined ||
						row.accepted_measured_cum_qty === ""
							? null
							: Number(row.accepted_measured_cum_qty);
					const ceilingQty =
						row.tolerance_ceiling_qty === null ||
						row.tolerance_ceiling_qty === undefined ||
						row.tolerance_ceiling_qty === ""
							? null
							: Number(row.tolerance_ceiling_qty);
					const exceedsAccepted =
						targetQty !== null &&
						Number.isFinite(targetQty) &&
						acceptedQty !== null &&
						Number.isFinite(acceptedQty) &&
						targetQty > acceptedQty;
					const exceedsCeiling =
						targetQty !== null &&
						Number.isFinite(targetQty) &&
						ceilingQty !== null &&
						Number.isFinite(ceilingQty) &&
						targetQty > ceilingQty;
					if ((exceedsAccepted || exceedsCeiling) && !String(evidenceVal || "").trim()) {
						frappe.msgprint(
							__(
								"Supporting evidence is required when certifying above accepted measured quantity or tolerance ceiling."
							)
						);
						return;
					}
					const payload = buildItemOverridePayload(isCert, row, {
						current_certified_cum_qty: qtyVal,
						committee_cap_qty: capVal,
						owner_certified_value: valVal,
						override_reason_code: reasonCodeVal,
						override_reason: reasonVal,
						supporting_evidence: evidenceVal,
						negative_classification: negativeVal,
					});
					frappe.call({
						method: "construction.api.ipc_api.save_ipc_workbench_overrides",
						args: {
							doctype,
							docname: frm.doc.name,
							item_overrides: JSON.stringify(payload),
						},
						callback: function (r) {
							if (typeof dialogEl.close === "function") dialogEl.close("saved");
							if (r && r.message && typeof onSaved === "function") {
								onSaved(r.message);
							}
							if (typeof frm.reload_doc === "function") {
								frm.reload_doc();
							}
						},
					});
				});
			},
		});
	}

	function mountWorkbench(frm, doctype) {
		if (!frm || !frm.doc || (typeof frm.is_new === "function" && frm.is_new())) {
			return;
		}
		const host = getWorkbenchMountNode(frm);
		if (!host || typeof frappe === "undefined" || typeof frappe.call !== "function") {
			return;
		}
		const state = (frm.__ct_workbench_state = frm.__ct_workbench_state || {
			filters: {
				varianceOnly: false,
				wipOnly: false,
				voAttentionOnly: false,
				negativeOnly: false,
				searchText: "",
			},
			data: null,
		});

		function redraw() {
			if (!state.data) return;
			safeSetHtml(host, renderWorkbenchShellHtml(state.data, state.filters, frm.doc));
		}

		if (!host.dataset.ctBound) {
			host.dataset.ctBound = "1";
			host.addEventListener("click", function (e) {
				const btn = e.target && e.target.closest ? e.target.closest("button") : null;
				if (!btn || !state.data) return;
				const filterKey = btn.getAttribute("data-filter-key");
				if (filterKey && filterKey in state.filters) {
					state.filters[filterKey] = !state.filters[filterKey];
					redraw();
					return;
				}
				const action = btn.getAttribute("data-action");
				const boqItem = btn.getAttribute("data-boq-item");
				if (action === "inspect-evidence" && boqItem) {
					const row = (state.data.items || []).find((x) => x.boq_item === boqItem);
					const snaps = (state.data.snapshots_by_item || {})[boqItem] || [];
					openNativeDialog({
						id: "ct-ipc-evidence-dialog",
						title: __("Measurement & PDF Evidence Drill-Down"),
						bodyHtml: renderEvidenceDrawerContent(row, snaps, state.data.header),
						allowBackdropClose: true,
						onBuildDom: function (bodyEl) {
							if (state.data.header && state.data.header.owner_ipc_document) {
								attachPdfIframeSafe(
									bodyEl,
									state.data.header.owner_ipc_document,
									__("Owner Signed IPC Document Preview")
								);
							}
						},
					});
				} else if (action === "inspect-bands" && boqItem) {
					const row = (state.data.items || []).find((x) => x.boq_item === boqItem);
					openNativeDialog({
						id: "ct-ipc-bands-dialog",
						title: __("Rate Bands Valuation Breakdown"),
						bodyHtml: renderRateBandsContent(row),
						allowBackdropClose: true,
					});
				} else if (action === "edit-override" && boqItem) {
					const row = (state.data.items || []).find((x) => x.boq_item === boqItem);
					if (row) {
						openInlineOverrideModal(frm, doctype, row, function (freshData) {
							state.data = freshData;
							redraw();
						});
					}
				} else if (action === "edit-summary-overrides") {
					openSummaryOverrideModal(frm, doctype, state.data, function (freshData) {
						state.data = freshData;
						redraw();
					});
				} else if (action === "edit-deductions") {
					openDeductionModal(frm, doctype, state.data, function (freshData) {
						state.data = freshData;
						redraw();
					});
				} else if (action === "d12-stamp") {
					const roleType = btn.getAttribute("data-role-type");
					const method =
						doctype === "IPC Contract Certificate"
							? "construction.api.ipc_api.record_contract_negative_reconciliation_stamp"
							: "construction.api.ipc_api.record_negative_reconciliation_stamp";
					const args =
						doctype === "IPC Contract Certificate"
							? { cert_name: frm.doc.name, role_type: roleType }
							: { ipc_name: frm.doc.name, role_type: roleType };
					frappe.call({
						method,
						args,
						callback: function () {
							if (typeof frm.reload_doc === "function") frm.reload_doc();
						},
					});
				}
			});
			host.addEventListener("input", function (e) {
				if (e.target && e.target.id === "ct-ipc-wb-search") {
					state.filters.searchText = e.target.value || "";
					redraw();
					const inputEl = host.querySelector("#ct-ipc-wb-search");
					if (inputEl && typeof inputEl.focus === "function") {
						inputEl.focus();
					}
				}
			});
		}

		frappe.call({
			type: "GET",
			method: "construction.api.ipc_api.get_ipc_workbench_data",
			args: { doctype, docname: frm.doc.name },
			callback: function (r) {
				if (r && r.message) {
					state.data = r.message;
					redraw();
				}
			},
		});
	}

	function callLifecycleAction(frm, method, extraArgs) {
		if (typeof frappe === "undefined" || typeof frappe.call !== "function") {
			return;
		}
		const baseArg =
			frm.doctype === "IPC Contract Certificate"
				? { cert_name: frm.doc.name }
				: { ipc_name: frm.doc.name };
		const args = Object.assign(baseArg, extraArgs || {});
		frappe.call({
			method,
			args,
			callback: function () {
				if (typeof frm.reload_doc === "function") {
					frm.reload_doc();
				}
			},
		});
	}

	function openReasonPrompt(frm, titleText, fieldLabel, submitLabel, method) {
		if (typeof frappe === "undefined" || typeof frappe.prompt !== "function") {
			return;
		}
		frappe.prompt(
			[
				{
					fieldname: "reason",
					fieldtype: "Small Text",
					label: fieldLabel,
					reqd: 1,
				},
			],
			function (values) {
				callLifecycleAction(frm, method, { reason: values.reason });
			},
			titleText,
			submitLabel
		);
	}

	function openConsultantCertPrompt(frm, method) {
		if (typeof frappe === "undefined" || typeof frappe.prompt !== "function") {
			return;
		}
		frappe.prompt(
			[
				{
					fieldname: "owner_ipc_reference",
					fieldtype: "Data",
					label: __("Reference"),
					default: frm.doc.owner_ipc_reference || "",
				},
				{
					fieldname: "consultant_certified_date",
					fieldtype: "Date",
					label: __("Date"),
					default: frm.doc.consultant_certified_date || "",
				},
				{
					fieldname: "owner_ipc_document",
					fieldtype: "Attach",
					label: __("Owner Signed IPC Document"),
					default: frm.doc.owner_ipc_document || "",
				},
			],
			function (values) {
				callLifecycleAction(frm, method, {
					certification_basis: frm.doc.certification_basis || "",
					owner_ipc_reference: values.owner_ipc_reference,
					consultant_certified_date: values.consultant_certified_date,
					owner_ipc_document: values.owner_ipc_document,
					external_certifier_name: frm.doc.external_certifier_name || "",
					external_certifier_role: frm.doc.external_certifier_role || "",
					external_certification_channel: frm.doc.external_certification_channel || "",
				});
			},
			__("Owner Signed IPC Document"),
			__("Save")
		);
	}

	function addVerifyFinanceButton(frm, groupLabel) {
		frm.add_custom_button(
			__("Verify Finance"),
			function () {
				callLifecycleAction(frm, "construction.api.ipc_api.verify_ipc_finance", {
					doctype: frm.doctype,
					docname: frm.doc.name,
				});
			},
			groupLabel
		);
	}

	function addLifecycleWorkflowButtons(frm) {
		if (!frm || !frm.doc || typeof frm.add_custom_button !== "function") {
			return;
		}
		const terminalStates = new Set([
			"Commercial Approved",
			"Opening Locked",
			"Rejected",
			"Superseded",
		]);
		const status = frm.doc.status || "";
		const isMemberCalc =
			frm.doctype === "IPC Calculation" && Boolean(frm.doc.contract_certificate);
		if (terminalStates.has(status) || isMemberCalc) {
			return;
		}

		const isCert = frm.doctype === "IPC Contract Certificate";
		const isOpening = Number(frm.doc.is_opening_baseline || 0) === 1;
		const groupLabel = __("Workflow");

		if (isOpening && status === "Draft") {
			const guardDirtyOpeningBaseline = function () {
				if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
					if (typeof frappe !== "undefined" && typeof frappe.msgprint === "function") {
						frappe.msgprint({
							title: __("Unsaved Changes"),
							message: __(
								"Please save and reload IPC-000 before Finance verification or locking so server-derived opening balances are up to date."
							),
							indicator: "orange",
						});
					}
					return true;
				}
				return false;
			};
			if (!frm.doc.finance_verified_by) {
				const verifyMethod = isCert
					? "construction.api.ipc_api.verify_contract_certificate_finance"
					: "construction.api.ipc_api.verify_opening_baseline_finance";
				frm.add_custom_button(
					__("Verify Finance"),
					function () {
						if (guardDirtyOpeningBaseline()) {
							return;
						}
						callLifecycleAction(frm, verifyMethod);
					},
					groupLabel
				);
			} else {
				const lockMethod = isCert
					? "construction.api.ipc_api.lock_contract_opening_certificate"
					: "construction.api.ipc_api.lock_opening_baseline_ipc";
				frm.add_custom_button(
					__("Opening Locked"),
					function () {
						if (guardDirtyOpeningBaseline()) {
							return;
						}
						callLifecycleAction(frm, lockMethod);
					},
					groupLabel
				);
			}
			return;
		}
		if (isOpening) {
			return;
		}

		const submitMethod = isCert
			? "construction.api.ipc_api.submit_contract_certificate"
			: "construction.api.ipc_api.submit_ipc_for_certification";
		const consultantMethod = isCert
			? "construction.api.ipc_api.record_contract_consultant_certification"
			: "construction.api.ipc_api.record_consultant_certification";
		const returnMethod = isCert
			? "construction.api.ipc_api.return_contract_certificate_to_draft"
			: "construction.api.ipc_api.return_ipc_to_draft";
		const approveMethod = isCert
			? "construction.api.ipc_api.approve_contract_certificate_commercial"
			: "construction.api.ipc_api.approve_ipc_commercial";
		const rejectMethod = isCert
			? "construction.api.ipc_api.reject_contract_certificate"
			: "construction.api.ipc_api.reject_ipc_calculation";

		if (status === "Draft" || status === "Returned") {
			frm.add_custom_button(
				__("Submitted for Certification"),
				function () {
					callLifecycleAction(frm, submitMethod);
				},
				groupLabel
			);
		} else if (status === "Submitted for Certification") {
			if (!frm.doc.finance_verification_hash) {
				addVerifyFinanceButton(frm, groupLabel);
			}
			frm.add_custom_button(
				__("Owner Signed IPC Document"),
				function () {
					openConsultantCertPrompt(frm, consultantMethod);
				},
				groupLabel
			);
			frm.add_custom_button(
				__("Returned"),
				function () {
					openReasonPrompt(frm, __("Returned"), __("Reason"), __("Save"), returnMethod);
				},
				groupLabel
			);
		} else if (status === "Consultant Signed — Pending Commercial Approval") {
			if (!frm.doc.finance_verification_hash) {
				addVerifyFinanceButton(frm, groupLabel);
			}
			frm.add_custom_button(
				__("Owner Signed IPC Document"),
				function () {
					openConsultantCertPrompt(frm, consultantMethod);
				},
				groupLabel
			);
			frm.add_custom_button(
				__("Commercial Approved"),
				function () {
					callLifecycleAction(frm, approveMethod);
				},
				groupLabel
			);
			frm.add_custom_button(
				__("Reject"),
				function () {
					openReasonPrompt(
						frm,
						__("Reject"),
						__("Rejection Reason"),
						__("Reject"),
						rejectMethod
					);
				},
				groupLabel
			);
		} else if (status === "Pending Reconciliation") {
			if (!frm.doc.finance_verification_hash) {
				addVerifyFinanceButton(frm, groupLabel);
			}
			frm.add_custom_button(
				__("Commercial Approved"),
				function () {
					callLifecycleAction(frm, approveMethod);
				},
				groupLabel
			);
			frm.add_custom_button(
				__("Reject"),
				function () {
					openReasonPrompt(
						frm,
						__("Reject"),
						__("Rejection Reason"),
						__("Reject"),
						rejectMethod
					);
				},
				groupLabel
			);
		}
	}

	function configureCertificateForm(frm) {
		if (!frm || !frm.doc) return;
		const terminalStates = new Set([
			"Commercial Approved",
			"Opening Locked",
			"Rejected",
			"Superseded",
		]);
		if (terminalStates.has(frm.doc.status) && typeof frm.set_read_only === "function") {
			frm.set_read_only();
		}
		if (typeof frm.is_new === "function" && frm.is_new()) {
			return;
		}
		mountWorkbench(frm, frm.doctype);

		if (typeof frm.add_custom_button === "function") {
			frm.add_custom_button(__("Refresh Workbench"), function () {
				mountWorkbench(frm, frm.doctype);
			});

			const printFormat =
				frm.doctype === "IPC Contract Certificate"
					? "Construction Bilingual IPC Contract Certificate"
					: "Construction Bilingual IPC Calculation";
			frm.add_custom_button(__("Print Bilingual Certificate"), function () {
				if (
					typeof frappe !== "undefined" &&
					frappe.utils &&
					typeof frappe.utils.print === "function"
				) {
					frappe.utils.print(frm.doctype, frm.doc.name, printFormat);
				} else if (typeof window !== "undefined" && window.open) {
					const url =
						"/printview?doctype=" +
						encodeURIComponent(frm.doctype) +
						"&name=" +
						encodeURIComponent(frm.doc.name) +
						"&format=" +
						encodeURIComponent(printFormat);
					window.open(url, "_blank", "noopener");
				}
			});

			if (frm.doc.owner_ipc_document) {
				frm.add_custom_button(__("Preview Owner Signed PDF"), function () {
					openNativeDialog({
						id: "ct-ipc-owner-pdf-dialog",
						title: __("Owner Signed IPC Document"),
						bodyHtml:
							"<p><strong>" +
							escapeHtml(__("Reference")) +
							":</strong> " +
							escapeHtml(frm.doc.owner_ipc_reference || "—") +
							"<br><strong>SHA-256:</strong> <code>" +
							escapeHtml(frm.doc.owner_ipc_document_hash || "—") +
							'</code></p><div class="ct-ipc-pdf-slot"></div>',
						allowBackdropClose: true,
						onBuildDom: function (bodyEl) {
							attachPdfIframeSafe(
								bodyEl,
								frm.doc.owner_ipc_document,
								__("Owner Signed IPC Document Preview")
							);
						},
					});
				});
			}

			if (
				frm.doc.status === "Commercial Approved" &&
				Number(frm.doc.is_opening_baseline || 0) === 0 &&
				(frm.doctype !== "IPC Calculation" || !frm.doc.contract_certificate) &&
				typeof frappe !== "undefined" &&
				typeof frappe.new_doc === "function"
			) {
				frm.add_custom_button(__("Create IPC Adjustment"), function () {
					const context = {
						project: frm.doc.project || "",
						company: frm.doc.company || "",
						customer: frm.doc.customer || "",
						currency: frm.doc.currency || "",
					};
					const defaults =
						frm.doctype === "IPC Contract Certificate"
							? {
									source_certificate_type: "IPC Contract Certificate",
									original_contract_certificate: frm.doc.name,
									boq_header: frm.doc.lead_boq_header || "",
									contract_reference: frm.doc.contract_reference || "",
									...context,
							  }
							: {
									source_certificate_type: "IPC Calculation",
									original_ipc_calculation: frm.doc.name,
									boq_header: frm.doc.boq_header || "",
									contract_reference: frm.doc.contract_reference || "",
									...context,
							  };
					frappe.new_doc("IPC Adjustment", defaults);
				});
			}

			addLifecycleWorkflowButtons(frm);
		}
	}

	const exported = {
		escapeHtml,
		sanitizeUntrustedHtml,
		safeSetHtml,
		isSafeSameOriginUrl,
		filterWorkbenchItems,
		computeWorkbenchBadgeSummary,
		renderKpiRibbonHtml,
		renderOpeningExternalReconciliationHtml,
		renderCommercialAdjustmentCalloutHtml,
		isEditableSummaryComponent,
		canEditFinancialSummary,
		buildItemOverridePayload,
		buildSummaryOverridesPayload,
		renderItemsTableHtml,
		renderFinancialSummaryHtml,
		renderD12StatusPanelHtml,
		renderDeductionScheduleHtml,
		openDeductionModal,
		openSummaryOverrideModal,
		openInlineOverrideModal,
		renderEvidenceDrawerContent,
		renderRateBandsContent,
		renderWorkbenchShellHtml,
		attachPdfIframeSafe,
		openNativeDialog,
		mountWorkbench,
		addLifecycleWorkflowButtons,
		configureCertificateForm,
	};

	if (typeof root !== "undefined") {
		root.ConstructionIPCWorkbench = exported;
	}
	if (typeof module !== "undefined" && module.exports) {
		module.exports = exported;
	}
})(typeof window !== "undefined" ? window : globalThis);
