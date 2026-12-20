"""Item Replacement: item pengganti yang dicetak ke customer.

Tabel **Item Replacement** di Sales Order, Delivery Note, & Sales Invoice: user ngisi nomor baris item,
terus milih item penggantinya. Cuma buat print - baris item asli, stok, harga, & jurnal gak berubah.
Baris-baris yang penggantinya sama dicetak jadi satu baris (qty & amount dijumlah).

Nomor baris bisa geser (baris dihapus / dipindah) dan di DN / SI bisa beda sama di SO (kirim sebagian,
baris dipecah per gudang). Makanya tiap baris tabel nyimpen ID baris itemnya di `source_row`:

- Sales Order: `name` baris itemnya;
- DN & SI: baris Sales Order-nya (`so_detail`), atau `name` barisnya sendiri kalau gak dari SO.

Nomor barisnya (`row_no`) dihitung ulang dari situ tiap dokumen disimpan.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

from vic_addon.vic.item_header import FIELDNAME, PENGERJAAN, get_value

DOCTYPE = "Item Replacement"
TABLE = "custom_item_replacements"

# field di baris item yang bisa nunjuk ke `source_row`. `dn_detail` & `sales_invoice_item` buat baris
# tanpa SO: SI dari DN dan dokumen retur nyimpen baris asalnya di situ. `localname` = nama sementara
# dari form, sebelum dokumennya pertama kali disimpan
SOURCE_FIELDS = ("so_detail", "dn_detail", "sales_invoice_item", "name", "localname")

# yang disalin dari tabel di Sales Order
COPIED_FIELDS = (
	"source_row",
	"item_replacement",
	"replacement_name",
	"replacement_uom",
	"description",
	FIELDNAME,
	PENGERJAAN,
)


def get_source_row(item):
	# DN Manual: barisnya nunjuk ke baris Delivery Note (`dn_detail`)
	if item.get("doctype") == "Delivery Note Manual Item":
		return item.get("dn_detail") or item.get("name")
	return item.get("so_detail") or item.get("name")


def match_rows(doc):
	"""Pasangan `[(baris Item Replacement, baris item)]`. Baris itemnya None kalau gak ketemu (udah
	dihapus, atau nomornya gak ada / udah dipakai baris lain)."""
	items = doc.get("items") or []
	by_idx = {cint(item.idx): item for item in items}
	rows = doc.get(TABLE) or []
	matched, taken = {}, set()

	def take(row, item):
		if item is None or id(item) in taken:
			return False
		matched[id(row)] = item
		taken.add(id(item))
		return True

	def points_to(row, item):
		return any(item.get(field) == row.source_row for field in SOURCE_FIELDS)

	linked = [row for row in rows if row.source_row]
	# satu baris SO bisa jadi beberapa baris DN (dipecah per gudang), jadi yang nomornya juga cocok duluan
	for row in linked:
		item = by_idx.get(cint(row.row_no))
		if item is not None and points_to(row, item):
			take(row, item)
	for row in linked:
		if id(row) not in matched:
			any(points_to(row, item) and take(row, item) for item in items)

	for row in rows:
		if id(row) in matched:
			continue
		item = by_idx.get(cint(row.row_no))
		if item is None:
			continue
		if row.source_row and not (
			# dokumen hasil Duplicate / Amend: ID barisnya baru, nomornya masih sama
			doc.is_new()
			and not item.get("so_detail")
			and not item.get("dn_detail")
			and item.item_code == row.item_code
		):
			continue
		take(row, item)

	return [(row, matched.get(id(row))) for row in rows]


def set_details(row, item):
	row.row_no = item.idx
	row.source_row = get_source_row(item)
	for field in ("item_code", "item_name", "qty", "uom"):
		row.set(field, item.get(field))

	row.replacement_uom = row.replacement_uom or item.uom
	for field in (FIELDNAME, PENGERJAAN):
		if not get_value(row, field):
			row.set(field, item.get(field))

	if row.item_replacement and not (row.replacement_name and row.description):
		name, description = frappe.get_cached_value("Item", row.item_replacement, ["item_name", "description"])
		row.replacement_name = row.replacement_name or name
		row.description = row.description or description


def set_rows(doc, rows):
	if len(rows) == len(doc.get(TABLE) or []):
		return
	doc.set(TABLE, rows)
	for idx, row in enumerate(doc.get(TABLE), start=1):
		row.idx = idx


def validate_item_replacements(doc, method=None):
	"""Hook `validate` & `before_update_after_submit`: nomor baris dicek, keterangannya diisi ulang."""
	if not doc.get(TABLE):
		return

	kept, removed = [], []
	for row, item in match_rows(doc):
		if item is not None:
			set_details(row, item)
			kept.append(row)
		elif row.source_row:
			removed.append(row)
		elif any(cint(item.idx) == cint(row.row_no) for item in doc.get("items") or []):
			frappe.throw(
				_("Item Replacement row #{0}: item row {1} is already used in another row.").format(
					row.idx, frappe.bold(row.row_no)
				),
				title=_("Duplicate Item Row"),
			)
		else:
			frappe.throw(
				_("Item Replacement row #{0}: there is no item row {1}.").format(
					row.idx, frappe.bold(cint(row.row_no))
				),
				title=_("Item Row Not Found"),
			)

	if removed:
		frappe.msgprint(
			_("Removed from Item Replacement because the item row no longer exists: {0}").format(
				", ".join(frappe.bold(row.item_code) for row in removed)
			),
			alert=True,
		)
		set_rows(doc, kept)


def set_replacements_after_mapping(doc, method=None, source_doc=None):
	"""Hook `after_mapping` DN & SI (Create > ..., Get Items From)."""
	carry_item_replacements(doc)


def carry_item_replacements(doc):
	"""Samain tabel di DN / SI sama baris itemnya: yang itemnya gak ikut dibuang, yang belum ada diambil
	dari Sales Order.

	SI dari DN yang tabelnya keisi ngikut DN itu (udah kesalin mapper), dan retur ngikut dokumen asalnya -
	dua-duanya gak nengok SO lagi.
	"""
	pairs = match_rows(doc)
	used = set()
	for row, item in pairs:
		if item is not None:
			set_details(row, item)
			used.add(id(item))
	# baris yang baru diketik user & belum disimpan (belum punya source_row) dibiarin
	set_rows(doc, [row for row, item in pairs if item is not None or not row.source_row])

	if doc.get("is_return"):
		return

	delivery_notes = {item.get("delivery_note") for item in doc.items if item.get("delivery_note")}
	filled = (
		set(
			frappe.get_all(
				DOCTYPE,
				filters={"parenttype": "Delivery Note", "parent": ["in", list(delivery_notes)]},
				pluck="parent",
			)
		)
		if delivery_notes
		else set()
	)
	append_from_sales_order(
		doc, [item for item in doc.items if id(item) not in used and item.get("delivery_note") not in filled]
	)


def append_from_sales_order(doc, items):
	replacements = get_sales_order_replacements([item.so_detail for item in items if item.get("so_detail")])
	for item in items:
		source = replacements.get(item.get("so_detail"))
		if source:
			set_details(doc.append(TABLE, {field: source.get(field) for field in COPIED_FIELDS}), item)


def get_sales_order_replacements(sales_order_items):
	if not sales_order_items:
		return {}
	rows = frappe.get_all(
		DOCTYPE,
		filters={"parenttype": "Sales Order", "source_row": ["in", list(set(sales_order_items))]},
		fields=list(COPIED_FIELDS),
	)
	return {row.source_row: row for row in rows}


@frappe.whitelist()
def get_item_replacements(doc):
	"""Tombol *Get Item Replacement from Sales Order* di DN / SI: isi tabel ulang dari Sales Order."""
	doc = frappe.get_doc(frappe.parse_json(doc))
	if doc.doctype not in ("Delivery Note", "Sales Invoice"):
		frappe.throw(_("Not allowed for {0}").format(doc.doctype))

	sales_order_items = [item.so_detail for item in doc.items if item.get("so_detail")]
	if sales_order_items:
		for sales_order in frappe.get_all(
			"Sales Order Item", filters={"name": ["in", sales_order_items]}, pluck="parent", distinct=True
		):
			frappe.has_permission("Sales Order", "read", sales_order, throw=True)

	doc.set(TABLE, [])
	append_from_sales_order(doc, doc.items)
	fields = (*COPIED_FIELDS, "row_no", "item_code", "item_name", "qty", "uom")
	return [{field: row.get(field) for field in fields} for row in doc.get(TABLE)]


# ---------------------------------------------------------------- print


def get_replacements_by_item(doc):
	"""`{nama baris item: baris Item Replacement}`."""
	return {item.name: row for row, item in match_rows(doc) if item is not None and row.item_replacement}


def get_print_items(doc, items=None, stock_only=False):
	"""Baris item yang dicetak, udah diganti item penggantinya (didaftarin sebagai jinja method).

	Baris yang Item Replacement & UOM-nya sama jadi satu baris di posisi baris pertamanya: qty & amount
	dijumlah, Header 1 / 2 & description ngikut baris pertama. UOM beda gak dijumlah - angkanya gak bakal
	ada artinya. Baris yang gak diganti dicetak apa adanya.

	`stock_only`: cuma barang Maintain Stock, dicek dari item aslinya (penggantinya sering item non-stok).
	"""
	items = list((doc.get("items") if items is None else items) or [])
	if stock_only:
		items = [item for item in items if frappe.get_cached_value("Item", item.item_code, "is_stock_item")]

	if doc.doctype == "Delivery Note Manual" and not doc.get(TABLE):
		# DN Manual lama (sebelum punya tabel Item Replacement sendiri): baca dari Delivery Note-nya
		source = frappe.get_doc("Delivery Note", doc.delivery_note) if doc.delivery_note else None
		replacements = get_replacements_by_item(source) if source else {}
		link = "dn_detail"
	else:
		replacements, link = get_replacements_by_item(doc), "name"

	if not replacements:
		return items

	printed, groups = [], {}
	for item in items:
		row = replacements.get(item.get(link))
		if not row:
			printed.append(item)
			continue

		uom = row.replacement_uom or item.uom
		merged = groups.get((row.item_replacement, uom))
		if not merged:
			merged = groups[(row.item_replacement, uom)] = frappe._dict(
				name=item.name,
				item_code=row.item_replacement,
				item_name=row.replacement_name,
				description=row.description,
				uom=uom,
				qty=0,
				amount=0,
				replaced_items=[],
			)
			merged[FIELDNAME] = row.get(FIELDNAME)
			merged[PENGERJAAN] = row.get(PENGERJAAN)
			printed.append(merged)

		merged.qty += flt(item.qty)
		merged.amount += flt(item.get("amount"))
		merged.replaced_items.append(item)

	for merged in groups.values():
		rates = {flt(item.get("rate")) for item in merged.replaced_items}
		merged.qty = flt(merged.qty, 6)
		# harga satuannya sama semua -> pakai itu; beda -> rata-rata, biar qty x rate = amount
		if len(rates) == 1:
			merged.rate = rates.pop()
		else:
			merged.rate = merged.amount / merged.qty if merged.qty else 0

	return printed
