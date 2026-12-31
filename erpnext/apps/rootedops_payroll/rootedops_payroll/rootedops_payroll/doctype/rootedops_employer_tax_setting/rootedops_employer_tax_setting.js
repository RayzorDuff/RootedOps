// The account number is on the Company; next year starts from this year's elections.
frappe.ui.form.on("RootedOps Employer Tax Setting", {
	refresh(frm) {
		if (!frm.doc.company) return;
		frm.add_custom_button(__("Company Registration"), () =>
			frappe.set_route("Form", "Company", frm.doc.company));
		if (!frm.is_new()) {
			frm.add_custom_button(__("Prepare Next Year"), () =>
				rootedops_payroll.prepare_tax_year(frm.doc.company, Number(frm.doc.effective_from.slice(0, 4)) + 1));
		}
	},
});
