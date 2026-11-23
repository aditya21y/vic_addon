// List view Purchase Invoice: aksi bulk "Reklas PPN Tertunda" di menu Actions (centang invoice dulu).
// Satu Journal Entry per invoice; yang gak eligible (belum submit, gak dicentang PPN Tertunda, udah
// Reclassed / Reversed) dilewatin. Lihat `bulk_reclass` di vic_addon/vic/ppn_tertunda.py.
//
// Setingan list view bawaan ERPNext (indikator status, dll) dipertahanin - cuma `onload`-nya ditambahin.
(() => {
	const settings = frappe.listview_settings["Purchase Invoice"] || {};
	const original_onload = settings.onload;

	settings.onload = function (listview) {
		if (original_onload) original_onload.call(this, listview);

		listview.page.add_actions_menu_item(__("Reklas PPN Tertunda"), () => bulk_reclass_ppn(listview), false);
	};

	frappe.listview_settings["Purchase Invoice"] = settings;
})();

function bulk_reclass_ppn(listview) {
	const invoices = listview.get_checked_items(true);
	if (!invoices.length) {
		frappe.msgprint(__("Select the Purchase Invoices to reclassify first."));
		return;
	}

	const dialog = new frappe.ui.Dialog({
		title: __("Reklas PPN Tertunda ({0} invoice)", [invoices.length]),
		fields: [
			{
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"One Journal Entry per invoice (Dr PPN Masukan / Cr PPN Masukan Tertunda). Invoices that are not submitted, not checked PPN Tertunda, or already Reclassed / Reversed are skipped."
				)}</p>`,
			},
			{
				fieldtype: "Date",
				fieldname: "posting_date",
				label: __("Posting Date"),
				description: __("Usually the date the tax invoice (faktur pajak) is received"),
				default: frappe.datetime.get_today(),
				reqd: 1,
			},
			{
				fieldtype: "Check",
				fieldname: "submit",
				label: __("Submit Journal Entries"),
				default: 1,
			},
		],
		primary_action_label: __("Reclassify"),
		primary_action(values) {
			frappe.call({
				method: "vic_addon.vic.ppn_tertunda.bulk_reclass",
				args: { invoices, posting_date: values.posting_date, submit: values.submit },
				freeze: true,
				freeze_message: __("Reclassifying PPN Tertunda..."),
				callback({ message }) {
					dialog.hide();
					show_bulk_result(message || {});
					listview.clear_checked_items();
					listview.refresh();
				},
			});
		},
	});
	dialog.show();
}

function show_bulk_result({ done = [], skipped = [] }) {
	const link = (doctype, name) => `<a href="/app/${frappe.router.slug(doctype)}/${encodeURIComponent(name)}">${name}</a>`;
	let html = "";

	if (done.length) {
		html += `<p><b>${__("Reclassified")} (${done.length})</b></p><ul>`;
		done.forEach((row) => {
			html += `<li>${link("Purchase Invoice", row.invoice)} → ${link("Journal Entry", row.journal_entry)}${
				row.submitted ? "" : " (" + __("Draft") + ")"
			}</li>`;
		});
		html += "</ul>";
	}
	if (skipped.length) {
		html += `<p><b>${__("Skipped")} (${skipped.length})</b></p><ul>`;
		skipped.forEach((row) => {
			html += `<li>${link("Purchase Invoice", row.invoice)}: ${frappe.utils.escape_html(row.reason)}</li>`;
		});
		html += "</ul>";
	}

	frappe.msgprint({
		title: __("Reklas PPN Tertunda"),
		indicator: skipped.length && !done.length ? "orange" : "green",
		message: html || __("Nothing to do."),
	});
}
