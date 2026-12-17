"""Skema dropship: barang dikirim supplier langsung ke lapangan, dokumennya tetap lengkap.

ERPNext punya dropship bawaan (`delivered_by_supplier`), tapi itu justru ngecualiin item
dropship dari Purchase Receipt dan Delivery Note, dan nganggep SO udah terkirim begitu PO
disubmit. Di sini dua dokumen itu tetap harus ada, jadi dropship diperlakukan sebagai
atribut pengiriman doang - rantai dokumennya tetap standar:

	PO (alamat kirim ke customer/proyek)
	  -> Delivery Note
	       -> tepat sebelum DN disubmit, Purchase Receipt dibuat & disubmit otomatis

Barangnya lewat gudang transit dropship: masuk lewat Purchase Receipt, keluar lewat Delivery
Note di tanggal yang sama, jadi saldonya nol tapi stock ledger dan valuasinya tetap kecatat.
"""

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.utils import flt, getdate

from vic_addon.vic.item_replacement import carry_item_replacements
from vic_addon.vic.serial_no import (
	get_serial_nos_by_sales_order_item,
	set_serial_nos_on_delivery_note,
	set_serial_nos_on_receipt,
)
from vic_addon.vic.warehouse import get_default_warehouse

DROPSHIP = "Dropship"
REGULER = "Reguler"
MIXED = "Mixed"


def set_transaction_type(doc, method=None):
	"""Ringkasan tipe di header, diambil dari tipe baris itemnya."""
	types = {(item.get("custom_transaction_type") or REGULER) for item in doc.get("items") or []}

	if not types:
		return

	doc.custom_transaction_type = types.pop() if len(types) == 1 else MIXED


def clear_delivered_by_supplier(doc, method=None):
	"""Hook `validate` Sales Order: matiin skema dropship bawaan ERPNext.

	Checkbox `Delivered By Supplier` itu dropship bawaan - itemnya dikecualiin dari Delivery
	Note (`make_delivery_note` ngelewatin baris yang flag-nya nyala) dan SO dianggap terkirim
	begitu PO diterima, makanya tombol Create > Delivery Note ikut ilang kalau semua barisnya
	kecentang. Di skema kita dokumennya justru harus lengkap, jadi flag-nya dimatiin dan tipe
	pengiriman diambil dari field Transaction Type.
	"""
	rows = [item for item in doc.get("items") or [] if item.get("delivered_by_supplier")]
	if not rows:
		return

	for item in rows:
		item.delivered_by_supplier = 0

	frappe.msgprint(
		_(
			"Delivered By Supplier turned off on row {0}. Use Transaction Type {1} instead - that way the Delivery Note and Purchase Receipt still get created."
		).format(", ".join(str(item.idx) for item in rows), frappe.bold(_(DROPSHIP))),
		title=_("Dropship Uses Transaction Type"),
		indicator="orange",
	)


def stash_customer_shipping_address(doc, method=None):
	"""Hook `before_validate` dokumen pembelian: alamat customer disingkirin dulu dari validasi.

	Dropship-nya ngirim ke lapangan, jadi Shipping Address di PO/PR/PI emang harus alamat
	customer - itu yang dibaca supplier waktu ngirim barang. Tapi ERPNext maksa field itu diisi
	alamat yang kedaftar di Company (`validate_company_linked_addresses`), dan satu-satunya
	pengecualian itu dropship bawaan (`delivered_by_supplier`) yang justru kita matiin biar
	Delivery Note & Purchase Receipt tetap kebentuk.

	Jadi alamatnya dititipin sebentar di sini, terus dipasang lagi sama
	`restore_customer_shipping_address` - hook `doc_events` jalannya setelah method controller-nya,
	jadi validasi intinya keburu lewat.

	Yang disingkirin cuma alamat yang beneran punya Customer. Alamat ngawur lain (punya supplier,
	atau gak nyambung ke siapa-siapa) tetap ditolak ERPNext kayak biasa.
	"""
	doc.flags.customer_shipping_address = None

	address = doc.get("shipping_address")
	if not address or not is_customer_address(address):
		return

	doc.flags.customer_shipping_address = address
	doc.shipping_address = None


def restore_customer_shipping_address(doc, method=None):
	"""Hook `validate` dokumen pembelian: alamat customer dipasang lagi habis validasi inti."""
	from frappe.contacts.doctype.address.address import get_address_display

	address = doc.flags.customer_shipping_address
	if not address:
		return

	doc.shipping_address = address
	doc.shipping_address_display = get_address_display(address)


def is_customer_address(address):
	return bool(
		frappe.db.exists(
			"Dynamic Link",
			{"parent": address, "parenttype": "Address", "link_doctype": "Customer"},
		)
	)


def set_purchase_order_on_items(doc, method=None):
	"""Hook `validate` Delivery Note: baris dropship nyimpen nomor PO-nya.

	Barang dropship dikirim supplier langsung ke lapangan, jadi pas ngecek DN orang butuh tau
	PO mana yang jadi sumbernya - dan sebaliknya, dari PO harus kelihatan DN mana yang udah
	jalan (lihat Connections di PO). Field `purchase_order` di Delivery Note Item itu field
	bawaan yang emang buat ini, cuma di skema kita gak keisi sendiri karena dropship bawaan
	ERPNext-nya dimatiin.
	"""
	for item in doc.get("items") or []:
		if item.get("custom_transaction_type") != DROPSHIP or not item.get("so_detail"):
			continue

		purchase_order_item = get_purchase_order_item(item.so_detail)
		if not purchase_order_item:
			continue

		item.purchase_order = purchase_order_item.parent
		item.purchase_order_item = purchase_order_item.name


def get_purchase_order_item(sales_order_item):
	"""Baris PO aktif buat baris Sales Order ini - yang udah disubmit diutamain."""
	rows = frappe.get_all(
		"Purchase Order Item",
		filters={"sales_order_item": sales_order_item, "docstatus": ["<", 2]},
		fields=["name", "parent"],
		order_by="docstatus desc, creation desc",
		limit=1,
	)

	return rows[0] if rows else None


def set_dropship_warehouse_on_items(doc, method=None):
	"""Item dropship keluar/masuk lewat gudang transit dropship."""
	warehouse = None

	for item in doc.get("items") or []:
		if item.get("custom_transaction_type") != DROPSHIP:
			continue

		warehouse = warehouse or get_dropship_warehouse(doc.company)
		item.warehouse = warehouse


def get_dropship_warehouse(company):
	"""Gudang transit dropship. Diambil dari Company, dibuatin kalau belum ada."""
	warehouse = frappe.db.get_value("Company", company, "custom_dropship_warehouse")
	if warehouse:
		return warehouse

	abbreviation = frappe.db.get_value("Company", company, "abbr")
	warehouse = f"Dropship - {abbreviation}"

	if not frappe.db.exists("Warehouse", warehouse):
		parent = f"All Warehouses - {abbreviation}"
		frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": "Dropship",
				"company": company,
				"parent_warehouse": parent if frappe.db.exists("Warehouse", parent) else None,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)

	frappe.db.set_value("Company", company, "custom_dropship_warehouse", warehouse)

	return warehouse


def get_own_warehouse(item_code, company, warehouse=None):
	"""Gudang sendiri buat barang yang gak dropship.

	Baris SO / PO sering keisi gudang dropship (barangnya direncanain dikirim supplier). Begitu
	barangnya ternyata masuk gudang dulu, gudang itu gak berlaku lagi - diganti gudang default item /
	Stock Settings (Gudang Utama). Gudang lain yang dipilih user dibiarin.
	"""
	if warehouse and warehouse != get_dropship_warehouse(company):
		return warehouse

	return get_default_warehouse(item_code, company) or warehouse


def as_document(target_doc):
	"""Dokumen tujuan mapper: dari form datangnya JSON, dan boleh belum disimpan."""
	if isinstance(target_doc, str):
		target_doc = frappe.parse_json(target_doc)
	return frappe.get_doc(target_doc) if isinstance(target_doc, dict) else target_doc


def set_own_warehouse(doc, rows):
	"""Baris `rows` jadi Reguler dan pakai gudang sendiri."""
	for item in rows:
		item.custom_transaction_type = REGULER
		item.warehouse = get_own_warehouse(item.item_code, doc.company, item.warehouse)

	if doc.get("set_warehouse") == get_dropship_warehouse(doc.company):
		doc.set_warehouse = None
	set_transaction_type(doc)


def get_received_stock(sales_order_items, company):
	"""Barang tiap baris Sales Order yang masih ada di gudang: `{baris SO: {gudang: qty stok}}`.

	Diterima di Purchase Receipt (baris PR nyimpen baris SO-nya di `sales_order_item`), dikurangin
	yang diretur ke supplier dan yang udah dikirim dari gudang itu (`so_detail` di Delivery Note).
	Urut dari yang diterima duluan. PR dropship gak diitung - barangnya udah keluar lagi. Gudang yang
	isinya udah habis tetap ada dengan qty 0.
	"""
	if not sales_order_items:
		return {}

	pr = frappe.qb.DocType("Purchase Receipt")
	item = frappe.qb.DocType("Purchase Receipt Item")
	received = (
		frappe.qb.from_(item)
		.join(pr)
		.on(pr.name == item.parent)
		.select(item.name, item.sales_order_item, item.warehouse, item.stock_qty)
		.where(
			(pr.docstatus == 1)
			& (pr.is_return == 0)
			& (item.sales_order_item.isin(sales_order_items))
			& (item.warehouse.isnotnull())
			& (item.warehouse != get_dropship_warehouse(company))
		)
		.orderby(pr.posting_date)
		.orderby(pr.creation)
		.orderby(item.idx)
	).run(as_dict=True)

	# dihitung dari dokumen returnya, bukan `returned_qty` di baris PR: kolom itu gak keupdate kalau
	# returnya dibikin & disubmit lewat kode tanpa dimuat ulang (status_updater dipasang di __init__)
	returned = {}
	if received:
		for row in frappe.get_all(
			"Purchase Receipt Item",
			filters={"purchase_receipt_item": ["in", [row.name for row in received]], "docstatus": 1},
			fields=["purchase_receipt_item", "stock_qty"],
		):
			returned[row.purchase_receipt_item] = returned.get(row.purchase_receipt_item, 0) + abs(flt(row.stock_qty))

	stock = {}
	for row in received:
		warehouses = stock.setdefault(row.sales_order_item, {})
		warehouses[row.warehouse] = (
			warehouses.get(row.warehouse, 0) + flt(row.stock_qty) - returned.get(row.name, 0)
		)

	# retur DN qty-nya minus, jadi dijumlah langsung udah bersih
	delivered = frappe.get_all(
		"Delivery Note Item",
		filters={"so_detail": ["in", sales_order_items], "docstatus": 1},
		fields=["so_detail", "warehouse", "stock_qty"],
	)
	for row in delivered:
		if row.warehouse in stock.get(row.so_detail, {}):
			stock[row.so_detail][row.warehouse] -= flt(row.stock_qty)

	return {
		key: {warehouse: max(qty, 0) for warehouse, qty in warehouses.items()}
		for key, warehouses in stock.items()
	}


def split_by_received_warehouse(item, warehouses):
	"""Bagi qty satu baris DN ke gudang tempat barangnya diterima: `[(gudang, qty)]`.

	Total qty-nya gak berubah. Qty yang lebih dari isi gudang (barangnya belum dateng semua) ikut
	gudang terakhir yang kepakai, biar user yang nyesuain.
	"""
	factor = flt(item.conversion_factor) or 1
	precision = item.precision("qty")
	left = flt(item.qty, precision)
	parts = []
	for warehouse, stock_qty in warehouses.items():
		qty = flt(min(left, stock_qty / factor), precision)
		if qty <= 0:
			continue
		parts.append([warehouse, qty])
		warehouses[warehouse] = stock_qty - qty * factor
		left = flt(left - qty, precision)

	if not parts:
		return [[list(warehouses)[-1], flt(item.qty, precision)]]
	parts[-1][1] = flt(parts[-1][1] + left, precision)
	return parts


def apply_received_warehouses(delivery_note, rows):
	"""Gudang tiap baris DN diisi dari Purchase Receipt-nya; barang yang diterima di beberapa gudang
	barisnya dipecah per gudang."""
	stock = get_received_stock([item.so_detail for item in rows if item.so_detail], delivery_note.company)
	items, added = [], []
	for item in delivery_note.items:
		items.append(item)
		if not any(item is row for row in rows):
			continue
		added.append(item)
		if not stock.get(item.so_detail):
			continue

		parts = split_by_received_warehouse(item, stock[item.so_detail])
		item.warehouse, item.qty = parts[0]
		for warehouse, qty in parts[1:]:
			extra = frappe.copy_doc(item)
			extra.warehouse, extra.qty = warehouse, qty
			items.append(extra)
			added.append(extra)

	if len(items) != len(delivery_note.items):
		for idx, item in enumerate(items, start=1):
			item.idx = idx
		delivery_note.items = items
		delivery_note.run_method("calculate_taxes_and_totals")

	return added


@frappe.whitelist()
def make_delivery_note_from_sales_order(source_name, target_doc=None, kwargs=None):
	"""Pengganti `make_delivery_note` bawaan (Create > Delivery Note di Sales Order, dan Get Items From
	> Sales Order di Delivery Note): barangnya dari gudang sendiri, bukan gudang dropship.

	Gudangnya per baris ngikut Purchase Receipt barang itu (dicocokin lewat `so_detail`). Belum ada PR -> gudang baris SO, dan kalau itu
	gudang dropship / kosong -> gudang default. Yang dikirim supplier langsung jalurnya lewat PO
	(`build_delivery_note`). Baris yang udah ada di DN gak disentuh.
	"""
	from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note as make_dn

	target_doc = as_document(target_doc)
	existing = list(target_doc.get("items") or []) if target_doc else []
	delivery_note = make_dn(source_name, target_doc, kwargs)
	if not delivery_note:
		return delivery_note

	added = [item for item in delivery_note.items if not any(item is old for old in existing)]
	added = apply_received_warehouses(delivery_note, added)
	set_own_warehouse(delivery_note, added)
	# barisnya bisa kepecah per gudang, jadi Item Replacement disamain lagi
	carry_item_replacements(delivery_note)

	return delivery_note


@frappe.whitelist()
def make_purchase_receipt_from_purchase_order(source_name, target_doc=None, args=None):
	"""Pengganti `make_purchase_receipt` bawaan (PO yang semua barisnya Reguler, dan Get Items From >
	Purchase Order di Purchase Receipt): barang masuk gudang sendiri, bukan gudang dropship."""
	from erpnext.buying.doctype.purchase_order.purchase_order import (
		make_purchase_receipt as make_receipt,
	)

	target_doc = as_document(target_doc)
	existing = list(target_doc.get("items") or []) if target_doc else []
	receipt = make_receipt(source_name, target_doc, args)
	set_own_warehouse(
		receipt, [item for item in receipt.items if not any(item is old for old in existing)]
	)

	return receipt


def get_pending_qty(purchase_order_item, reserved=0):
	"""Sisa qty baris PO yang belum jadi apa-apa - dipakai jadi isian awal di dua modal.

	`received_qty` di baris PO udah nyakup dua jalur sekaligus: porsi yang masuk gudang lewat
	Purchase Receipt biasa, dan porsi dropship yang penerimaannya kebentuk otomatis waktu
	Delivery Note-nya disubmit. Yang belum kecatat di situ cuma DN yang masih draft, jadi itu
	yang dikurangin terpisah lewat `reserved`.
	"""
	return max(flt(purchase_order_item.qty) - flt(purchase_order_item.received_qty) - flt(reserved), 0)


@frappe.whitelist()
def get_items_for_delivery_note(purchase_order):
	"""Baris PO yang bisa dikirim langsung ke lapangan - isi tabel di modal Delivery Note.

	Semua baris yang nyambung ke Sales Order ikut, apa pun tipenya: DN yang dibikin dari PO selalu
	keluar dari gudang dropship. Berapa yang dikirim ke customer dan berapa yang masuk gudang itu
	keputusan user, diisi di modalnya. Baris tanpa Sales Order (beli buat stok) gak ikut - gak ada
	customer yang dituju.
	"""
	doc = frappe.get_doc("Purchase Order", purchase_order)
	doc.check_permission("read")

	reserved = get_draft_delivery_qty(doc)
	rows = []

	for item in doc.items:
		if not item.sales_order_item:
			continue

		pending = get_pending_qty(item, reserved.get(item.sales_order_item))
		if pending <= 0:
			continue

		rows.append(
			{
				"purchase_order_item": item.name,
				"sales_order": item.sales_order,
				"sales_order_item": item.sales_order_item,
				"item_code": item.item_code,
				"item_name": item.item_name,
				"uom": item.uom,
				"transaction_type": item.custom_transaction_type or REGULER,
				"order_qty": flt(item.qty),
				"qty": pending,
			}
		)

	return rows


@frappe.whitelist()
def get_items_for_purchase_receipt(purchase_order):
	"""Baris PO yang barangnya masuk gudang sendiri - isi tabel di modal Purchase Receipt.

	Semua baris yang belum diterima ikut, apa pun tipenya: yang dikirim supplier langsung tinggal gak
	dicentang (penerimaannya dibikin otomatis waktu Delivery Note dari PO disubmit).
	"""
	doc = frappe.get_doc("Purchase Order", purchase_order)
	doc.check_permission("read")

	reserved = get_draft_delivery_qty(doc)
	rows = []

	for item in doc.items:
		pending = get_pending_qty(item, reserved.get(item.sales_order_item))
		if pending <= 0:
			continue

		rows.append(
			{
				"purchase_order_item": item.name,
				"item_code": item.item_code,
				"item_name": item.item_name,
				"uom": item.uom,
				"warehouse": get_own_warehouse(item.item_code, doc.company, item.warehouse),
				"transaction_type": item.custom_transaction_type,
				"order_qty": flt(item.qty),
				"qty": pending,
			}
		)

	return rows


def get_draft_delivery_qty(purchase_order):
	"""Qty dropship yang udah nyangkut di Delivery Note **draft**, per baris Sales Order.

	Baris DN dari gudang sendiri (Reguler) gak diitung - barangnya udah kecatat di `received_qty`.

	Yang udah disubmit sengaja gak diitung di sini: penerimaan dropship-nya kebentuk otomatis
	waktu DN disubmit, jadi qty-nya udah kecatat di `received_qty` baris PO. Kalau diitung dua
	kali, sisanya jadi kurang.
	"""
	sales_order_items = [item.sales_order_item for item in purchase_order.items if item.sales_order_item]
	if not sales_order_items:
		return {}

	rows = frappe.get_all(
		"Delivery Note Item",
		filters={
			"so_detail": ["in", sales_order_items],
			"docstatus": 0,
			"custom_transaction_type": DROPSHIP,
		},
		fields=["so_detail", "qty"],
	)

	reserved = {}
	for row in rows:
		reserved[row.so_detail] = reserved.get(row.so_detail, 0) + flt(row.qty)

	return reserved


@frappe.whitelist()
def make_delivery_note(source_name, selected_items=None, target_doc=None):
	"""Bikin Delivery Note dari satu Purchase Order (tombol Create > Delivery Note di PO).

	Tanpa pilihan dari modal, semua baris PO yang belum terkirim ikut dengan sisa qty-nya. Isinya
	dirakit `build_delivery_note`, sama kayak tarik banyak PO dari form Delivery Note.
	"""
	purchase_order = frappe.get_doc("Purchase Order", source_name)
	purchase_order.check_permission("read")

	qty_by_row = get_selected_qty(selected_items) or {
		row["purchase_order_item"]: row["qty"] for row in get_items_for_delivery_note(source_name)
	}
	if not qty_by_row:
		frappe.throw(
			_("No item left to deliver in this Purchase Order."), title=_("Nothing to Deliver")
		)

	return build_delivery_note(qty_by_row, target_doc)


@frappe.whitelist()
def search_dropship_purchase_orders(customer=None, txt=None):
	"""Pilihan PO di dialog *Get Items From > Purchase Order (Dropship)* di Delivery Note.

	PO submitted yang masih punya baris (tipe apa aja) belum diterima penuh. Kalau customer DN-nya
	udah keisi, cuma PO buat Sales Order customer itu.
	"""
	po = frappe.qb.DocType("Purchase Order")
	item = frappe.qb.DocType("Purchase Order Item")
	so = frappe.qb.DocType("Sales Order")

	query = (
		frappe.qb.from_(po)
		.join(item)
		.on(item.parent == po.name)
		.join(so)
		.on(so.name == item.sales_order)
		.select(po.name, po.supplier, po.transaction_date, so.customer)
		.distinct()
		.where(
			(po.docstatus == 1)
			& (po.status.notin(["Closed", "Completed", "On Hold"]))
			& (item.qty > item.received_qty)
		)
		.orderby(po.transaction_date, order=Order.desc)
		.limit(50)
	)
	if customer:
		query = query.where(so.customer == customer)
	if txt:
		query = query.where(po.name.like(f"%{txt}%") | po.supplier.like(f"%{txt}%"))

	return [
		{
			"value": row.name,
			"description": f"{row.supplier} · {row.customer} · {frappe.format(row.transaction_date, {'fieldtype': 'Date'})}",
		}
		for row in query.run(as_dict=True)
		if frappe.has_permission("Purchase Order", "read", row.name)
	]


@frappe.whitelist()
def get_items_from_purchase_orders(purchase_orders):
	"""Baris yang masih bisa dikirim dari beberapa PO sekaligus - isi tabel dialog
	tarik PO di Delivery Note. Baris yang sisanya udah nol gak ditampilin."""
	rows = []
	for name in frappe.parse_json(purchase_orders) if isinstance(purchase_orders, str) else purchase_orders or []:
		for row in get_items_for_delivery_note(name):
			if flt(row["qty"]) > 0:
				rows.append({**row, "purchase_order": name})

	return rows


@frappe.whitelist()
def make_delivery_note_from_purchase_orders(selected_items, target_doc=None):
	"""Tombol *Get Items From > Purchase Order (Dropship)* di Delivery Note: baris yang dipilih dari
	beberapa PO ditambahin ke DN yang lagi dibuka."""
	qty_by_row = get_selected_qty(selected_items)
	if not qty_by_row:
		frappe.throw(_("Select at least one item"), title=_("Nothing to Deliver"))

	return build_delivery_note(qty_by_row, target_doc)


def build_delivery_note(qty_by_row, target_doc=None):
	"""Rakit Delivery Note dari baris PO yang dipilih: `{baris PO: qty}`.

	Apa pun tipe baris PO-nya (Reguler / Mixed / Dropship), baris DN-nya jadi Dropship dan keluar
	dari gudang dropship - barangnya dikirim supplier langsung, gak lewat gudang sendiri.

	DN-nya tetap dibikin dari Sales Order (itu dokumen ke customer) - baris PO dikelompokin per SO,
	terus tiap SO dipetain berurutan ke DN yang sama. Yang dipakai cuma baris SO yang dipilih,
	qty-nya ikut isian (baris PO yang nunjuk ke baris SO yang sama dijumlah), dan barangnya keluar
	dari gudang transit dropship. Baris yang udah ada di DN dibiarin; baris SO yang udah ada di DN
	gak ditambahin dobel.

	Semua SO-nya harus buat customer & company yang sama (satu DN satu customer).
	"""
	from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note as make_dn

	rows = frappe.get_all(
		"Purchase Order Item",
		filters={"name": ["in", list(qty_by_row)], "docstatus": 1},
		fields=["name", "parent", "item_code", "sales_order", "sales_order_item"],
	)
	for purchase_order in {row.parent for row in rows}:
		frappe.has_permission("Purchase Order", "read", purchase_order, throw=True)

	if not rows:
		frappe.throw(_("No item selected."), title=_("Nothing to Deliver"))

	unlinked = sorted({row.item_code for row in rows if not row.sales_order_item})
	if unlinked:
		frappe.throw(
			_("Items {0} are not linked to any Sales Order.").format(", ".join(unlinked)),
			title=_("Sales Order Not Found"),
		)

	qty_by_sales_order_item = {}
	for row in rows:
		qty_by_sales_order_item[row.sales_order_item] = qty_by_sales_order_item.get(
			row.sales_order_item, 0
		) + flt(qty_by_row[row.name])

	sales_orders = sorted({row.sales_order for row in rows})
	parties = frappe.get_all(
		"Sales Order", filters={"name": ["in", sales_orders]}, fields=["name", "customer", "company"]
	)
	# dari form datangnya JSON (DN yang lagi dibuka, boleh belum disimpan)
	if isinstance(target_doc, str | dict):
		target_doc = frappe.get_doc(frappe.parse_json(target_doc))

	customers = {row.customer for row in parties} | ({target_doc.customer} if target_doc and target_doc.get("customer") else set())
	companies = {row.company for row in parties} | ({target_doc.company} if target_doc and target_doc.get("company") else set())
	if len(customers) > 1 or len(companies) > 1:
		frappe.throw(
			_("One Delivery Note can only cover one customer and company. The selected Purchase Orders are for {0}.").format(
				", ".join(sorted(customers | companies))
			),
			title=_("Different Customer"),
		)

	delivery_note = target_doc
	if delivery_note:
		# baris kosong bawaan form baru dibuang
		delivery_note.items = [item for item in delivery_note.items if item.item_code]
	existing_rows = {item.so_detail for item in delivery_note.items} if delivery_note else set()

	for sales_order in sales_orders:
		kept = list(delivery_note.items) if delivery_note else []
		delivery_note = make_dn(sales_order, delivery_note)
		added = [
			item
			for item in delivery_note.items
			if not any(item is old for old in kept)
			and item.so_detail in qty_by_sales_order_item
			and item.so_detail not in existing_rows
		]
		delivery_note.items = kept + added

	warehouse = get_dropship_warehouse(delivery_note.company)
	for idx, item in enumerate(delivery_note.items, start=1):
		item.idx = idx
		if item.so_detail in qty_by_sales_order_item and item.so_detail not in existing_rows:
			item.custom_transaction_type = DROPSHIP
			item.warehouse = warehouse
			item.qty = flt(qty_by_sales_order_item[item.so_detail], item.precision("qty"))

	set_transaction_type(delivery_note)
	# baris SO yang gak dipilih udah dibuang, jadi Item Replacement disamain lagi
	carry_item_replacements(delivery_note)

	return delivery_note


@frappe.whitelist()
def make_purchase_receipt(source_name, selected_items=None, target_doc=None):
	"""Bikin Purchase Receipt dari Purchase Order buat barang yang masuk gudang sendiri.

	Tipe barisnya gak ngaruh: apa pun yang diterima lewat sini masuk gudang sendiri. Yang dikirim
	supplier langsung penerimaannya kebentuk otomatis waktu Delivery Note dari PO disubmit.
	"""
	from erpnext.buying.doctype.purchase_order.purchase_order import (
		make_purchase_receipt as make_receipt,
	)

	purchase_order = frappe.get_doc("Purchase Order", source_name)
	purchase_order.check_permission("read")

	qty_by_row = get_selected_qty(selected_items)
	receipt = make_receipt(source_name, target_doc)

	items = []
	for item in receipt.items:
		source = item.purchase_order_item

		if qty_by_row and source not in qty_by_row:
			continue

		if qty_by_row:
			item.qty = flt(qty_by_row[source], item.precision("qty"))

		items.append(item)

	if not items:
		frappe.throw(
			_("Every item in this Purchase Order is either received already or delivered straight to the customer."),
			title=_("Nothing to Receive"),
		)

	receipt.items = items
	# porsi yang masuk gudang itu penerimaan biasa, bukan dropship
	set_own_warehouse(receipt, items)

	return receipt


def get_selected_qty(selected_items):
	"""Isian modal -> qty per baris PO. Baris yang qty-nya nol dianggap gak dipilih."""
	if isinstance(selected_items, str):
		selected_items = frappe.parse_json(selected_items)

	qty_by_row = {}
	for row in selected_items or []:
		row = frappe._dict(row)
		if row.purchase_order_item and flt(row.qty) > 0:
			qty_by_row[row.purchase_order_item] = flt(row.qty)

	return qty_by_row


def cancel_dropship_purchase_receipts(doc, method=None):
	"""Hook `on_cancel` Delivery Note: Purchase Receipt dropship yang dibikin waktu DN ini disubmit
	ikut dibatalin.

	DN & PR dropship saling nge-link (`custom_dropship_purchase_receipt` di DN,
	`custom_dropship_delivery_note` di PR), jadi kalau dibatalin satu-satu dua-duanya saling ngunci.
	Urutannya juga harus DN dulu: barang yang dikirim balik ke gudang transit, baru PR ngeluarin
	lagi - kebalikannya bikin stok gudang transit minus. Jalan di `on_cancel` karena Frappe baru
	ngecek link yang masih submitted *setelah* hook ini, jadi PR yang udah batal gak ngunci DN.

	PR yang udah ditagih (Purchase Invoice-nya submitted) bikin pembatalan DN ditolak - PI-nya
	dibatalin dulu. Retur DN punya jalurnya sendiri: `dropship_return.cancel_dropship_returns`.
	"""
	if doc.get("is_return"):
		return

	names = set(
		frappe.get_all(
			"Purchase Receipt",
			filters={"custom_dropship_delivery_note": doc.name, "is_return": 0, "docstatus": 1},
			pluck="name",
		)
	)
	# PR lama belum nyimpen nomor DN-nya - yang kecatat di DN tetap ikut
	if doc.get("custom_dropship_purchase_receipt"):
		names.add(doc.custom_dropship_purchase_receipt)

	cancelled = []
	for name in sorted(names):
		receipt = frappe.get_doc("Purchase Receipt", name)
		if receipt.docstatus != 1 or receipt.is_return:
			continue

		receipt.flags.ignore_permissions = True
		receipt.flags.via_dropship_delivery_note = True
		receipt.cancel()
		cancelled.append(name)

	if cancelled:
		frappe.msgprint(
			_("Dropship Purchase Receipt {0} cancelled together with this Delivery Note.").format(
				", ".join(cancelled)
			),
			title=_("Dropship Purchase Receipt"),
			indicator="orange",
			alert=True,
		)


def block_direct_cancel(doc, method=None):
	"""Hook `before_cancel` Purchase Receipt: PR dropship dibatalin lewat Delivery Note-nya.

	Dibatalin langsung, stok gudang transit minus (barangnya udah keluar lewat DN) dan link DN-nya
	ngunci - jadi user dikasih tau jalan yang bener. Yang lewat DN (`cancel_dropship_purchase_receipts`
	/ `dropship_return.cancel_dropship_returns`) ditandain flag, gak dicegat.
	"""
	delivery_note = doc.get("custom_dropship_delivery_note")
	if not delivery_note or doc.flags.via_dropship_delivery_note:
		return

	if frappe.db.get_value("Delivery Note", delivery_note, "docstatus") != 1:
		return

	frappe.throw(
		_(
			"This Purchase Receipt was created automatically by dropship Delivery Note {0}. Cancel the Delivery Note instead - this Purchase Receipt is cancelled together with it."
		).format(frappe.utils.get_link_to_form("Delivery Note", delivery_note)),
		title=_("Dropship Purchase Receipt"),
	)


def make_dropship_purchase_receipt(doc, method=None):
	"""Hook `before_submit` Delivery Note: terima barangnya dulu baru dikirim.

	Barang dropship gak pernah mampir ke gudang fisik, tapi stoknya harus ada sebelum DN
	disubmit. Jadi Purchase Receipt atas PO-nya dibuat & disubmit otomatis di tanggal yang
	sama dengan DN.

	Serial number-nya ikut lewat sini juga: nomor yang diketik user di Delivery Note dioper ke
	Purchase Receipt (barangnya masuk dengan nomor dari supplier), dan kalau user gak ngisi,
	nomor hasil generate Purchase Receipt ditarik balik ke Delivery Note. Lihat `serial_no.py`.
	"""
	# retur DN dropship dibalikin lewat retur PR/PI setelah submit - lihat dropship_return.py
	# yang dilihat tipe per baris, bukan header: DN campur (Mixed) tetap dibikinin PR buat baris dropship-nya
	if doc.get("is_return") or doc.custom_dropship_purchase_receipt:
		return

	quantity_by_sales_order_item = {
		item.so_detail: flt(item.qty)
		for item in doc.items
		if item.custom_transaction_type == DROPSHIP and item.so_detail
	}
	if not quantity_by_sales_order_item:
		return

	if getdate(doc.posting_date) > getdate():
		frappe.throw(
			_(
				"Posting Date {0} is in the future. Purchase Receipt for a dropship delivery cannot be dated in the future, so set the Delivery Note date to today or earlier."
			).format(frappe.format(doc.posting_date, {"fieldtype": "Date"})),
			title=_("Dropship Purchase Receipt"),
		)

	validate_purchase_order_exists(doc, quantity_by_sales_order_item)

	serial_nos = get_serial_nos_by_sales_order_item(doc)

	purchase_receipts = []
	allocation = allocate_receipt_qty(quantity_by_sales_order_item)
	for purchase_order in get_purchase_orders_to_receive(allocation):
		receipt = create_purchase_receipt(doc, purchase_order, allocation, serial_nos)
		if receipt:
			purchase_receipts.append(receipt.name)
			set_serial_nos_on_delivery_note(doc, receipt)

	if not purchase_receipts:
		return

	doc.custom_dropship_purchase_receipt = purchase_receipts[0]
	frappe.msgprint(
		_("Purchase Receipt {0} created automatically for this dropship delivery.").format(
			", ".join(purchase_receipts)
		),
		title=_("Dropship Purchase Receipt"),
		indicator="green",
		alert=True,
	)


def validate_purchase_order_exists(delivery_note, quantity_by_sales_order_item):
	"""Item dropship harus udah punya Purchase Order sebelum Delivery Note-nya disubmit.

	Purchase Receipt dropship dibikin di atas PO. Tanpa PO gak ada yang bisa diterima, dan
	kegagalannya baru kelihatan jauh di belakang - waktu ERPNext nyari Serial No yang harusnya
	kebentuk dari Purchase Receipt itu. Jadi dicegat di sini biar pesannya nunjuk ke penyebabnya.
	"""
	ordered = frappe.get_all(
		"Purchase Order Item",
		filters={"sales_order_item": ["in", list(quantity_by_sales_order_item)], "docstatus": ["<", 2]},
		fields=["sales_order_item"],
	)
	ordered_rows = {row.sales_order_item for row in ordered}

	missing = [
		item
		for item in delivery_note.items
		if item.custom_transaction_type == DROPSHIP
		and item.so_detail
		and item.so_detail not in ordered_rows
	]
	if not missing:
		return

	frappe.throw(
		_(
			"Row {0}: item {1} has no Purchase Order yet. Dropship items are received through a Purchase Receipt created from the Purchase Order, so create and submit the Purchase Order from Sales Order {2} first (Create > Purchase Order (per Supplier))."
		).format(
			", ".join(f"#{item.idx}" for item in missing),
			", ".join(sorted({item.item_code for item in missing})),
			missing[0].against_sales_order or "",
		),
		title=_("Purchase Order Not Found"),
	)


def allocate_receipt_qty(quantity_by_sales_order_item):
	"""Qty yang diterima per baris PO: `{nama baris PO: qty}`.

	Qty DN dibagi berurutan ke baris PO (yang lebih dulu dibikin duluan) sebatas sisa yang belum
	diterima - satu baris SO bisa punya beberapa PO kalau pesannya dipecah. Kalau DN lebih banyak
	dari total sisa PO (supplier ngirim lebih), kelebihannya ditaruh di baris PO terakhir yang masih
	bisa diterima; ERPNext yang nentuin boleh atau enggak lewat *Over Delivery/Receipt Allowance*
	di Stock Settings.
	"""
	rows = frappe.get_all(
		"Purchase Order Item",
		filters={"sales_order_item": ["in", list(quantity_by_sales_order_item)], "docstatus": 1},
		fields=["name", "parent", "sales_order_item", "qty", "received_qty"],
		order_by="creation asc, idx asc",
	)

	remaining = dict(quantity_by_sales_order_item)
	allocation = {}
	last_open_row = {}

	for row in rows:
		pending = max(flt(row.qty) - flt(row.received_qty), 0)
		if pending <= 0:
			continue
		last_open_row[row.sales_order_item] = row.name

		need = remaining.get(row.sales_order_item, 0)
		if need <= 0:
			continue
		take = min(pending, need)
		allocation[row.name] = take
		remaining[row.sales_order_item] = need - take

	for sales_order_item, left in remaining.items():
		if left > 0.0001 and sales_order_item in last_open_row:
			row_name = last_open_row[sales_order_item]
			allocation[row_name] = allocation.get(row_name, 0) + left

	return allocation


def get_purchase_orders_to_receive(allocation):
	"""Purchase Order yang kebagian qty buat DN ini."""
	if not allocation:
		return []
	return sorted(
		set(frappe.get_all("Purchase Order Item", filters={"name": ["in", list(allocation)]}, pluck="parent"))
	)


def create_purchase_receipt(delivery_note, purchase_order, allocation, serial_nos_by_sales_order_item=None):
	from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

	receipt = make_purchase_receipt(purchase_order)
	receipt.posting_date = delivery_note.posting_date
	receipt.posting_time = delivery_note.posting_time
	receipt.set_posting_time = 1

	warehouse = get_dropship_warehouse(delivery_note.company)
	items = []

	for item in receipt.items:
		received_qty = allocation.get(item.purchase_order_item)
		if not received_qty:
			continue

		# terima sebanyak bagian DN yang jatuh ke baris PO ini (lihat allocate_receipt_qty)
		item.qty = flt(received_qty, item.precision("qty"))
		item.received_qty = item.qty
		item.warehouse = warehouse
		item.custom_transaction_type = DROPSHIP
		items.append(item)

	if not items:
		return None

	receipt.items = items
	# nomor DN-nya dicatat, biar retur DN nanti tau PR mana yang dibalikin (lihat dropship_return.py)
	receipt.custom_dropship_delivery_note = delivery_note.name
	set_transaction_type(receipt)
	set_serial_nos_on_receipt(receipt, serial_nos_by_sales_order_item or {})
	receipt.insert(ignore_permissions=True)
	receipt.submit()

	return receipt
