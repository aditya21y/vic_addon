// PO bisa campur: sebagian barang dikirim supplier langsung ke lapangan (Dropship), sebagian
// masuk gudang sendiri (Reguler), dan baris Mixed dipecah dua-duanya. Karena itu dua dokumen
// turunannya dibikin lewat modal - user yang nentuin baris mana dan berapa qty-nya.
//
// Delivery Note  -> barang yang dikirim ke customer (Purchase Receipt-nya nyusul otomatis waktu
//                   DN disubmit, masuk gudang transit dropship - lihat vic_addon/vic/dropship.py)
// Purchase Receipt -> porsi yang masuk gudang sendiri

const DROPSHIP_TYPES = ["Dropship", "Mixed"];

// Order To & Delivered To (isian kotak di print format) keisi otomatis tiap alamatnya dipilih,
// terus bebas diedit. Yang didengerin field Details-nya, bukan link alamatnya: ganti supplier
// ngisi Supplier Address Details langsung tanpa lewat event `supplier_address`.
frappe.ui.form.on("Purchase Order", {
	address_display(frm) {
		frm.set_value("custom_order_to", address_to_text(frm.doc.address_display));
	},
	shipping_address_display(frm) {
		frm.set_value("custom_delivered_to", address_to_text(frm.doc.shipping_address_display));
	},
});

// Address Details itu HTML (`Jl. ...<br>Jakarta<br>`) - field-nya Small Text, jadi tiap <br>
// dijadiin baris baru dan tag lainnya dibuang.
function address_to_text(html) {
	const text = frappe.utils.html2text((html || "").replace(/<br\s*\/?>/gi, "\n"));
	return text
		.split("\n")
		.map((line) => line.trim())
		.filter(Boolean)
		.join("\n");
}

// Advance Invoice (Payment Request) dari PO gak dipakai lagi - DP ke supplier pakai Invoice DP
// (Purchase Invoice, centang Is DP Invoice). Tombolnya dipasang controller ERPNext
// (`cscript.refresh`) sesudah handler `frappe.ui.form.on`, jadi dicopotnya di `custom_refresh`.
cur_frm.cscript.custom_refresh = function () {
	this.frm.remove_custom_button(__("Payment Request"), __("Create"));
};

frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;

		const items = frm.doc.items || [];
		const has_delivery = items.some((item) => DROPSHIP_TYPES.includes(item.custom_transaction_type));
		if (!has_delivery) return;

		// tombol bawaan narik semua baris termasuk yang dropship - barang yang gak pernah mampir
		// ke gudang jadi kecatat diterima
		frm.remove_custom_button(__("Purchase Receipt"), __("Create"));

		frm.add_custom_button(
			__("Delivery Note"),
			() =>
				open_items_dialog(frm, {
					title: __("Create Delivery Note"),
					fetch: "vic_addon.vic.dropship.get_items_for_delivery_note",
					make: "vic_addon.vic.dropship.make_delivery_note",
					empty: __("Every Dropship item in this Purchase Order is already delivered."),
					extra_columns: [
						{
							fieldtype: "Data",
							fieldname: "transaction_type",
							label: __("Type"),
							read_only: 1,
							in_list_view: 1,
							columns: 1,
						},
					],
				}),
			__("Create")
		);

		if (items.some((item) => item.custom_transaction_type !== "Dropship")) {
			frm.add_custom_button(
				__("Purchase Receipt"),
				() =>
					open_items_dialog(frm, {
						title: __("Create Purchase Receipt"),
						fetch: "vic_addon.vic.dropship.get_items_for_purchase_receipt",
						make: "vic_addon.vic.dropship.make_purchase_receipt",
						empty: __("Every item in this Purchase Order is already received."),
						extra_columns: [
							{
								fieldtype: "Link",
								fieldname: "warehouse",
								label: __("Warehouse"),
								options: "Warehouse",
								read_only: 1,
								in_list_view: 1,
								columns: 2,
							},
						],
					}),
				__("Create")
			);
		}
	},
});

// Satu modal dipakai bareng dua tombol: isinya sama-sama "baris mana, berapa qty".
function open_items_dialog(frm, options) {
	frappe.call({
		method: options.fetch,
		args: { purchase_order: frm.doc.name },
		freeze: true,
		callback({ message }) {
			const rows = message || [];

			if (!rows.length) {
				frappe.msgprint({
					title: __("Nothing to Create"),
					indicator: "orange",
					message: options.empty,
				});
				return;
			}

			show_items_dialog(frm, rows, options);
		},
	});
}

function show_items_dialog(frm, rows, options) {
	const dialog = new frappe.ui.Dialog({
		title: options.title,
		size: "large",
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
					{
						fieldtype: "Data",
						fieldname: "purchase_order_item",
						label: __("Row"),
						hidden: 1,
					},
					{
						fieldtype: "Link",
						fieldname: "item_code",
						label: __("Item"),
						options: "Item",
						read_only: 1,
						in_list_view: 1,
						columns: 3,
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
						fieldtype: "Float",
						fieldname: "qty",
						label: __("Qty"),
						// baris Mixed dipecah di sini: sebagian dikirim ke customer,
						// sisanya diterima ke gudang lewat tombol satunya
						in_list_view: 1,
						columns: 1,
						reqd: 1,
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
					...(options.extra_columns || []),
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

			const empty = selected.filter((row) => !flt(row.qty));
			if (empty.length) {
				frappe.msgprint({
					title: __("Qty Required"),
					indicator: "orange",
					message: __("Fill the Qty for: {0}", [
						empty.map((row) => row.item_code).join(", "),
					]),
				});
				return;
			}

			dialog.hide();
			open_target_doc(frm, selected, options);
		},
	});

	dialog.show();
	// semua baris dicentang duluan, tinggal user yang ngurangin
	dialog.wrapper.find(".grid-heading-row .grid-row-check").click();
}

function open_target_doc(frm, selected, options) {
	frappe.call({
		method: options.make,
		args: {
			source_name: frm.doc.name,
			selected_items: selected.map((row) => ({
				purchase_order_item: row.purchase_order_item,
				qty: row.qty,
			})),
		},
		freeze: true,
		callback({ message }) {
			if (!message) return;

			frappe.model.sync(message);
			frappe.set_route("Form", message.doctype, message.name);
		},
	});
}

// Invoice retensi pembelian: PO yang barangnya udah ketagih semua gak bisa bikin Purchase Invoice
// lewat tombol bawaan, jadi dibikin dari tombol ini - muncul kalau masih ada retensi yang ditahan
// di invoice progress tapi belum ditagih. Lihat vic_addon/vic/retention.py.
frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;

		frappe.call({
			method: "vic_addon.vic.retention.get_unbilled_retention",
			args: { purchase_order: frm.doc.name },
			callback({ message }) {
				if (!flt(message)) return;
				frm.add_custom_button(
					__("Retention Invoice"),
					() =>
						frappe.model.open_mapped_doc({
							method: "vic_addon.vic.retention.make_purchase_retention_invoice",
							frm: frm,
						}),
					__("Create")
				);
			},
		});
	},
});

// Get Items From > Sales Order (per Customer): satu PO dari beberapa Sales Order customer yang sama.
// User pilih customer -> daftar SO customer itu yang masih ada barang belum di-PO buat supplier ini ->
// centang -> barisnya masuk ke tabel (lihat vic/sales_order.py `get_items_from_sales_orders`).
frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 0) return;
		frm.add_custom_button(__("Sales Order (per Customer)"), () => open_sales_orders_dialog(frm), __("Get Items From"));
	},
});

function open_sales_orders_dialog(frm) {
	if (!frm.doc.supplier) {
		frappe.msgprint(__("Select the Supplier first."));
		return;
	}

	const dialog = new frappe.ui.Dialog({
		title: __("Get Items from Sales Orders"),
		size: "large",
		fields: [
			{
				fieldname: "customer",
				fieldtype: "Link",
				options: "Customer",
				label: __("Customer"),
				reqd: 1,
				default: frm.doc.customer,
				onchange: () => load_sales_orders(frm, dialog),
			},
			{ fieldname: "orders", fieldtype: "HTML" },
		],
		primary_action_label: __("Get Items"),
		primary_action() {
			const sales_orders = dialog.fields_dict.orders.$wrapper
				.find("input.vic-so:checked")
				.map((_, el) => el.value)
				.get();
			if (!sales_orders.length) {
				frappe.msgprint(__("Select at least one Sales Order."));
				return;
			}
			frappe.call({
				method: "vic_addon.vic.sales_order.get_items_from_sales_orders",
				args: { purchase_order: frm.doc, sales_orders, customer: dialog.get_value("customer") },
				freeze: true,
				callback({ message }) {
					if (!message) return;
					apply_mapped_purchase_order(frm, message);
					dialog.hide();
				},
			});
		},
	});
	dialog.show();
	load_sales_orders(frm, dialog);
}

function load_sales_orders(frm, dialog) {
	const wrapper = dialog.fields_dict.orders.$wrapper;
	const customer = dialog.get_value("customer");
	if (!customer) {
		wrapper.html(`<p class="text-muted">${__("Select a Customer to see its Sales Orders.")}</p>`);
		return;
	}
	wrapper.html(`<p class="text-muted">${__("Loading...")}</p>`);
	frappe
		.xcall("vic_addon.vic.sales_order.get_sales_orders_for_customer", {
			company: frm.doc.company,
			customer,
			supplier: frm.doc.supplier,
			exclude_rows: (frm.doc.items || []).map((row) => row.sales_order_item).filter(Boolean),
		})
		.then((rows) => {
			if (!rows.length) {
				wrapper.html(`<p class="text-muted">${__("No Sales Order of this customer has items left to order.")}</p>`);
				return;
			}
			const esc = frappe.utils.escape_html;
			const body = rows
				.map(
					(row) => `<tr>
						<td><input type="checkbox" class="vic-so" value="${esc(row.sales_order)}" ${row.items ? "" : "disabled"}></td>
						<td>${esc(row.sales_order)}</td>
						<td>${frappe.datetime.str_to_user(row.transaction_date)}</td>
						<td>${esc(row.po_no || "")}</td>
						<td>${esc(row.project || "")}</td>
						<td class="text-right">${row.items}</td>
						<td class="text-right">${row.other_supplier_items || ""}</td>
					</tr>`
				)
				.join("");
			wrapper.html(`
				<p class="text-muted">${__("Only items for supplier {0} (or without a supplier) are added.", [esc(frm.doc.supplier)])}</p>
				<table class="table table-bordered table-sm">
					<thead><tr>
						<th><input type="checkbox" class="vic-so-all"></th>
						<th>${__("Sales Order")}</th><th>${__("Date")}</th><th>${__("Customer's PO")}</th>
						<th>${__("Project")}</th><th class="text-right">${__("Items to Order")}</th>
						<th class="text-right">${__("Other Supplier")}</th>
					</tr></thead>
					<tbody>${body}</tbody>
				</table>`);
			wrapper.find(".vic-so-all").on("change", (e) => {
				wrapper.find("input.vic-so:not(:disabled)").prop("checked", e.target.checked);
			});
		});
}

// hasil server (dokumen PO) dimasukin ke form: baris diganti semua (baris lama ikut dibalikin
// server), header yang diisi server (customer dropship, alamat kirim, project) ikut dipasang
function apply_mapped_purchase_order(frm, doc) {
	const skip = ["name", "parent", "parenttype", "parentfield", "idx", "doctype", "__islocal", "__unsaved", "docstatus"];
	frm.clear_table("items");
	(doc.items || []).forEach((row) => {
		const values = {};
		Object.keys(row).forEach((key) => {
			if (!skip.includes(key) && row[key] !== null && row[key] !== undefined) values[key] = row[key];
		});
		frm.add_child("items", values);
	});
	[
		"customer",
		"customer_name",
		"customer_contact_person",
		"customer_contact_display",
		"shipping_address",
		"shipping_address_display",
		"project",
		"schedule_date",
		"custom_transaction_type",
	].forEach((field) => {
		if (doc[field] && doc[field] !== frm.doc[field]) frm.doc[field] = doc[field];
	});
	frm.refresh_fields();
	frm.dirty();
	frm.cscript.calculate_taxes_and_totals && frm.cscript.calculate_taxes_and_totals();
	frappe.show_alert({ message: __("Items added from Sales Orders"), indicator: "green" });
}
