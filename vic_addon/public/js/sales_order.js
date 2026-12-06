// Bikin draft PO dari Sales Order, satu PO per supplier.
// Supplier & harga belinya diambil dari SQTN yang nempel di tiap baris item.

frappe.ui.form.on("Sales Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;

		frm.add_custom_button(
			__("Purchase Order (per Supplier)"),
			() => create_purchase_orders(frm),
			__("Create")
		);
	},
});

// Tombol bawaan Create > Purchase Order udah gak dipakai - diganti Purchase Order (per Supplier).
// Dicopot lewat `custom_refresh`, bukan handler `refresh` di atas: tombolnya dipasang controller
// ERPNext (`cscript.refresh`) yang jalannya setelah handler `frappe.ui.form.on`, sedangkan
// `custom_refresh` dipanggil Frappe sesudah controller itu.
//
// Update Items bawaan juga dicopot di sini (dipasang di dua tempat oleh ERPNext, dua-duanya sebelum
// `custom_refresh`), diganti Add Items: SO submitted cuma boleh nambah baris baru.
cur_frm.cscript.custom_refresh = function () {
	const frm = this.frm;
	frm.remove_custom_button(__("Purchase Order"), __("Create"));
	frm.remove_custom_button(__("Update Items"));

	if (frm.doc.docstatus === 1 && !["Closed", "On Hold"].includes(frm.doc.status) && frm.has_perm("write")) {
		frm.add_custom_button(__("Add Items"), () => add_sales_order_items(frm));
	}
};

// SO yang udah submit cuma boleh dapat baris baru - baris lama gak bisa diubah atau dihapus (dicek
// juga di server, lihat `add_sales_order_items` & `validate_add_only` di vic/sales_order.py). Tetap
// bisa walau SO-nya udah 100% terkirim / ditagih.
function add_sales_order_items(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Add Items to {0}", [frm.doc.name]),
		size: "extra-large",
		fields: [
			{
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Only new items can be added. Existing items in this Sales Order cannot be changed or deleted."
				)}</p>`,
			},
			{
				fieldname: "items",
				fieldtype: "Table",
				label: __("New Items"),
				in_place_edit: true,
				data: [{ delivery_date: frm.doc.delivery_date, transaction_type: "Mixed", is_additional_item: 1 }],
				fields: [
					{
						fieldtype: "Link",
						fieldname: "item_code",
						label: __("Item"),
						options: "Item",
						reqd: 1,
						in_list_view: 1,
						columns: 2,
						get_query: () => ({ filters: { is_sales_item: 1, disabled: 0 } }),
						// UOM default kayak baris SO biasa: Sales UOM item, kosong -> Stock UOM. Ditimpa
						// tiap item-nya diganti (UOM item lama belum tentu berlaku buat item baru).
						onchange() {
							const doc = this.doc;
							if (!doc || !this.value) return;

							frappe.db.get_value("Item", this.value, ["sales_uom", "stock_uom"]).then(({ message }) => {
								if (!message) return;
								const table = dialog.fields_dict.items;
								const row = (table.df.data || []).find((d) => d.name === doc.name) || doc;
								row.uom = message.sales_uom || message.stock_uom;
								table.grid.refresh();
							});
						},
					},
					{ fieldtype: "Float", fieldname: "qty", label: __("Qty"), reqd: 1, in_list_view: 1, columns: 1 },
					{ fieldtype: "Link", fieldname: "uom", label: __("UOM"), options: "UOM", in_list_view: 1, columns: 1 },
					{
						fieldtype: "Currency",
						fieldname: "rate",
						label: __("Rate"),
						options: frm.doc.currency,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Date",
						fieldname: "delivery_date",
						label: __("Delivery Date"),
						reqd: 1,
						default: frm.doc.delivery_date,
						in_list_view: 1,
						columns: 2,
					},
					{
						fieldtype: "Select",
						fieldname: "transaction_type",
						label: __("Transaction Type"),
						options: ["Reguler", "Dropship", "Mixed"],
						default: "Mixed",
						in_list_view: 1,
						columns: 1,
					},
					{
						// baris yang ditambah setelah SO submit = barang di luar pesanan awal: default
						// kecentang (gak dicetak di Invoice (VIC) & DO (Invoice)), boleh dilepas
						fieldtype: "Check",
						fieldname: "is_additional_item",
						label: __("Barang Tambahan"),
						default: 1,
						in_list_view: 1,
						columns: 1,
					},
				],
			},
		],
		primary_action_label: __("Add"),
		primary_action() {
			const rows = (dialog.get_values().items || []).filter((row) => row.item_code);
			if (!rows.length) {
				frappe.msgprint(__("Add at least one item"));
				return;
			}

			frappe.call({
				method: "vic_addon.vic.sales_order.add_sales_order_items",
				args: { sales_order: frm.doc.name, items: rows },
				freeze: true,
				freeze_message: __("Adding Items"),
				callback({ message }) {
					if (!message) return;

					dialog.hide();
					frappe.show_alert({
						message: __("{0} item(s) added to {1}", [message.length, frm.doc.name]),
						indicator: "green",
					});
					frm.reload_doc();
				},
			});
		},
	});

	dialog.show();
}

// Modal: user ngecek dulu baris mana yang mau di-PO, dari penawaran siapa, dan berapa banyak.
// Satu PO per supplier. Supplier ngikut Supplier Quotation yang dipilih; mau ganti supplier
// sendiri, kosongin dulu SQTN-nya - barang habis di supplier pertama itu kasus normal.
function create_purchase_orders(frm) {
	frappe.call({
		method: "vic_addon.vic.sales_order.get_items_for_purchase_order",
		args: { sales_order: frm.doc.name },
		freeze: true,
		callback({ message }) {
			const rows = message || [];

			if (!rows.length) {
				frappe.msgprint({
					title: __("Nothing to Order"),
					indicator: "orange",
					message: __("Every item in this Sales Order already has an active Purchase Order."),
				});
				return;
			}

			show_purchase_order_dialog(frm, rows);
		},
	});
}

function show_purchase_order_dialog(frm, rows) {
	const dialog = new frappe.ui.Dialog({
		title: __("Create Purchase Order (per Supplier)"),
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
						fieldname: "sales_order_item",
						label: __("Row"),
						hidden: 1,
					},
					{
						fieldtype: "Data",
						fieldname: "sales_order_quotation",
						label: __("Sales Order Quotation"),
						hidden: 1,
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
						fieldtype: "Float",
						fieldname: "pending_qty",
						label: __("Qty"),
						// boleh dikurangin kalau mau mesen sebagian dulu - sama aja kayak ngedit
						// qty di draft PO-nya, cuma lebih cepat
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
					{
						// default dari baris SO, boleh diganti - yang dipilih di sini yang masuk ke
						// baris PO (Delivery Note / Purchase Receipt dari PO ngikut tipe baris PO)
						fieldtype: "Select",
						fieldname: "transaction_type",
						label: __("Transaction Type"),
						options: ["Reguler", "Dropship", "Mixed"],
						reqd: 1,
						in_list_view: 1,
						columns: 1,
					},
					{
						fieldtype: "Link",
						fieldname: "supplier",
						label: __("Supplier"),
						options: "Supplier",
						in_list_view: 1,
						columns: 3,
						// supplier itu turunan penawarannya; mau isi sendiri, kosongin dulu SQTN-nya
						read_only_depends_on: "eval:doc.supplier_quotation",
					},
					{
						fieldtype: "Link",
						fieldname: "supplier_quotation",
						label: __("Supplier Quotation"),
						options: "Supplier Quotation",
						in_list_view: 1,
						columns: 2,
						// cuma penawaran yang beneran ada item baris ini
						get_query(row) {
							return {
								query: "vic_addon.vic.sales_order.supplier_quotation_query",
								filters: { item_code: row.item_code },
							};
						},
						onchange() {
							set_supplier_from_quotation(this.doc, this.grid_row);
						},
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

			const without_supplier = selected.filter((row) => !row.supplier);
			if (without_supplier.length) {
				frappe.msgprint({
					title: __("Supplier Required"),
					indicator: "orange",
					message: __("Fill the Supplier for: {0}", [
						without_supplier.map((row) => row.item_code).join(", "),
					]),
				});
				return;
			}

			const replaced = selected.filter(
				(row) => row.sales_order_quotation && row.supplier_quotation !== row.sales_order_quotation
			);

			if (replaced.length) {
				confirm_replaced_quotation(frm, dialog, selected, replaced);
				return;
			}

			dialog.hide();
			submit_purchase_orders(frm, selected);
		},
	});

	dialog.show();
	// semua baris dicentang duluan, tinggal user yang ngurangin
	dialog.wrapper.find(".grid-heading-row .grid-row-check").click();
}

// SQTN yang dipakai beda dari yang dipilih waktu penawaran ke customer disusun - itu keputusan
// yang mengubah harga beli, jadi dimintakan persetujuan dulu sebelum PO dibuat.
function confirm_replaced_quotation(frm, dialog, selected, replaced) {
	const rows = replaced
		.map(
			(row) => `<tr>
				<td>${frappe.utils.escape_html(row.item_code)}</td>
				<td>${frappe.utils.escape_html(row.sales_order_quotation)}</td>
				<td>${frappe.utils.escape_html(row.supplier_quotation || __("(none)"))}</td>
			</tr>`
		)
		.join("");

	const message = `
		<p>${__(
			"Sales Order {0} refers to a different Supplier Quotation for the following items:",
			[frm.doc.name]
		)}</p>
		<table class="table table-bordered">
			<thead>
				<tr>
					<th>${__("Item")}</th>
					<th>${__("On Sales Order")}</th>
					<th>${__("Will Be Used")}</th>
				</tr>
			</thead>
			<tbody>${rows}</tbody>
		</table>
		<p>${__(
			"The Purchase Order will be created using the Supplier Quotation selected above, so the buying rate follows that quotation. Do you wish to continue?"
		)}</p>`;

	frappe.confirm(message, () => {
		dialog.hide();
		submit_purchase_orders(frm, selected);
	});
}

// Supplier itu turunan dari penawaran yang dipakai - biar PO gak dikirim ke supplier yang beda
// dari pemilik harga yang ditarik.
function set_supplier_from_quotation(row, grid_row) {
	if (!row.supplier_quotation) {
		grid_row && grid_row.refresh();
		return;
	}

	frappe.db.get_value("Supplier Quotation", row.supplier_quotation, "supplier").then(({ message }) => {
		if (message && message.supplier) {
			row.supplier = message.supplier;
		}

		grid_row && grid_row.refresh();
	});
}

function submit_purchase_orders(frm, selected_items) {
	frappe.call({
		method: "vic_addon.vic.sales_order.make_purchase_orders",
		args: {
			sales_order: frm.doc.name,
			selected_items: selected_items.map((row) => ({
				sales_order_item: row.sales_order_item,
				supplier: row.supplier,
				supplier_quotation: row.supplier_quotation,
				qty: row.pending_qty,
				transaction_type: row.transaction_type,
			})),
		},
		freeze: true,
		freeze_message: __("Creating Purchase Orders"),
		callback({ message }) {
			if (!message || !message.length) return;

			frappe.msgprint({
				title: __("{0} draft Purchase Order created", [message.length]),
				indicator: "green",
				message: message
					.map((name) => `<a href="/app/purchase-order/${encodeURIComponent(name)}">${name}</a>`)
					.join("<br>"),
			});

			frm.reload_doc();
		},
	});
}

// Invoice retensi: SO yang barangnya udah ketagih semua gak bisa bikin Sales Invoice lewat tombol
// bawaan, jadi dibikin dari tombol ini - muncul kalau masih ada retensi yang ditahan di invoice
// progress tapi belum ditagih. Lihat vic_addon/vic/retention.py.
frappe.ui.form.on("Sales Order", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;

		frappe.call({
			method: "vic_addon.vic.retention.get_unbilled_retention",
			args: { sales_order: frm.doc.name },
			callback({ message }) {
				if (!flt(message)) return;
				frm.add_custom_button(
					__("Retention Invoice"),
					() =>
						frappe.model.open_mapped_doc({
							method: "vic_addon.vic.retention.make_retention_invoice",
							frm: frm,
						}),
					__("Create")
				);
			},
		});
	},
});

// Download / Upload tabel Items: template-nya cuma kolom yang memang diisi user, bukan 90-an kolom
// bawaan Frappe. Kolom lain (nama item, deskripsi, conversion factor, harga price list, warehouse, ...)
// diisi server kayak Item Code dipilih manual (`get_uploaded_item_details` di vic/sales_order.py).
// Rate / Description kosong -> dari master item; Delivery Date kosong -> Delivery Date SO. File hasil download
// template lama (semua kolom) tetap bisa di-upload.
const VIC_SO_UPLOAD_FIELDS = [
	"item_code",
	"description",
	"custom_header",
	"custom_pengerjaan",
	"qty",
	"uom",
	"rate",
	"delivery_date",
	"custom_transaction_type",
	"custom_is_additional_item",
];
const VIC_BULK_EDIT_HEADER_ROWS = 7; // sama dengan template bawaan Frappe

frappe.ui.form.on("Sales Order", {
	refresh(frm) {
		const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
		if (!grid) return;
		const $wrapper = $(grid.wrapper);
		$wrapper.find(".grid-download").off("click").on("click", () => {
			vic_download_items(frm);
			return false;
		});
		$wrapper.find(".grid-upload").off("click").on("click", () => {
			vic_upload_items(frm);
			return false;
		});
	},
});

function vic_download_items(frm) {
	const fields = VIC_SO_UPLOAD_FIELDS.map((f) => frappe.meta.get_docfield("Sales Order Item", f, frm.doc.name)).filter(Boolean);
	const data = [
		[__("Bulk Edit {0}", [__("Items")])],
		fields.map((df) => __(df.label)),
		fields.map((df) => df.fieldname),
		fields.map((df) => {
			let description = df.description || "";
			if (df.fieldtype === "Date") description = frappe.boot.sysdefaults.date_format;
			if (df.fieldtype === "Check") description = "1 / 0";
			if (df.fieldtype === "Select") description = (df.options || "").split("\n").filter(Boolean).join(" / ");
			return description;
		}),
		[__("The CSV format is case sensitive")],
		[__("Do not edit headers which are preset in the template")],
		["------"],
	];
	(frm.doc.items || []).forEach((d) => {
		data.push(
			fields.map((df) => {
				const value = d[df.fieldname];
				if (df.fieldtype === "Date" && value) return frappe.datetime.str_to_user(value);
				if (["Text Editor", "Small Text", "Text"].includes(df.fieldtype) && value) return strip_html(value).trim();
				return value === undefined || value === null ? "" : value;
			})
		);
	});
	frappe.tools.downloadify(data, null, __("Items"));
}

function vic_upload_items(frm) {
	if (frm.doc.docstatus !== 0) return;

	new frappe.ui.FileUploader({
		as_dataurl: true,
		allow_multiple: false,
		restrictions: { allowed_file_types: [".csv"] },
		on_success(file) {
			const data = frappe.utils.csv_to_array(frappe.utils.get_decoded_string(file.dataurl));
			if (data.length - VIC_BULK_EDIT_HEADER_ROWS > 5000) {
				frappe.throw(__("Cannot import table with more than 5000 rows."));
			}
			const fieldnames = data[2] || [];
			const rows = [];
			data.slice(VIC_BULK_EDIT_HEADER_ROWS).forEach((row) => {
				if (!row.some((v) => v)) return;
				const d = {};
				row.forEach((value, i) => {
					// Excel sering nyisain spasi di depan/belakang (" PANEL-X ") -> Item Code gak ketemu
					if (typeof value === "string") value = value.trim();
					const df = frappe.meta.get_docfield("Sales Order Item", (fieldnames[i] || "").trim());
					if (!df || value === "" || value === null || value === undefined) return;
					d[df.fieldname] = vic_parse_upload_value(df, value);
				});
				if (!d.delivery_date && frm.doc.delivery_date) d.delivery_date = frm.doc.delivery_date;
				rows.push(d);
			});

			const doc = Object.assign({}, frm.doc);
			delete doc.items;
			frappe.call({
				method: "vic_addon.vic.sales_order.get_uploaded_item_details",
				args: { doc, items: rows },
				freeze: true,
				freeze_message: __("Fetching item details..."),
				callback(r) {
					if (!r.message) return;
					frm.clear_table("items");
					r.message.forEach((values) => {
						const row = frm.add_child("items");
						// kolom kosong dibiarin pakai default baris baru (mis. Transaction Type = Mixed)
						Object.entries(values).forEach(([k, v]) => {
							if (v !== null && v !== undefined) row[k] = v;
						});
					});
					frm.refresh_field("items");
					frm.cscript.calculate_taxes_and_totals && frm.cscript.calculate_taxes_and_totals();
					frm.dirty();
					frappe.show_alert({ message: __("{0} rows uploaded", [r.message.length]), indicator: "green" });
				},
			});
		},
	});
}

function vic_parse_upload_value(df, value) {
	if (df.fieldtype === "Date") return frappe.datetime.user_to_str(value);
	if (["Int", "Check"].includes(df.fieldtype)) return cint(value);
	if (["Float", "Currency", "Percent"].includes(df.fieldtype)) return flt(value);
	return value;
}

// Sebelum save: baris yang Item Name / Description / UOM / Conversion Factor-nya masih kosong (mis.
// hasil upload CSV) diisi dari master Item. Harus di sini, bukan cuma di server - Frappe ngecek field
// wajib di browser dulu sebelum dokumennya dikirim. Server juga ngisi (fill_missing_item_fields).
frappe.ui.form.on("Sales Order", {
	validate(frm) {
		// spasi di depan/belakang Item Code (copas dari Excel) bikin item-nya gak ketemu
		(frm.doc.items || []).forEach((d) => {
			if (typeof d.item_code === "string" && d.item_code !== d.item_code.trim()) {
				d.item_code = d.item_code.trim();
			}
		});
		const rows = (frm.doc.items || []).filter(
			(d) => d.item_code && (!d.item_name || !d.description || !d.uom || !flt(d.conversion_factor))
		);
		if (!rows.length) return;

		return frappe
			.call({
				method: "vic_addon.vic.sales_order.get_missing_item_fields",
				args: {
					rows: rows.map((d) => ({
						name: d.name,
						item_code: d.item_code,
						item_name: d.item_name,
						description: d.description,
						uom: d.uom,
						conversion_factor: d.conversion_factor,
					})),
				},
			})
			.then((r) => {
				const missing = r.message || {};
				if (missing.__not_found) {
					frappe.validated = false;
					frappe.msgprint({
						title: __("Item Code not found"),
						indicator: "red",
						message:
							__("These Item Codes do not exist in Item master. Create the Item or fix the code:") +
							"<br>" +
							missing.__not_found.map((c) => `<b>${frappe.utils.escape_html(c)}</b>`).join("<br>"),
					});
				}
				rows.forEach((d) => {
					const values = missing[d.name];
					if (!values) return;
					Object.assign(d, values);
					d.stock_qty = flt(d.qty) * flt(d.conversion_factor);
				});
				frm.refresh_field("items");
			});
	},
});
