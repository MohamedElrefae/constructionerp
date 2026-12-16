(function (root, factory) {
	const api = factory(root);
	if (typeof module !== "undefined" && module.exports) {
		module.exports = api;
	}
	if (root) {
		root.ConstructionHeldFundPoolListActions = api;
	}
})(
	typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this,
	function (root) {
		const POOL_CREATOR_ROLES = ["Accounts Manager", "System Manager"];

		const __ =
			root && typeof root.__ === "function"
				? root.__
				: function (text, args) {
						if (!Array.isArray(args)) {
							return text;
						}
						return String(text).replace(/\{(\d+)\}/g, function (_m, idx) {
							return String(args[Number(idx)]);
						});
				  };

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

		function hasPoolCreatorRole() {
			const roles = getUserRoles();
			return POOL_CREATOR_ROLES.some(function (role) {
				return roles.indexOf(role) !== -1;
			});
		}

		function fetchIpcFlags(onResult) {
			const f = root && root.frappe;
			if (!f || typeof f.call !== "function") {
				onResult(null);
				return;
			}
			f.call({
				method: "construction.api.ipc_api.get_ipc_feature_flags",
				type: "GET",
				callback: function (r) {
					onResult((r && r.message) || null);
				},
				error: function () {
					onResult(null);
				},
			});
		}

		function parseOptionalJson(raw, fieldLabel) {
			const trimmed = String(raw == null ? "" : raw).trim();
			if (!trimmed) {
				return null;
			}
			try {
				return JSON.parse(trimmed);
			} catch (_err) {
				const f = root && root.frappe;
				if (f && typeof f.msgprint === "function") {
					f.msgprint({
						title: __("Invalid JSON"),
						message: __("{0} must be valid JSON.", [fieldLabel]),
						indicator: "red",
					});
				}
				return undefined;
			}
		}

		function openCreatePoolsDialog(listview) {
			const f = root && root.frappe;
			if (!f || typeof f.ui === "undefined" || typeof f.ui.Dialog !== "function") {
				return;
			}
			let dialog = null;
			dialog = new f.ui.Dialog({
				title: __("Create Held-Fund Pools"),
				fields: [
					{
						fieldname: "profile_name",
						fieldtype: "Link",
						options: "Contract Commercial Profile",
						label: __("Commercial Profile"),
						reqd: 1,
						get_query: function () {
							return {
								filters: {
									approval_state: "Active",
								},
							};
						},
					},
					{
						fieldname: "cutover_name",
						fieldtype: "Link",
						options: "Contract Deduction Cutover",
						label: __("Applied Deduction Cutover"),
						reqd: 1,
						get_query: function () {
							const filters = {
								status: ["in", ["Finance Verified", "Applied"]],
							};
							if (dialog && typeof dialog.get_value === "function") {
								const profileName = String(
									dialog.get_value("profile_name") || ""
								).trim();
								if (profileName) {
									filters.commercial_profile = profileName;
								}
							}
							return { filters: filters };
						},
					},
					{
						fieldname: "opening_as_of_date",
						fieldtype: "Date",
						label: __("Opening As-Of Date (Optional)"),
					},
					{
						fieldname: "openings",
						fieldtype: "Code",
						options: "JSON",
						label: __("Pool Openings JSON (Optional)"),
					},
				],
				primary_action_label: __("Create Pools"),
				primary_action: function (values) {
					const opts = values || {};
					const profileName = String(opts.profile_name || "").trim();
					const cutoverName = String(opts.cutover_name || "").trim();
					if (!profileName || !cutoverName) {
						return;
					}
					const parsedOpenings = parseOptionalJson(
						opts.openings,
						__("Pool Openings JSON (Optional)")
					);
					if (parsedOpenings === undefined) {
						return;
					}
					const executeCreate = function () {
						const args = {
							profile_name: profileName,
							cutover_name: cutoverName,
						};
						const asOf = String(opts.opening_as_of_date || "").trim();
						if (asOf) {
							args.opening_as_of_date = asOf;
						}
						if (parsedOpenings !== null) {
							args.openings = JSON.stringify(parsedOpenings);
						}
						f.call({
							method: "construction.api.held_fund_api.create_held_fund_pools",
							type: "POST",
							freeze: true,
							freeze_message: __("Creating held-fund pools..."),
							args: args,
							callback: function (r) {
								if (!r || !Array.isArray(r.message)) {
									return;
								}
								dialog.hide();
								const pools = r.message;
								if (typeof f.show_alert === "function") {
									f.show_alert({
										message: __("Created or loaded {0} held-fund pool(s).", [
											pools.length,
										]),
										indicator: "green",
									});
								}
								if (listview && typeof listview.refresh === "function") {
									listview.refresh();
								}
								if (
									pools.length === 1 &&
									pools[0] &&
									pools[0].name &&
									typeof f.set_route === "function"
								) {
									f.set_route("Form", "Contract Held-Fund Pool", pools[0].name);
								}
							},
						});
					};
					if (typeof f.confirm === "function") {
						f.confirm(
							__("Create held-fund pools from cutover {0} on profile {1}?", [
								cutoverName,
								profileName,
							]),
							executeCreate
						);
					} else {
						executeCreate();
					}
				},
			});
			dialog.show();
		}

		function configurePoolListView(listview) {
			if (!listview || !listview.page || typeof listview.page.add_inner_button !== "function") {
				return;
			}
			if (!hasPoolCreatorRole()) {
				return;
			}
			fetchIpcFlags(function (flags) {
				if (!flags || flags.enable_ipc_certification !== true) {
					return;
				}
				listview.page.add_inner_button(__("Create Held-Fund Pools"), function () {
					openCreatePoolsDialog(listview);
				});
			});
		}

		const f = root && root.frappe;
		if (f) {
			f.listview_settings = f.listview_settings || {};
			const existing = f.listview_settings["Contract Held-Fund Pool"] || {};
			const origOnload = existing.onload;
			f.listview_settings["Contract Held-Fund Pool"] = Object.assign({}, existing, {
				onload: function (listview) {
					if (typeof origOnload === "function") {
						origOnload(listview);
					}
					configurePoolListView(listview);
				},
			});
		}

		return {
			POOL_CREATOR_ROLES: POOL_CREATOR_ROLES,
			openCreatePoolsDialog: openCreatePoolsDialog,
			configurePoolListView: configurePoolListView,
		};
	}
);
