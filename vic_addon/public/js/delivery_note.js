// Delivered To (isian kotak di print format Delivery Order) keisi otomatis tiap Shipping Address
// dipilih, terus bebas diedit - sama kayak Delivered To di Purchase Order. Yang didengerin field
// alamat lengkapnya (`shipping_address`), bukan link-nya: ganti customer ngisi alamatnya langsung
// tanpa lewat event `shipping_address_name`.
//
// Aturannya ngikut print format: alamat kirim cuma dipakai kalau beda dari alamat customer. Kalau
// sama, field-nya dikosongin biar kotaknya jatuh ke nama project / customer.
frappe.ui.form.on("Delivery Note", {
	shipping_address(frm) {
		const differs =
			frm.doc.shipping_address_name && frm.doc.shipping_address_name !== frm.doc.customer_address;

		frm.set_value("custom_delivered_to", differs ? address_to_text(frm.doc.shipping_address) : "");
	},
});

// Alamat lengkap itu HTML (`Jl. ...<br>Jakarta<br>`) - field-nya Small Text, jadi tiap <br>
// dijadiin baris baru dan tag lainnya dibuang. Sama kayak di purchase_order.js.
function address_to_text(html) {
	const text = frappe.utils.html2text((html || "").replace(/<br\s*\/?>/gi, "\n"));
	return text
		.split("\n")
		.map((line) => line.trim())
		.filter(Boolean)
		.join("\n");
}

// DN dropship & PR-nya saling nge-link. Dialog "Cancel All" bawaan Frappe bakal ngebatalin PR-nya
// duluan - gagal (stok gudang transit minus, DN masih nge-link). PR/PI dropship dibatalin server
// sesudah DN-nya (vic/dropship.py, vic/dropship_return.py), jadi gak usah ditawarin di dialog.
frappe.ui.form.on("Delivery Note", {
	refresh(frm) {
		if (!frm.doc.custom_dropship_purchase_receipt) return;

		frm.ignore_doctypes_on_cancel_all = [
			...new Set([...(frm.ignore_doctypes_on_cancel_all || []), "Purchase Receipt", "Purchase Invoice"]),
		];
	},
});

// DN Manual: surat jalan per pengiriman (cuma buat print), isinya sisa barang yang belum masuk DN
// Manual lain - lihat vic/doctype/delivery_note_manual.
frappe.ui.form.on("Delivery Note", {
	refresh(frm) {
		// DN draft juga boleh, asal udah kesimpan (nomornya dipakai buat nomor DN Manual)
		if (frm.is_new() || frm.doc.docstatus === 2 || frm.doc.is_return) return;
		if (!frappe.model.can_create("Delivery Note Manual")) return;

		frm.add_custom_button(__("Delivery Note Manual"), () => select_delivery_note_manual_items(frm), __("Create"));
	},
});

// Pilih baris + qty yang dikirim di pengiriman ini (default: sisa qty semua baris). Item Replacement
// baris yang dipilih ikut kebawa ke DN Manual, qty-nya ngikut qty yang diisi di sini.
const DN_MANUAL = "vic_addon.vic.doctype.delivery_note_manual.delivery_note_manual";

function select_delivery_note_manual_items(frm) {
	frappe.call({
		method: `${DN_MANUAL}.get_items_for_delivery_note_manual`,
		args: { delivery_note: frm.doc.name },
		freeze: true,
		callback({ message }) {
			const rows = message || [];
			if (!rows.length) {
				frappe.msgprint({
					title: __("Nothing to Deliver"),
					indicator: "orange",
					message: __("Every item in this Delivery Note is already in a Delivery Note Manual."),
				});
				return;
			}
			open_delivery_note_manual_dialog(frm, rows);
		},
	});
}

function open_delivery_note_manual_dialog(frm, rows) {
	const dialog = new frappe.ui.Dialog({
		title: __("Create Delivery Note Manual"),
		size: "extra-large",
		fields: [
			{
				fieldname: "items",
				fieldtype: "Table",
				label: __("Items"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: false,
				data: rows,
				fields: [
					{ fieldtype: "Data", fieldname: "dn_detail", label: __("Row"), hidden: 1 },
					{ fieldtype: "Int", fieldname: "idx", label: __("No."), read_only: 1, in_list_view: 1, columns: 1 },
					{
						fieldtype: "Link",
						fieldname: "item_code",
						label: __("Item"),
						options: "Item",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Data",
						fieldname: "replacement_name",
						label: __("Item Replacement"),
						read_only: 1,
						in_list_view: 1,
						columns: 3,
					},
					{ fieldtype: "Float", fieldname: "dn_qty", label: __("DN Qty"), read_only: 1, in_list_view: 1, columns: 1 },
					{ fieldtype: "Float", fieldname: "left_qty", label: __("Left"), read_only: 1, in_list_view: 1, columns: 1 },
					{ fieldtype: "Float", fieldname: "qty", label: __("Qty"), reqd: 1, in_list_view: 1, columns: 1 },
					{
						fieldtype: "Link",
						fieldname: "uom",
						label: __("UOM"),
						options: "UOM",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
				],
			},
		],
		primary_action_label: __("Create"),
		primary_action() {
			const selected = dialog.fields_dict.items.grid.get_selected_children();
			if (!selected.length) {
				frappe.msgprint(__("Select at least one item"));
				return;
			}
			const invalid = selected.filter((row) => !flt(row.qty) || flt(row.qty) > flt(row.left_qty));
			if (invalid.length) {
				frappe.msgprint({
					title: __("Check the Qty"),
					indicator: "orange",
					message: __("Qty must be more than 0 and not more than what is left: {0}", [
						invalid.map((row) => `#${row.idx} ${row.item_code}`).join(", "),
					]),
				});
				return;
			}

			dialog.hide();
			frappe.model.open_mapped_doc({
				method: `${DN_MANUAL}.make_delivery_note_manual`,
				frm: frm,
				args: { items: selected.map((row) => ({ dn_detail: row.dn_detail, qty: row.qty })) },
			});
		},
	});

	dialog.show();
	// semua baris dicentang duluan, tinggal user yang ngurangin
	dialog.wrapper.find(".grid-heading-row .grid-row-check").click();
}

// Tarik barang dari beberapa PO sekaligus (semua tipe, keluarnya dari gudang dropship). Dua langkah: pilih PO-nya,
// terus pilih baris + qty yang dikirim. Barisnya ditambahin ke DN yang lagi dibuka - dirakit di
// server (`build_delivery_note` di vic/dropship.py) lewat Sales Order masing-masing.
frappe.ui.form.on("Delivery Note", {
	refresh(frm) {
		if (frm.doc.docstatus !== 0 || frm.doc.is_return) return;

		frm.add_custom_button(
			__("Purchase Order (Dropship)"),
			() => select_dropship_purchase_orders(frm),
			__("Get Items From")
		);
	},
});

function select_dropship_purchase_orders(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Select Purchase Orders"),
		fields: [
			{
				fieldtype: "MultiSelectList",
				fieldname: "purchase_orders",
				label: __("Purchase Orders"),
				reqd: 1,
				get_data(txt) {
					return frappe.xcall("vic_addon.vic.dropship.search_dropship_purchase_orders", {
						customer: frm.doc.customer || null,
						txt: txt || null,
					});
				},
			},
			{
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Only submitted Purchase Orders with items that are not fully delivered yet{0}.",
					[frm.doc.customer ? __(" for {0}", [frappe.utils.escape_html(frm.doc.customer)]) : ""]
				)}</p>`,
			},
		],
		primary_action_label: __("Next"),
		primary_action({ purchase_orders }) {
			frappe.call({
				method: "vic_addon.vic.dropship.get_items_from_purchase_orders",
				args: { purchase_orders },
				freeze: true,
				callback({ message }) {
					const rows = message || [];
					if (!rows.length) {
						frappe.msgprint({
							title: __("Nothing to Deliver"),
							indicator: "orange",
							message: __("Every item in these Purchase Orders is already delivered."),
						});
						return;
					}

					dialog.hide();
					select_dropship_items(frm, rows);
				},
			});
		},
	});

	dialog.show();
}

function select_dropship_items(frm, rows) {
	const dialog = new frappe.ui.Dialog({
		title: __("Get Items from Purchase Orders"),
		size: "extra-large",
		fields: [
			{
				fieldname: "items",
				fieldtype: "Table",
				label: __("Items"),
				cannot_add_rows: true,
				cannot_delete_rows: true,
				in_place_edit: false,
				data: rows,
				fields: [
					{ fieldtype: "Data", fieldname: "purchase_order_item", label: __("Row"), hidden: 1 },
					{
						fieldtype: "Link",
						fieldname: "purchase_order",
						label: __("Purchase Order"),
						options: "Purchase Order",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Link",
						fieldname: "sales_order",
						label: __("Sales Order"),
						options: "Sales Order",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Link",
						fieldname: "item_code",
						label: __("Item"),
						options: "Item",
						read_only: 1,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Data",
						fieldname: "transaction_type",
						label: __("Type"),
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldtype: "Float",
						fieldname: "order_qty",
						label: __("Order Qty"),
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						// baris Mixed dipecah di sini: sebagian dikirim ke customer, sisanya diterima ke
						// gudang lewat Create > Purchase Receipt di PO-nya
						fieldtype: "Float",
						fieldname: "qty",
						label: __("Qty"),
						reqd: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldtype: "Link",
						fieldname: "uom",
						label: __("UOM"),
						options: "UOM",
						read_only: 1,
						in_list_view: 1,
						columns: 1,
					},
				],
			},
		],
		primary_action_label: __("Get Items"),
		primary_action() {
			const selected = dialog.fields_dict.items.grid.get_selected_children();
			if (!selected.length) {
				frappe.msgprint(__("Select at least one item"));
				return;
			}

			const empty = selected.filter((row) => !flt(row.qty));
			if (empty.length) {
				frappe.msgprint({
					title: __("Qty Required"),
					indicator: "orange",
					message: __("Fill the Qty for: {0}", [empty.map((row) => row.item_code).join(", ")]),
				});
				return;
			}

			frappe.call({
				method: "vic_addon.vic.dropship.make_delivery_note_from_purchase_orders",
				args: {
					selected_items: selected.map((row) => ({
						purchase_order_item: row.purchase_order_item,
						qty: row.qty,
					})),
					target_doc: frm.doc,
				},
				freeze: true,
				callback({ message }) {
					if (!message) return;

					dialog.hide();
					frappe.model.sync(message);
					frm.dirty();
					frm.refresh();
				},
			});
		},
	});

	dialog.show();
	// semua baris dicentang duluan, tinggal user yang ngurangin
	dialog.wrapper.find(".grid-heading-row .grid-row-check").click();
}
