/* ERP Item form: canonical product content from Commercial Product Content.
 * This preview stores no duplicate Item fields and never publishes to Woo.
 */
// The editorial save requires every reviewed field. Frappe's dialog.get_values()
// leaves out empty optional fields, so send each one explicitly ("" when blank).
const ROOTEDOPS_EDITORIAL_FIELDS = ["public_title", "short_description", "full_description",
                                    "seo_title", "seo_description"];
function rootedops_editorial_values(dialog) {
  const checked = dialog.get_values();
  if (!checked) return null;
  const values = { publication_status: checked.publication_status };
  ROOTEDOPS_EDITORIAL_FIELDS.forEach((name) => {
    const value = dialog.get_value(name);
    values[name] = value == null ? "" : String(value);
  });
  return values;
}

frappe.ui.form.on("Item", {
  refresh(frm) {
    const wrapper = frm.fields_dict.rootedops_commerce_preview;
    if (frm.is_new() || !wrapper) return;
    const item = frm.doc.name;
    const esc = (value) => $("<div>").text(String(value == null ? "" : value)).html();
    wrapper.$wrapper.empty().text(__("Loading commerce content…"));
    frappe.call({
      method: "rootedops_commerce.item_editorial.get_item_editorial",
      type: "GET",
      args: { item: item },
      callback(response) {
        if (frm.doc.name !== item) return;
        const d = response.message;
        if (!d) {
          wrapper.$wrapper.text(__("Commerce content unavailable"));
          return;
        }
        const fields = d.fields;
        const sections = [
          [__("Public title"), fields.public_title],
          [__("Short description"), fields.short_description],
          [__("Full description"), fields.full_description],
          [__("SEO title"), fields.seo_title],
          [__("SEO description"), fields.seo_description]
        ];
        let html = '<div class="rootedops-commerce-content">';
        html += '<p><strong>' + esc(__("Publication status")) + ':</strong> '
              + esc(d.publication_status) + ' — ' + esc(__("Editing does not publish to WooCommerce")) + '</p>';
        sections.forEach(([label, value]) => {
          html += '<p><strong>' + esc(label) + '</strong></p>';
          html += '<div style="white-space:pre-wrap;margin-bottom:12px">' + esc(value) + '</div>';
        });
        html += '<p><strong>' + esc(__("MushroomProcess available quantity (read-only)")) + '</strong></p>';
        (d.operational_availability || []).forEach(row => {
          html += '<p>' + esc(row.mushroomprocess_ecommerce_id) + ': ' +
            esc(row.available_quantity) + ' (' + esc(row.source_observed_at) + ')</p>';
        });
        html += '<p><strong>' + esc(__("Gallery / alt text")) + ' (' + d.gallery.length + ')</strong></p>';
        d.gallery.forEach((row) => {
          html += '<p>' + esc(row.image) + ' — ' + esc(row.alt_text) + ' — ' + esc(row.source_url) + '</p>';
        });
        html += '<p><strong>' + esc(__("Channel overrides")) + ' (' + d.channel_overrides.length + ')</strong></p>';
        d.channel_overrides.forEach((row) => {
          html += '<p>' + esc(row.provider) + ' / ' + esc(row.site_key) + ': ' +
                  esc(row.title) + '</p><div style="white-space:pre-wrap">' +
                  esc(row.short_description) + '</div><div style="white-space:pre-wrap">' +
                  esc(row.full_description) + '</div>';
        });
        html += '<p><strong>' + esc(__("Source key")) + ':</strong> ' + esc(d.source_key) + '</p>';
        html += '<p class="text-muted">' +
          esc(__("ERPNext owns this text and SEO. Images and page layout are edited in WooCommerce; stock, " +
                 "mapping and sellability in MushroomProcess. Use Open Full Commerce Record for channel overrides. " +
                 "Storefront publication remains a separate reviewed request.")) +
          '</p></div>';
        wrapper.$wrapper.html(html);
        frm.add_custom_button(__("Open Full Commerce Record"), () => {
          frappe.set_route("Form", "Commercial Product Content", item);
        }, __("Commerce"));

        if (d.can_write) {
          frm.add_custom_button(__("Edit Commerce Content"), () => {
            const dialog = new frappe.ui.Dialog({
              title: __("Edit authoritative product content"),
              fields: [
                { fieldname: "publication_status", label: __("ERPNext publication status"), fieldtype: "Select",
                  options: "Draft\nPublished\nRetired", reqd: 1, default: d.publication_status || "Draft",
                  description: __("Published marks this content approved for the storefront. It does not publish " +
                                  "or unhide the WooCommerce product; request publication from Inventory & Commerce Mapping.") },
                { fieldname: "public_title", label: __("Public title"), fieldtype: "Data",
                  reqd: 1, default: fields.public_title },
                { fieldname: "short_description", label: __("Short description"),
                  fieldtype: "Small Text", default: fields.short_description },
                { fieldname: "full_description", label: __("Full description"),
                  fieldtype: "Text Editor", default: fields.full_description },
                { fieldname: "seo_title", label: __("SEO title"),
                  fieldtype: "Data", default: fields.seo_title },
                { fieldname: "seo_description", label: __("SEO description"),
                  fieldtype: "Small Text", default: fields.seo_description,
                  description: __("SEO title and description are shown by the RootedOps Commerce SEO WordPress " +
                                  "plugin (page title and meta description) after projection to WooCommerce.") }
              ],
              primary_action_label: __("Save in ERPNext")
            });
            dialog.set_primary_action(__("Save in ERPNext"), async () => {
              const values = rootedops_editorial_values(dialog);
              if (!values) return;
              dialog.get_primary_btn().prop("disabled", true);
              try {
                await frappe.call({
                  method: "rootedops_commerce.item_editorial.save_item_editorial",
                  args: { item: item, expected_modified: d.modified, values: values }
                });
                dialog.hide();
                await frm.reload_doc();
                frappe.show_alert({ message: __("ERPNext content saved. WooCommerce was not changed or published."),
                                    indicator: "green" });
              } finally {
                dialog.get_primary_btn().prop("disabled", false);
              }
            });
            dialog.show();
          }, __("Commerce"));
        }
      },
      error() {
        wrapper.$wrapper.text(__("Could not load commerce content. Check permissions or app migration."));
      }
    });
  }
});

// Enter from the Inventory & Commerce Mapping page's verified ERP Item link.
// The ERP session supplies the reviewer identity and enforces accounting access.
// Saved reviews are immutable, so the form below always proposes a new one; what is
// already recorded is shown above it.
function rootedops_tax_review_html(status) {
  const esc = (value) => $("<div>").text(String(value == null ? "" : value)).html();
  const line = (review) => esc(status.options[review.category] || review.category) + " — " +
    esc(__("Colorado GIS {0}", [review.gis_classification])) + " — " + esc(__("effective {0}", [review.effective_from])) +
    '<br><span class="text-muted">' + esc(__("Reviewed by {0}", [review.reviewer])) + ": " +
    esc(review.review_reference) + "</span>";
  let html = "<p><strong>" + esc(__("Current classification")) + "</strong><br>" +
    (status.current ? line(status.current) : esc(__("Not classified. A tax review is required."))) + "</p>";
  if (status.latest && status.latest.name !== status.current?.name) {
    html += "<p><strong>" + esc(__("Recorded for a later date")) + "</strong><br>" + line(status.latest) + "</p>";
  }
  const earlier = (status.history || []).filter(
    (review) => ![status.current?.name, status.latest?.name].includes(review.name));
  if (earlier.length) {
    html += "<details><summary>" + esc(__("Earlier reviews ({0})", [earlier.length])) + "</summary>" +
      earlier.map((review) => "<p>" + line(review) + "</p>").join("") + "</details>";
  }
  return html;
}

async function rootedops_tax_dialog(frm, item) {
  const read = async () => (await frappe.call({
    method: "rootedops_commerce.item_tax_review.item_tax_status", type: "GET", args: { item }
  })).message;
  const status = await read();
  if (frm.doc.name !== item || !status) return;
  const recorded = { fieldname: "recorded", fieldtype: "HTML", options: rootedops_tax_review_html(status) };
  if (!status.can_review) {
    new frappe.ui.Dialog({ title: __("Tax Classification"), fields: [recorded] }).show();
    return;
  }
  const dialog = new frappe.ui.Dialog({
    title: __("Tax Classification"),
    fields: [
      recorded,
      { fieldname: "new_review", label: __("Record a new review"), fieldtype: "Section Break",
        description: __("Leave this empty to keep the current classification.") },
      { fieldname: "classification", label: __("New classification"), fieldtype: "Select",
        options: ["", ...Object.values(status.options)].join("\n"), reqd: 1 },
      { fieldname: "effective_from", label: __("Effective From (UTC)"), fieldtype: "Date", default: status.day, reqd: 1 },
      { fieldname: "review_reference", label: __("Review Reference"), fieldtype: "Small Text", reqd: 1 }
    ],
    primary_action_label: __("Record Review"),
    async primary_action(values) {
      const category = Object.keys(status.options).find(key => status.options[key] === values.classification);
      dialog.get_primary_btn().prop("disabled", true);
      try {
        await frappe.call({
          method: "rootedops_commerce.item_tax_review.approve_item_tax",
          args: { item, category, effective_from: values.effective_from,
            review_reference: values.review_reference, expected_prior: status.latest?.name || "" }
        });
      } finally {
        dialog.get_primary_btn().prop("disabled", false);
      }
      dialog.hide();
      // Show what ERPNext now has, not what was typed.
      const saved = await read();
      frappe.msgprint({ title: __("Tax classification recorded in ERPNext"), indicator: "green",
        message: rootedops_tax_review_html(saved) });
    }
  });
  dialog.show();
}

frappe.ui.form.on("Item", {
  refresh(frm) {
    if (frm.is_new()) return;
    const item = frm.doc.name;
    frm.add_custom_button(__("Tax Classification"), () => rootedops_tax_dialog(frm, item), __("Commerce"));
  }
});

frappe.ui.form.on("Item", {
  refresh(frm) {
    if (frm.is_new()) return;
    const item = frm.doc.name;
    frm.add_custom_button(__("Geographic Eligibility"), async () => {
      const { message: status } = await frappe.call({
        method: "rootedops_commerce.geographic_review.geographic_status", type: "GET", args: { item }
      });
      const policy = status.current?.policy;
      const summary = policy
        ? status.actions.map(action => `${__(action)}: ${policy.rules[action].mode}`).join(" · ")
        : __("Geographic review required");
      if (!status.can_review) {
        frappe.msgprint(summary);
        return;
      }
      const fields = [
        { fieldname: "effective_from", label: __("Effective From (UTC)"), fieldtype: "Date", default: status.day, reqd: 1 },
        { fieldname: "review_expires", label: __("Review Expires"), fieldtype: "Date" },
        { fieldname: "reference", label: __("Compliance Reference"), fieldtype: "Small Text", reqd: 1 }
      ];
      const modes = {
        pending: __("Requires review"), unrestricted: __("No additional restriction"),
        include: __("Allow listed areas"), exclude: __("Exclude listed areas")
      };
      status.actions.forEach(action => {
        fields.push({ fieldname: action, label: __(action), fieldtype: "Select", reqd: 1,
          options: Object.values(modes).join("\n"), default: modes[policy?.rules[action].mode || "pending"] });
        fields.push({ fieldname: action + "_areas", label: __("{0} countries or regions", [action]),
          fieldtype: "Small Text", default: policy?.rules[action].jurisdictions.join(", ") || "",
          description: __("Use country or region codes, separated by commas.") });
      });
      frappe.prompt(fields, async values => {
        const rules = {};
        status.actions.forEach(action => {
          const mode = Object.keys(modes).find(key => modes[key] === values[action]);
          const areas = (values[action + "_areas"] || "").split(",").map(v => v.trim().toUpperCase()).filter(Boolean);
          rules[action] = { mode, jurisdictions: [...new Set(areas)].sort() };
        });
        await frappe.call({
          method: "rootedops_commerce.geographic_review.approve_geographic_review",
          args: { item, effective_from: values.effective_from, reference: values.reference, rules,
            review_expires: values.review_expires, expected_prior: status.latest?.revision || "" }
        });
        frappe.show_alert({ message: __("Geographic eligibility review recorded"), indicator: "green" });
      }, summary, __("Record Review"));
    }, __("Commerce"));
  }
});
