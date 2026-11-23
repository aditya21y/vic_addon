// Jurnal yang dibikin otomatis sama sistem (Reverse Journal DP, Reklas PPN Tertunda, Reklas PPN DP)
// ditampilin sebagai indikator dashboard yang bisa diklik ke Journal Entry-nya, biar gak "ujug-ujug"
// muncul di GL. Lihat vic_addon/vic/auto_journal.py.

["Sales Invoice", "Purchase Invoice", "Payment Entry"].forEach((doctype) => {
	frappe.ui.form.on(doctype, {
		refresh(frm) {
			if (frm.is_new() || frm.doc.docstatus === 0) return;
			show_auto_journals(frm);
		},
	});
});

function show_auto_journals(frm) {
	frappe.call({
		method: "vic_addon.vic.auto_journal.get_auto_journals",
		args: { doctype: frm.doctype, name: frm.doc.name },
		callback({ message }) {
			(message || []).forEach((row) => {
				const amount = format_currency(row.amount, frm.doc.currency || frm.doc.paid_from_account_currency);
				const label = `${row.label}: ${row.journal} (${amount})${row.draft ? " · " + __("Draft") : ""}`;
				frm.dashboard
					.add_indicator(label, row.draft ? "orange" : "blue")
					.css("cursor", "pointer")
					.attr("title", __("Open Journal Entry"))
					.on("click", () => frappe.set_route("Form", "Journal Entry", row.journal));
			});
		},
	});
}
