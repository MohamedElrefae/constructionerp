frappe.ui.form.on("IPC Contract Certificate", {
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
