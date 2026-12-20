// Item Replacement (Sales Order, Delivery Note, Sales Invoice, Delivery Note Manual): isi nomor baris item -> keterangannya
// keisi sendiri, terus pilih item penggantinya. Cuma buat print (lihat vic/item_replacement.py).
//
// Nomor baris bisa geser waktu item dihapus / dipindah, jadi yang dipegang ID barisnya (`source_row`).
// Dicek lagi di server tiap disimpan.
//
// File ini dipasang di empat doctype - dijaga biar handler child table-nya cuma kepasang sekali.
if (!window.vic_item_replacement_loaded) {
	window.vic_item_replacement_loaded = true;

	const TABLE = "custom_item_replacements";
	const DETAILS = ["item_code", "item_name", "qty", "uom"];

	// DN Manual: barisnya nunjuk ke baris Delivery Note (`dn_detail`)
	const get_source_row = (item) =>
		item.doctype === "Delivery Note Manual Item" ? item.dn_detail || item.name : item.so_detail || item.name;

	// samain nomor baris, qty, dll di tabel sama baris itemnya
	const refresh_rows = (frm) => {
		const rows = frm.doc[TABLE] || [];
		if (!rows.length) return;

		const taken = new Set();
		rows.forEach((row) => {
			if (!row.source_row) return;
			const candidates = (frm.doc.items || []).filter(
				(item) => !taken.has(item.name) && [item.so_detail, item.dn_detail, item.name].includes(row.source_row)
			);
			const item = candidates.find((item) => item.idx === row.row_no) || candidates[0];
			if (!item) return;

			taken.add(item.name);
			row.row_no = item.idx;
			DETAILS.forEach((field) => (row[field] = item[field]));
		});
		frm.refresh_field(TABLE);
	};

	const set_row = (cdt, cdn, values) =>
		Object.entries(values).forEach(([field, value]) => frappe.model.set_value(cdt, cdn, field, value));

	frappe.ui.form.on("Item Replacement", {
		row_no(frm, cdt, cdn) {
			const row = locals[cdt][cdn];
			const empty = { source_row: "", item_code: "", item_name: "", qty: 0, uom: "", replacement_uom: "" };
			if (!row.row_no) return set_row(cdt, cdn, empty);

			const item = (frm.doc.items || []).find((item) => item.idx === row.row_no && item.item_code);
			const used = (frm.doc[TABLE] || []).some(
				(other) => other.name !== row.name && other.row_no === row.row_no
			);
			if (!item || used) {
				frappe.show_alert({
					message: used
						? __("Item row {0} is already used in another row.", [row.row_no])
						: __("There is no item row {0}.", [row.row_no]),
					indicator: "red",
				});
				return set_row(cdt, cdn, { ...empty, row_no: 0 });
			}

			set_row(cdt, cdn, {
				source_row: get_source_row(item),
				...Object.fromEntries(DETAILS.map((field) => [field, item[field]])),
				replacement_uom: item.uom,
				custom_header: item.custom_header || "",
				custom_pengerjaan: item.custom_pengerjaan || "",
			});
		},

		item_replacement(frm, cdt, cdn) {
			const item_code = locals[cdt][cdn].item_replacement;
			if (!item_code) return set_row(cdt, cdn, { replacement_name: "", description: "" });

			frappe.db.get_value("Item", item_code, ["item_name", "description"]).then(({ message }) => {
				// keburu diganti lagi sebelum jawabannya datang
				if (!message || locals[cdt]?.[cdn]?.item_replacement !== item_code) return;
				set_row(cdt, cdn, {
					replacement_name: message.item_name,
					description: message.description || "",
				});
			});
		},
	});

	["Sales Order", "Delivery Note", "Sales Invoice", "Delivery Note Manual"].forEach((doctype) => {
		frappe.ui.form.on(`${doctype} Item`, {
			items_remove: refresh_rows,
			items_move: refresh_rows,
			qty: refresh_rows,
			uom: refresh_rows,
		});
	});

	// tabelnya keisi waktu dokumen dibikin dari Sales Order; tombol ini buat yang dibikin sebelum
	// Item Replacement di Sales Order-nya diisi / diubah
	["Delivery Note", "Sales Invoice"].forEach((doctype) => {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				if (frm.doc.docstatus === 2 || !frm.has_perm("write")) return;
				if (!(frm.doc.items || []).some((item) => item.so_detail)) return;

				frm.add_custom_button(__("Get Item Replacement from Sales Order"), () => {
					const pull = () =>
						frappe
							.call({
								method: "vic_addon.vic.item_replacement.get_item_replacements",
								args: { doc: frm.doc },
								freeze: true,
							})
							.then(({ message }) => {
								if (!message?.length) {
									frappe.msgprint(__("The Sales Order has no Item Replacement for these items."));
									return;
								}
								frm.clear_table(TABLE);
								message.forEach((values) => frm.add_child(TABLE, values));
								frm.refresh_field(TABLE);
								frm.dirty();
							});

					(frm.doc[TABLE] || []).length
						? frappe.confirm(__("Replace the current Item Replacement table?"), pull)
						: pull();
				});
			},
		});
	});
}
