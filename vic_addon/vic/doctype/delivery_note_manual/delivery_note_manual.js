// DN Manual cuma buat print per pengiriman. Isinya ditarik dari Delivery Note: sisa barang yang belum
// masuk DN Manual lain. User tinggal ngurangin qty / ngehapus baris yang gak ikut dikirim.
const MAKE_METHOD =
	"vic_addon.vic.doctype.delivery_note_manual.delivery_note_manual.make_delivery_note_manual";

frappe.ui.form.on("Delivery Note Manual", {
	setup(frm) {
		frm.set_query("delivery_note", () => ({ filters: { docstatus: ["<", 2], is_return: 0 } }));
	},
	refresh(frm) {
		// barisnya harus dari Delivery Note, jadi gak bisa nambah baris sendiri
		frm.set_df_property("items", "cannot_add_rows", 1);
		if (frm.is_new()) return;

		frm.add_custom_button(__("Print"), () => frm.print_doc());
	},
	// dibikin dari list (bukan dari tombol di Delivery Note): isinya ditarik begitu DN dipilih
	delivery_note(frm) {
		if (!frm.is_new() || !frm.doc.delivery_note) return;

		frappe.model.open_mapped_doc({ method: MAKE_METHOD, source_name: frm.doc.delivery_note });
	},
});
