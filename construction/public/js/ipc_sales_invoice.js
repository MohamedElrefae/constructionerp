/* Phase 2 Slice 2C Finance Link Approved IPC Picker & Live Variance Banner (Section 19 & DEC-04) */
// Defensive ASI guard: Frappe concatenates all apps' Sales Invoice doctype_js into one
// script, and a preceding vendor file may end without a semicolon. `void` starts a new
// statement safely (and is preserved by Prettier, unlike a leading `;`).
void (function (root) {
	"use strict";

	const SCALE_DECIMALS = 6;
	const SCALE_FACTOR = BigInt("1000000");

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
		if (val === null || val === undefined) return "";
		return String(val)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	function parseScaledDecimal(val) {
		if (val === null || val === undefined || val === "") {
			return BigInt(0);
		}
		const str = String(val).trim().replace(/,/g, "");
		const neg = str.startsWith("-");
		const clean = neg || str.startsWith("+") ? str.slice(1) : str;
		if (!/^\d+(?:\.\d+)?$/.test(clean)) {
			return BigInt(0);
		}
		const parts = clean.split(".");
		const whole = parts[0] || "0";
		const fracRaw = parts[1] || "";
		const fracPadded = (fracRaw + "000000").slice(0, SCALE_DECIMALS);
		const extra = fracRaw.slice(SCALE_DECIMALS);
		let scaled = BigInt(whole) * SCALE_FACTOR + BigInt(fracPadded);
		if (extra && Number(extra[0]) >= 5) {
			scaled += BigInt(1);
		}
		return neg ? -scaled : scaled;
	}

	function formatScaledDecimal(scaled, precision) {
		const prec = Number.isInteger(precision) ? precision : 2;
		const roundDiv = BigInt(10 ** (SCALE_DECIMALS - prec));
		const neg = scaled < BigInt(0);
		const absVal = neg ? -scaled : scaled;
		const rem = absVal % roundDiv;
		let roundedUnits = absVal / roundDiv;
		if (rem * BigInt(2) >= roundDiv) {
			roundedUnits += BigInt(1);
		}
		const divisor = BigInt(10 ** prec);
		const whole = roundedUnits / divisor;
		const frac = String(roundedUnits % divisor).padStart(prec, "0");
		const base = prec > 0 ? `${whole.toString()}.${frac}` : whole.toString();
		return neg && roundedUnits > BigInt(0) ? `-${base}` : base;
	}

	function absBigInt(v) {
		return v < BigInt(0) ? -v : v;
	}

	function computeLiveTieoutBannerState({ doc, tieoutTarget }) {
		const summaryRows = (doc && doc.ipc_summary) || [];
		if (!doc || Number(doc.is_ipc_invoice || 0) !== 1 || summaryRows.length === 0) {
			return { status: "unlinked", reasons: [] };
		}
		const srow = summaryRows[0];
		const target = tieoutTarget || {};
		const cur = target.currency || doc.currency || "EGP";
		const prec = Number(target.rounding_precision || 2);
		const tol = parseScaledDecimal(target.rounding_tolerance || "0");

		const expGrand = parseScaledDecimal(
			target.expected_grand_total !== undefined
				? target.expected_grand_total
				: srow.gross_due_incl_vat
		);
		const expNet = parseScaledDecimal(
			target.expected_net_total !== undefined
				? target.expected_net_total
				: srow.gross_certified_value
		);
		const expVat = parseScaledDecimal(
			target.expected_vat_added !== undefined
				? target.expected_vat_added
				: srow.vat_added_summary
		);
		const expCash = parseScaledDecimal(
			target.expected_approved_net_payable !== undefined
				? target.expected_approved_net_payable
				: srow.approved_net_payable
		);
		const totalDed =
			target.total_settlement_deductions !== undefined
				? parseScaledDecimal(target.total_settlement_deductions)
				: expGrand - expCash;

		const siGrand = parseScaledDecimal(doc.grand_total || 0);
		const siNet = parseScaledDecimal(doc.net_total || 0);
		const siVat = parseScaledDecimal(doc.total_taxes_and_charges || 0);
		const pricesInclVat = Number(target.prices_include_vat || 0) === 1;

		const grossVar = siGrand - expGrand;
		const netVar = siNet - expNet;
		const vatVar = siVat - expVat;
		const reconciledCashDue = siGrand - totalDed;
		const cashVar = reconciledCashDue - expCash;

		const reasons = [];
		if (Number(doc.disable_rounded_total || 0) !== 1) {
			reasons.push(
				__(
					"Disable Rounded Total must be checked on an IPC Sales Invoice (FD-07 / DEC-03)."
				)
			);
		}
		if (absBigInt(grossVar) > tol) {
			reasons.push(
				__("Grand Total ({0}) differs from Gross Due incl. VAT ({1}) by {2}.", [
					formatScaledDecimal(siGrand, prec),
					formatScaledDecimal(expGrand, prec),
					formatScaledDecimal(grossVar, prec),
				])
			);
		}
		if (!pricesInclVat && absBigInt(netVar) > tol) {
			reasons.push(
				__("Net Total ({0}) differs from Ex-VAT Certified Work ({1}) by {2}.", [
					formatScaledDecimal(siNet, prec),
					formatScaledDecimal(expNet, prec),
					formatScaledDecimal(netVar, prec),
				])
			);
		}
		if (!pricesInclVat && absBigInt(vatVar) > tol) {
			reasons.push(
				__("Taxes Total ({0}) differs from VAT Added ({1}) by {2}.", [
					formatScaledDecimal(siVat, prec),
					formatScaledDecimal(expVat, prec),
					formatScaledDecimal(vatVar, prec),
				])
			);
		}
		if (absBigInt(cashVar) > tol) {
			reasons.push(
				__("Reconciled Cash Due ({0}) differs from Approved Net Payable ({1}) by {2}.", [
					formatScaledDecimal(reconciledCashDue, prec),
					formatScaledDecimal(expCash, prec),
					formatScaledDecimal(cashVar, prec),
				])
			);
		}

		return {
			status: reasons.length === 0 ? "reconciled" : "variance",
			reasons,
			currency: cur,
			precision: prec,
			expectedGrandTotal: formatScaledDecimal(expGrand, prec),
			expectedNetTotal: formatScaledDecimal(expNet, prec),
			expectedVatAdded: formatScaledDecimal(expVat, prec),
			expectedApprovedNetPayable: formatScaledDecimal(expCash, prec),
			totalSettlementDeductions: formatScaledDecimal(totalDed, prec),
			reconciledCashDue: formatScaledDecimal(reconciledCashDue, prec),
			grossVariance: formatScaledDecimal(grossVar, prec),
			cashVariance: formatScaledDecimal(cashVar, prec),
			certificateRoute:
				target.certificate_route ||
				(srow.ipc_contract_certificate
					? "/app/ipc-contract-certificate/" +
					  encodeURIComponent(srow.ipc_contract_certificate)
					: "/app/ipc-calculation/" + encodeURIComponent(srow.ipc_calculation || "")),
			ownerPdfUrl: target.owner_ipc_document || "",
		};
	}

	function renderVarianceBannerHtml(bannerState, summaryRow) {
		if (!bannerState || bannerState.status === "unlinked") {
			return "";
		}
		const isOk = bannerState.status === "reconciled";
		const cls = isOk ? "ct-ipc-si-banner is-reconciled" : "ct-ipc-si-banner is-variance";
		const roleAttr = isOk ? 'role="status"' : 'role="alert"';
		const ipcLabel = (summaryRow && summaryRow.ipc_number) || "";
		const headText = isOk
			? __("Reconciled — IPC {0} ties to Sales Invoice", [ipcLabel])
			: __("Variance Detected — Server Submit Will Block Until Reconciled ({0})", [
					ipcLabel,
			  ]);

		const inspectLink =
			'<a class="ct-ipc-action-btn" href="' +
			escapeHtml(bannerState.certificateRoute || "#") +
			'" target="_blank" rel="noopener">' +
			escapeHtml(__("Inspect IPC Evidence & Signed PDF")) +
			"</a>";

		const summaryLine =
			"<div>" +
			escapeHtml(
				__(
					"Gross Due incl. VAT: {0} | Settlement Bridge Deductions: {1} | Approved Net Payable: {2} | Reconciled Cash Due: {3}",
					[
						bannerState.currency + " " + bannerState.expectedGrandTotal,
						bannerState.currency + " " + bannerState.totalSettlementDeductions,
						bannerState.currency + " " + bannerState.expectedApprovedNetPayable,
						bannerState.currency + " " + bannerState.reconciledCashDue,
					]
				)
			) +
			"</div>";

		const reasonsHtml =
			!isOk && bannerState.reasons.length
				? "<ul>" +
				  bannerState.reasons
						.map(function (msg) {
							return "<li>" + escapeHtml(msg) + "</li>";
						})
						.join("") +
				  "</ul>"
				: "";

		return (
			'<div class="' +
			cls +
			'" ' +
			roleAttr +
			">" +
			'<div class="ct-ipc-si-banner-head"><strong>' +
			escapeHtml(headText) +
			"</strong>" +
			inspectLink +
			"</div>" +
			summaryLine +
			reasonsHtml +
			"</div>"
		);
	}

	function findAndClearForbiddenBoqFields(frm) {
		if (!frm || !frm.doc || Number(frm.doc.is_ipc_invoice || 0) !== 1) {
			return 0;
		}
		const forbiddenTextFields = ["boq_header", "boq_structure", "boq_item", "boq_item_stage"];
		let clearedCount = 0;
		for (const row of frm.doc.items || []) {
			let dirty = false;
			if (Number(row.is_progress_billing || 0) === 1) {
				row.is_progress_billing = 0;
				dirty = true;
			}
			for (const field of forbiddenTextFields) {
				if (row[field]) {
					row[field] = "";
					dirty = true;
				}
			}
			if (dirty) clearedCount += 1;
		}
		if (clearedCount > 0 && typeof frm.refresh_field === "function") {
			frm.refresh_field("items");
		}
		return clearedCount;
	}

	function applyCertificatePayloadToInvoice(frm, payload) {
		if (!frm || !frm.doc || !payload || !payload.summary_row) return;
		const srow = payload.summary_row;
		frm.doc.is_ipc_invoice = 1;
		frm.doc.disable_rounded_total = 1;
		if (!frm.doc.project && srow.project) {
			frm.doc.project = srow.project;
		}
		if (typeof frm.clear_table === "function") {
			frm.clear_table("ipc_summary");
		} else {
			frm.doc.ipc_summary = [];
		}
		if (typeof frm.add_child === "function") {
			frm.add_child("ipc_summary", srow);
		} else {
			frm.doc.ipc_summary = [Object.assign({}, srow)];
		}
		frm.__ipc_tieout_target = payload;
		findAndClearForbiddenBoqFields(frm);
		if (typeof frm.dirty === "function") frm.dirty();
		if (typeof frm.refresh_field === "function") {
			frm.refresh_field("disable_rounded_total");
			frm.refresh_field("ipc_summary");
		}
	}

	function renderVarianceBannerOnForm(frm) {
		if (!frm || typeof document === "undefined") return;
		const anchor =
			(frm.layout && frm.layout.wrapper && frm.layout.wrapper[0]) ||
			(frm.$wrapper && frm.$wrapper[0]);
		if (!anchor) return;
		let host = anchor.querySelector(".ct-ipc-si-banner-host");
		if (Number(frm.doc.docstatus || 0) !== 0) {
			if (host) host.textContent = "";
			return;
		}
		const bannerState = computeLiveTieoutBannerState({
			doc: frm.doc,
			tieoutTarget: frm.__ipc_tieout_target,
		});
		if (bannerState.status === "unlinked") {
			if (host) host.textContent = "";
			return;
		}
		if (!host) {
			host = document.createElement("div");
			host.className = "ct-ipc-si-banner-host";
			const formMain = anchor.querySelector(".form-page") || anchor;
			formMain.prepend(host);
		}
		const srow = (frm.doc.ipc_summary && frm.doc.ipc_summary[0]) || {};
		const html = renderVarianceBannerHtml(bannerState, srow);
		if (
			root.ConstructionIPCWorkbench &&
			typeof root.ConstructionIPCWorkbench.safeSetHtml === "function"
		) {
			root.ConstructionIPCWorkbench.safeSetHtml(host, html);
		} else {
			host.innerHTML = html;
		}
	}

	function openLinkApprovedIpcPicker(frm) {
		if (!frm || !frm.doc || Number(frm.doc.docstatus || 0) !== 0) return;
		const { company, project, customer, currency } = frm.doc;
		if (!company || !project || !customer || !currency) {
			frappe.msgprint(
				__(
					"Select Company, Project, Customer, and Currency before linking an approved IPC."
				)
			);
			return;
		}
		frappe.call({
			type: "GET",
			method: "construction.api.ipc_api.get_invoiceable_ipc_certificates",
			args: { company, project, customer, currency },
			callback: function (r) {
				const rows = (r && r.message) || [];
				if (rows.length === 0) {
					frappe.msgprint(
						__(
							"No Commercial Approved uninvoiced IPC certificates match this invoice."
						)
					);
					return;
				}
				const lblType = escapeHtml(__("Type"));
				const lblCertificate = escapeHtml(__("Certificate"));
				const lblPeriod = escapeHtml(__("Period"));
				const lblGrossDue = escapeHtml(__("Gross Due incl. VAT"));
				const lblNetPayable = escapeHtml(__("Approved Net Payable"));
				const lblAction = escapeHtml(__("Action"));
				const tableHtml =
					'<div tabindex="0" role="region" aria-label="' +
					escapeHtml(__("Approved Invoiceable IPC Certificates")) +
					'" class="ct-ipc-table-wrapper">' +
					'<table class="ct-ipc-table"><thead><tr>' +
					'<th scope="col">' +
					lblType +
					"</th>" +
					'<th scope="col">' +
					lblCertificate +
					"</th>" +
					'<th scope="col">' +
					lblPeriod +
					"</th>" +
					'<th scope="col" class="is-num">' +
					lblGrossDue +
					"</th>" +
					'<th scope="col" class="is-num">' +
					lblNetPayable +
					"</th>" +
					'<th scope="col">' +
					lblAction +
					"</th></tr></thead><tbody>" +
					rows
						.map(function (item) {
							const blocked = Boolean(item.negative_invoicing_blocked);
							const actionHtml = blocked
								? '<span class="ct-ipc-badge is-neg" title="' +
								  escapeHtml(item.fd06_block_reason || "") +
								  '">' +
								  escapeHtml(__("FD-06 Blocked")) +
								  "</span>"
								: '<button type="button" class="ct-ipc-action-btn" data-source-type="' +
								  escapeHtml(item.source_certificate_type) +
								  '" data-cert-name="' +
								  escapeHtml(item.name) +
								  '">' +
								  escapeHtml(__("Link Certificate")) +
								  "</button>";
							return (
								"<tr>" +
								'<td data-label="' +
								lblType +
								'">' +
								escapeHtml(item.source_certificate_type) +
								"</td>" +
								'<th scope="row">' +
								escapeHtml(item.ipc_number || item.name) +
								" (" +
								escapeHtml(item.name) +
								")</th>" +
								'<td data-label="' +
								lblPeriod +
								'">' +
								escapeHtml(item.ipc_period_start) +
								" -> " +
								escapeHtml(item.ipc_period_end) +
								"</td>" +
								'<td class="is-num" data-label="' +
								lblGrossDue +
								'">' +
								escapeHtml(item.gross_due_incl_vat || "") +
								"</td>" +
								'<td class="is-num" data-label="' +
								lblNetPayable +
								'">' +
								escapeHtml(item.approved_net_payable) +
								"</td>" +
								'<td data-label="' +
								lblAction +
								'">' +
								actionHtml +
								"</td></tr>"
							);
						})
						.join("") +
					"</tbody></table></div>";

				function attachPickerSelectionHandler(containerEl, onPicked) {
					if (!containerEl) return;
					containerEl.addEventListener("click", function (e) {
						const btn =
							e.target && e.target.closest
								? e.target.closest("button[data-cert-name]")
								: null;
						if (!btn) return;
						const srcType = btn.getAttribute("data-source-type");
						const certName = btn.getAttribute("data-cert-name");
						frappe.call({
							type: "GET",
							method: "construction.api.ipc_api.get_ipc_invoice_summary_payload",
							args: {
								source_certificate_type: srcType,
								certificate_name: certName,
							},
							callback: function (res) {
								if (res && res.message) {
									applyCertificatePayloadToInvoice(frm, res.message);
									renderVarianceBannerOnForm(frm);
								}
								if (typeof onPicked === "function") {
									onPicked();
								}
							},
						});
					});
				}

				if (
					root.ConstructionIPCWorkbench &&
					typeof root.ConstructionIPCWorkbench.openNativeDialog === "function"
				) {
					root.ConstructionIPCWorkbench.openNativeDialog({
						id: "ct-ipc-si-picker-dialog",
						title: __("Link Approved IPC Certificate"),
						bodyHtml: tableHtml,
						allowBackdropClose: true,
						onBuildDom: function (bodyEl, dialogEl) {
							attachPickerSelectionHandler(bodyEl, function () {
								if (typeof dialogEl.close === "function") {
									dialogEl.close("linked");
								}
							});
						},
					});
				} else if (
					typeof frappe.ui !== "undefined" &&
					typeof frappe.ui.Dialog === "function"
				) {
					const fallbackDialog = new frappe.ui.Dialog({
						title: __("Link Approved IPC Certificate"),
						fields: [
							{ fieldtype: "HTML", fieldname: "picker_html", options: tableHtml },
						],
					});
					fallbackDialog.show();
					const bodyEl =
						(fallbackDialog.$wrapper && fallbackDialog.$wrapper[0]) ||
						(fallbackDialog.fields_dict &&
							fallbackDialog.fields_dict.picker_html &&
							fallbackDialog.fields_dict.picker_html.$wrapper &&
							fallbackDialog.fields_dict.picker_html.$wrapper[0]);
					attachPickerSelectionHandler(bodyEl, function () {
						if (typeof fallbackDialog.hide === "function") {
							fallbackDialog.hide();
						}
					});
				}
			},
		});
	}

	function hydrateTieoutTargetAndBanner(frm) {
		// The picker endpoint only accepts certificates eligible for a draft link.
		if (frm && frm.doc && Number(frm.doc.docstatus || 0) !== 0) {
			delete frm.__ipc_tieout_target;
			renderVarianceBannerOnForm(frm);
			return;
		}
		if (!frm || !frm.doc || Number(frm.doc.is_ipc_invoice || 0) !== 1) {
			renderVarianceBannerOnForm(frm);
			return;
		}
		const srow = frm.doc.ipc_summary && frm.doc.ipc_summary[0];
		if (!srow) {
			renderVarianceBannerOnForm(frm);
			return;
		}
		if (frm.__ipc_tieout_target && typeof frappe !== "undefined") {
			renderVarianceBannerOnForm(frm);
			return;
		}
		const srcType = srow.source_certificate_type || "IPC Calculation";
		const certName = srow.ipc_contract_certificate || srow.ipc_calculation;
		if (!certName || typeof frappe === "undefined" || typeof frappe.call !== "function") {
			renderVarianceBannerOnForm(frm);
			return;
		}
		frappe.call({
			type: "GET",
			method: "construction.api.ipc_api.get_ipc_invoice_summary_payload",
			args: { source_certificate_type: srcType, certificate_name: certName },
			callback: function (res) {
				if (res && res.message) {
					frm.__ipc_tieout_target = res.message;
				}
				renderVarianceBannerOnForm(frm);
			},
		});
	}

	function enforceDec04OnItemRow(frm, cdt, cdn) {
		if (!frm || !frm.doc || Number(frm.doc.is_ipc_invoice || 0) !== 1) return;
		const cleared = findAndClearForbiddenBoqFields(frm);
		if (
			cleared > 0 &&
			typeof frappe !== "undefined" &&
			typeof frappe.show_alert === "function"
		) {
			frappe.show_alert({
				message: __(
					"DEC-04: Construction BOQ/Progress Billing detail cannot be entered on an IPC Sales Invoice and was cleared."
				),
				indicator: "orange",
			});
		}
		renderVarianceBannerOnForm(frm);
	}

	if (typeof frappe !== "undefined" && frappe.ui && frappe.ui.form) {
		frappe.ui.form.on("Sales Invoice", {
			refresh: function (frm) {
				if (
					Number(frm.doc.docstatus || 0) === 0 &&
					Number(frm.doc.is_ipc_invoice || 0) === 1
				) {
					frm.add_custom_button(__("Link Approved IPC"), function () {
						openLinkApprovedIpcPicker(frm);
					});
				}
				hydrateTieoutTargetAndBanner(frm);
			},
			is_ipc_invoice: function (frm) {
				if (
					Number(frm.doc.is_ipc_invoice || 0) === 1 &&
					Number(frm.doc.docstatus || 0) === 0
				) {
					if (Number(frm.doc.disable_rounded_total || 0) !== 1) {
						frm.set_value("disable_rounded_total", 1);
					}
					const cleared = findAndClearForbiddenBoqFields(frm);
					if (cleared > 0) {
						frappe.show_alert({
							message: __(
								"DEC-04: Cleared construction BOQ fields from {0} Sales Invoice Item row(s).",
								[cleared]
							),
							indicator: "orange",
						});
					}
				}
				frm.refresh();
			},
			grand_total: function (frm) {
				renderVarianceBannerOnForm(frm);
			},
			net_total: function (frm) {
				renderVarianceBannerOnForm(frm);
			},
			total_taxes_and_charges: function (frm) {
				renderVarianceBannerOnForm(frm);
			},
			disable_rounded_total: function (frm) {
				renderVarianceBannerOnForm(frm);
			},
			taxes_on_form_rendered: function (frm) {
				renderVarianceBannerOnForm(frm);
			},
		});

		frappe.ui.form.on("Sales Invoice Item", {
			items_add: enforceDec04OnItemRow,
			is_progress_billing: enforceDec04OnItemRow,
			boq_header: enforceDec04OnItemRow,
			boq_structure: enforceDec04OnItemRow,
			boq_item: enforceDec04OnItemRow,
			boq_item_stage: enforceDec04OnItemRow,
		});
	}

	const exported = {
		parseScaledDecimal,
		formatScaledDecimal,
		computeLiveTieoutBannerState,
		renderVarianceBannerHtml,
		findAndClearForbiddenBoqFields,
		applyCertificatePayloadToInvoice,
		openLinkApprovedIpcPicker,
		renderVarianceBannerOnForm,
	};

	if (typeof root !== "undefined") {
		root.ConstructionIPCSalesInvoice = exported;
	}
	if (typeof module !== "undefined" && module.exports) {
		module.exports = exported;
	}
})(typeof window !== "undefined" ? window : globalThis);
