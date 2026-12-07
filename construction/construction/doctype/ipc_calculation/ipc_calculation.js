frappe.ui.form.on("IPC Calculation", {
	refresh: function (frm) {
		if (
			typeof window !== "undefined" &&
			window.ConstructionIPCWorkbench &&
			typeof window.ConstructionIPCWorkbench.configureCertificateForm === "function"
		) {
			window.ConstructionIPCWorkbench.configureCertificateForm(frm);
		}
	},
});
