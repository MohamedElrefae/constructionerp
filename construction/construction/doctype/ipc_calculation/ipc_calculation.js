(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionIPCCalculationFormActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const PREPARER_ROLES = [
			"Administrator",
			"System Manager",
			"QS Engineer",
			"Project Manager",
			"Contracts Manager",
			"Construction Owner",
		];

		function translate(text, args) {
			const fn = root && root.__;
			if (typeof fn === "function") {
				return fn(text, args);
			}
			if (!Array.isArray(args)) {
				return text;
			}
			return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
				return String(args[Number(idx)]);
			});
		}

		function getUserRoles() {
			const f = root && root.frappe;
			if (!f) {
				return [];
			}
			if (Array.isArray(f.user_roles)) {
				return f.user_roles;
			}
			if (f.boot && f.boot.user && Array.isArray(f.boot.user.roles)) {
				return f.boot.user.roles;
			}
			return [];
		}

		function hasPreparerRole() {
			const roles = getUserRoles();
			return PREPARER_ROLES.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
		}

		function isEligibleForDraftRefresh(frm) {
			if (!frm || !frm.doc) {
				return false;
			}
			if (typeof frm.is_new === "function" && frm.is_new()) {
				return false;
			}
			if (frm.doc.status !== "Draft") {
				return false;
			}
			if (Number(frm.doc.is_opening_baseline || 0) === 1) {
				return false;
			}
			if (String(frm.doc.contract_certificate || "").trim() !== "") {
				return false;
			}
			return hasPreparerRole();
		}

		function formatNetValue(val) {
			const num = Number(val || 0);
			return Number.isFinite(num) ? num.toFixed(2) : "0.00";
		}

		function runRefreshDraftIpc(frm) {
			const f = root && root.frappe;
			if (!f) {
				return;
			}
			if (typeof frm.is_dirty === "function" && frm.is_dirty()) {
				if (typeof f.msgprint === "function") {
					f.msgprint({
						title: translate("Unsaved Changes"),
						message: translate(
							"Please save or discard unsaved form changes before refreshing from approved measurements."
						),
						indicator: "orange",
					});
				}
				return;
			}

			const executeRefresh = function () {
				const beforeNet = formatNetValue(frm.doc.approved_net_payable);
				const beforeCount = Array.isArray(frm.doc.items) ? frm.doc.items.length : 0;
				const beforeHash = String(frm.doc.evidence_manifest_hash || "");

				f.call({
					method: "construction.api.ipc_api.refresh_draft_ipc",
					type: "POST",
					freeze: true,
					freeze_message: translate(
						"Refreshing draft IPC from approved measurements..."
					),
					args: { ipc_name: frm.doc.name },
					callback: function (r) {
						if (!r || !r.message) {
							return;
						}
						const doc = r.message;
						const afterNet = formatNetValue(doc.approved_net_payable);
						const afterCount = Array.isArray(doc.items)
							? doc.items.length
							: beforeCount;
						const afterHash = String(doc.evidence_manifest_hash || "");
						const hashNote =
							beforeHash !== afterHash
								? translate("Evidence changed")
								: translate("Evidence unchanged");
						if (typeof f.show_alert === "function") {
							f.show_alert({
								message: translate(
									"Draft refreshed ({0}): Net Payable {1} -> {2}, Items {3} -> {4}",
									[hashNote, beforeNet, afterNet, beforeCount, afterCount]
								),
								indicator: "green",
							});
						}
						if (typeof frm.reload_doc === "function") {
							frm.reload_doc();
						}
					},
				});
			};

			if (typeof f.confirm === "function") {
				f.confirm(
					translate(
						"Refreshing from approved measurements will overwrite computed draft quantities and totals as of the cutoff date. Continue?"
					),
					executeRefresh
				);
			} else {
				executeRefresh();
			}
		}

		function configureRefreshButton(frm) {
			const f = root && root.frappe;
			if (
				!f ||
				typeof f.call !== "function" ||
				typeof frm.add_custom_button !== "function" ||
				!isEligibleForDraftRefresh(frm)
			) {
				return;
			}
			f.call({
				method: "construction.api.ipc_api.get_ipc_feature_flags",
				type: "GET",
				callback: function (r) {
					const flags = r && r.message;
					if (!flags || flags.enable_ipc_certification !== true) {
						return;
					}
					if (!isEligibleForDraftRefresh(frm)) {
						return;
					}
					frm.add_custom_button(
						translate("Refresh from Approved Measurements"),
						function () {
							runRefreshDraftIpc(frm);
						},
						translate("Workflow")
					);
				},
				error: function () {
					// Fail closed on flag lookup failure.
				},
			});
		}

		const f = root && root.frappe;
		if (f && f.ui && f.ui.form && typeof f.ui.form.on === "function") {
			f.ui.form.on("IPC Calculation", {
				refresh: function (frm) {
					if (
						root &&
						root.ConstructionIPCWorkbench &&
						typeof root.ConstructionIPCWorkbench.configureCertificateForm === "function"
					) {
						root.ConstructionIPCWorkbench.configureCertificateForm(frm);
					}
					configureRefreshButton(frm);
				},
			});
		}

		return {
			PREPARER_ROLES: PREPARER_ROLES,
			isEligibleForDraftRefresh: isEligibleForDraftRefresh,
			runRefreshDraftIpc: runRefreshDraftIpc,
			configureRefreshButton: configureRefreshButton,
		};
	}
);
