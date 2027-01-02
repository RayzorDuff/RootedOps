frappe.query_reports["W2 Preparation Report"] = {
  filters: [
    {
      fieldname: "company",
      label: __("Company"),
      fieldtype: "Link",
      options: "Company",
      reqd: 1,
      default: frappe.defaults.get_user_default("Company"),
    },
    {
      fieldname: "year",
      label: __("Year Wages Were Paid"),
      fieldtype: "Int",
      reqd: 1,
      // Through June, last year's forms are the ones being prepared.
      default: new Date().getFullYear() - (new Date().getMonth() < 6 ? 1 : 0),
    },
    {
      fieldname: "household_employer",
      label: __("Household Employer (Schedule H)"),
      fieldtype: "Check",
      default: 0,
    },
  ],
};
