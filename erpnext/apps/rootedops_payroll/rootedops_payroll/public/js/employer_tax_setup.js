// Shared by the Company and employer tax setting forms.
frappe.provide("rootedops_payroll");

rootedops_payroll.TAX_SETTING = "RootedOps Employer Tax Setting";

rootedops_payroll.prepare_tax_year = async function (company, year) {
	const { message } = await frappe.call({
		method: "rootedops_payroll.services.tax_context.next_year_setting",
		args: { company, year },
	});
	if (message.existing) {
		frappe.set_route("Form", rootedops_payroll.TAX_SETTING, message.existing);
		return;
	}
	frappe.new_doc(rootedops_payroll.TAX_SETTING, message.values);
	frappe.show_alert(__("Check the carried elections, then enter the UI rate from the {0} notice.", [year]));
};

frappe.ui.form.on("Company", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_read(rootedops_payroll.TAX_SETTING)) return;
		const group = __("RootedOps Payroll");
		frm.add_custom_button(__("Payroll Tax Settings"), () =>
			frappe.set_route("List", rootedops_payroll.TAX_SETTING, { company: frm.doc.name }), group);
		if (frappe.model.can_create(rootedops_payroll.TAX_SETTING)) {
			frm.add_custom_button(__("Prepare a Tax Year"), () =>
				frappe.prompt(
					{ fieldname: "year", label: __("Payment Year"), fieldtype: "Int", reqd: 1,
						default: new Date().getFullYear() + 1 },
					(values) => rootedops_payroll.prepare_tax_year(frm.doc.name, values.year),
					__("Prepare a Tax Year")), group);
		}
	},
});
