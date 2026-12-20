"""Delivery Note Manual: surat jalan per pengiriman dari satu Delivery Note.

Delivery Note asli dipakai buat BAST (satu dokumen buat semua barangnya), sementara barangnya bisa
dikirim beberapa kali. Tiap pengiriman dicetak dari dokumen ini. Cuma buat print: gak ada stok,
jurnal, atau status yang kesentuh, makanya gak perlu submit.

- Nomor: nomor Delivery Note + urutan dibikinnya - `VDO-11260001-1`, `VDO-11260001-2`, dst.
- Delivery Note-nya boleh masih draft. Selama draft, baris yang udah masuk DN Manual gak bisa dihapus,
  diganti itemnya, atau dikurangin di bawah qty DN Manual-nya (`validate_delivery_note`).
- Qty yang udah masuk satu DN Manual gak bisa ditarik lagi ke DN Manual lain. DN Manual dihapus ->
  qty-nya bisa ditarik lagi.
- Create > Delivery Note Manual di DN buka dialog: pilih baris + qty yang dikirim (default sisanya).
- Item Replacement baris yang dipilih ikut kesalin dari Delivery Note ke tabel Item Replacement di sini,
  qty-nya ngikut qty DN Manual. Print-nya baca tabel ini (DN Manual lama yang belum punya tabelnya
  tetap baca dari Delivery Note).

Nama field-nya sengaja sama kayak Delivery Note (termasuk yang `custom_`), biar isinya kesalin
sendiri lewat mapper dan template print Delivery Order dipakai bareng.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cint, flt, nowdate

from vic_addon.vic.item_replacement import (
	COPIED_FIELDS,
	TABLE as REPLACEMENT_TABLE,
	get_replacements_by_item,
	set_details as set_replacement_details,
	validate_item_replacements,
)
from vic_addon.vic.serial_no import get_serial_nos, split_serial_nos

DOCTYPE = "Delivery Note Manual"


class DeliveryNoteManual(Document):
	def autoname(self):
		lock_delivery_note(self.delivery_note)
		self.sequence = get_next_sequence(self.delivery_note)
		self.name = f"{self.delivery_note}-{self.sequence}"

	def validate(self):
		# dikunci dulu: dua user yang nyimpen barengan gak bisa narik sisa qty yang sama
		lock_delivery_note(self.delivery_note)
		delivery_note = get_delivery_note(self.delivery_note)
		self.set_details(delivery_note)
		self.validate_items(delivery_note)
		# nomor baris / qty Item Replacement disamain lagi sama baris itemnya
		validate_item_replacements(self)

	def set_details(self, delivery_note):
		for field in ("company", "customer", "customer_name", "project"):
			self.set(field, delivery_note.get(field))

	def validate_items(self, delivery_note):
		rows = {row.name: row for row in delivery_note.items}
		used_qty, used_serial_nos = get_used(self.delivery_note, exclude=self.name)
		requested, seen_serial_nos = {}, set()

		for item in self.items:
			source = rows.get(item.dn_detail)
			if not source:
				frappe.throw(
					_("Row #{0}: item {1} is not from Delivery Note {2}.").format(
						item.idx, item.item_code, self.delivery_note
					)
				)
			item.item_code, item.item_name, item.uom = source.item_code, source.item_name, source.uom

			if flt(item.qty) <= 0:
				frappe.throw(_("Row #{0}: Quantity must be more than zero.").format(item.idx))

			requested[source.name] = requested.get(source.name, 0) + flt(item.qty)
			left = flt(flt(source.qty) - used_qty.get(source.name, 0), item.precision("qty"))
			if flt(requested[source.name], item.precision("qty")) > left:
				frappe.throw(
					_(
						"Row #{0}: quantity of item {1} is {2}, but only {3} of {4} is left. The rest is already in another Delivery Note Manual."
					).format(
						item.idx,
						frappe.bold(item.item_code),
						frappe.bold(format_qty(requested[source.name])),
						frappe.bold(format_qty(left)),
						format_qty(source.qty),
					),
					title=_("Quantity Already Delivered"),
				)

			self.validate_serial_nos(item, source, used_serial_nos, seen_serial_nos)

	def validate_serial_nos(self, item, source, used_serial_nos, seen_serial_nos):
		numbers = split_serial_nos(item.serial_no)
		if not numbers:
			return

		# DN draft bisa belum punya Serial No (dropship: baru kebentuk waktu submit) - yang diketik
		# di sini diterima apa adanya
		source_serial_nos = get_serial_nos(source)
		unknown = [number for number in numbers if number not in source_serial_nos]
		if source_serial_nos and unknown:
			frappe.throw(
				_("Row #{0}: Serial No {1} is not in Delivery Note {2}.").format(
					item.idx, ", ".join(unknown), self.delivery_note
				)
			)

		taken = [n for n in numbers if n in used_serial_nos or n in seen_serial_nos]
		if taken or len(set(numbers)) != len(numbers):
			frappe.throw(
				_("Row #{0}: Serial No {1} is already used.").format(item.idx, ", ".join(taken or numbers))
			)

		if len(numbers) != cint(flt(item.qty) * (flt(source.conversion_factor) or 1)):
			frappe.throw(
				_("Row #{0}: {1} Serial No entered for {2} qty of item {3}.").format(
					item.idx, len(numbers), format_qty(item.qty), item.item_code
				),
				title=_("Serial No Count Mismatch"),
			)
		seen_serial_nos.update(numbers)


def format_qty(qty):
	return f"{flt(qty, 6):g}"


def lock_delivery_note(name):
	if not name:
		frappe.throw(_("Select the Delivery Note first."))
	frappe.db.get_value("Delivery Note", name, "name", for_update=True)


def get_delivery_note(name):
	delivery_note = frappe.get_doc("Delivery Note", name)
	if delivery_note.docstatus == 2:
		frappe.throw(_("Delivery Note {0} is cancelled.").format(name))
	if delivery_note.is_return:
		frappe.throw(_("Delivery Note {0} is a return.").format(name))
	return delivery_note


def get_next_sequence(delivery_note):
	"""Nomor urut terbesar + 1. Yang di tengah dihapus gak dipakai ulang, biar urutannya tetap."""
	manual = frappe.qb.DocType(DOCTYPE)
	rows = (
		frappe.qb.from_(manual).select(manual.sequence).where(manual.delivery_note == delivery_note).for_update()
	).run()
	return max((cint(row[0]) for row in rows), default=0) + 1


def get_used(delivery_note, exclude=None):
	"""Yang udah masuk DN Manual: `({baris DN: qty}, {serial no, ...})`."""
	manual = frappe.qb.DocType(DOCTYPE)
	item = frappe.qb.DocType("Delivery Note Manual Item")
	query = (
		frappe.qb.from_(item)
		.join(manual)
		.on(manual.name == item.parent)
		.select(item.dn_detail, item.qty, item.serial_no)
		.where((manual.delivery_note == delivery_note) & (item.parenttype == DOCTYPE))
		.for_update()
	)
	if exclude:
		query = query.where(manual.name != exclude)

	qty, serial_nos = {}, set()
	for row in query.run(as_dict=True):
		qty[row.dn_detail] = qty.get(row.dn_detail, 0) + flt(row.qty)
		serial_nos.update(split_serial_nos(row.serial_no))
	return qty, serial_nos


@frappe.whitelist()
def get_items_for_delivery_note_manual(delivery_note):
	"""Isi dialog Create > Delivery Note Manual: baris DN yang masih ada sisa qty-nya."""
	doc = get_delivery_note(delivery_note)
	doc.check_permission("read")
	used_qty, _serial_nos = get_used(delivery_note)
	replacements = get_replacements_by_item(doc)

	rows = []
	for item in doc.items:
		left = flt(flt(item.qty) - used_qty.get(item.name, 0), item.precision("qty"))
		if left <= 0:
			continue
		replacement = replacements.get(item.name)
		rows.append(
			{
				"dn_detail": item.name,
				"idx": item.idx,
				"item_code": item.item_code,
				"item_name": item.item_name,
				"dn_qty": flt(item.qty),
				"left_qty": left,
				"qty": left,
				"uom": item.uom,
				"item_replacement": replacement.item_replacement if replacement else None,
				"replacement_name": replacement.replacement_name if replacement else None,
			}
		)
	return rows


def get_selection():
	"""`{baris DN: qty}` dari dialog (lewat `open_mapped_doc` args), None = semua sisa."""
	args = frappe.flags.get("args") or {}
	items = args.get("items")
	if items is None:
		return None
	if isinstance(items, str):
		items = frappe.parse_json(items)
	return {row.get("dn_detail"): flt(row.get("qty")) for row in items or [] if row.get("dn_detail") and flt(row.get("qty")) > 0}


@frappe.whitelist()
def make_delivery_note_manual(source_name, target_doc=None):
	"""Create > Delivery Note Manual di Delivery Note: baris + qty yang dipilih di dialog (tanpa dialog:
	semua sisa barang yang belum masuk DN Manual). Item Replacement baris-baris itu ikut kesalin."""
	get_delivery_note(source_name)
	used_qty, used_serial_nos = get_used(source_name)
	selection = get_selection()
	if selection is not None and not selection:
		frappe.throw(_("Select at least one item with a quantity."), title=_("Nothing to Deliver"))

	def get_left(source):
		return flt(flt(source.qty) - used_qty.get(source.name, 0), source.precision("qty"))

	def is_selected(source):
		return get_left(source) > 0 and (selection is None or source.name in selection)

	def update_item(source, target, source_parent):
		left = get_left(source)
		target.qty = left
		if selection is not None:
			chosen = flt(selection[source.name], source.precision("qty"))
			if chosen > left:
				frappe.throw(
					_("Row #{0}: quantity of item {1} is {2}, but only {3} is left.").format(
						source.idx, frappe.bold(source.item_code), format_qty(chosen), format_qty(left)
					),
					title=_("Quantity Already Delivered"),
				)
			target.qty = chosen
		numbers = [number for number in get_serial_nos(source) if number and number not in used_serial_nos]
		count = cint(target.qty * (flt(source.conversion_factor) or 1))
		target.serial_no = "\n".join(numbers[:count]) if len(numbers) >= count else None

	def update_parent(source, target):
		target.posting_date = nowdate()
		# no_copy di Delivery Note, jadi gak ikut kesalin sendiri
		target.po_no = source.po_no

	doc = get_mapped_doc(
		"Delivery Note",
		source_name,
		{
			"Delivery Note": {"doctype": DOCTYPE, "field_map": {"name": "delivery_note"}},
			"Delivery Note Item": {
				"doctype": "Delivery Note Manual Item",
				"field_map": {"name": "dn_detail"},
				"condition": is_selected,
				"postprocess": update_item,
			},
		},
		target_doc,
		update_parent,
	)
	if not doc.items:
		frappe.throw(
			_("Every item in Delivery Note {0} is already in a Delivery Note Manual.").format(source_name),
			title=_("Nothing to Deliver"),
		)

	copy_item_replacements(doc, frappe.get_doc("Delivery Note", source_name))
	return doc


def copy_item_replacements(doc, delivery_note):
	"""Item Replacement Delivery Note -> DN Manual, cuma baris yang ikut; qty-nya ngikut DN Manual."""
	replacements = get_replacements_by_item(delivery_note)
	doc.set(REPLACEMENT_TABLE, [])
	for item in doc.items:
		source = replacements.get(item.dn_detail)
		if not source:
			continue
		row = doc.append(REPLACEMENT_TABLE, {field: source.get(field) for field in COPIED_FIELDS})
		set_replacement_details(row, item)


def validate_delivery_note(doc, method=None):
	"""Hook `validate` Delivery Note: isinya gak boleh kurang dari yang udah masuk DN Manual."""
	if doc.is_new() or doc.get("is_return"):
		return

	manual = frappe.get_all(DOCTYPE, filters={"delivery_note": doc.name}, pluck="name")
	if not manual:
		return

	lock_delivery_note(doc.name)
	rows = {row.name: row for row in doc.items}
	used = {}
	for item in frappe.get_all(
		"Delivery Note Manual Item",
		filters={"parent": ["in", manual], "parenttype": DOCTYPE},
		fields=["dn_detail", "item_code", "qty"],
	):
		used.setdefault((item.dn_detail, item.item_code), 0)
		used[(item.dn_detail, item.item_code)] += flt(item.qty)

	for (row_name, item_code), qty in used.items():
		row = rows.get(row_name)
		if row and row.item_code == item_code and flt(row.qty, 6) >= flt(qty, 6):
			continue

		frappe.throw(
			_(
				"Item {0}: {1} is already in Delivery Note Manual ({2}), so it cannot be removed, replaced, or reduced below that. Change the Delivery Note Manual first."
			).format(frappe.bold(item_code), frappe.bold(format_qty(qty)), ", ".join(sorted(manual))),
			title=_("Already in Delivery Note Manual"),
		)


def get_print_number(doc):
	"""Nomor yang dicetak: ikut *Print Original Number* di Delivery Note-nya."""
	from vic_addon.vic.print_utils import get_print_names

	if not doc.sequence:
		return doc.name
	return f"{get_print_names('Delivery Note', [doc.delivery_note])[0]}-{doc.sequence}"


def get_delivery_note_dashboard(data=None):
	"""Hook `override_doctype_dashboards`: DN Manual nongol di Connections Delivery Note."""
	data = frappe._dict(data or {})
	data.setdefault("transactions", []).append({"label": _("Delivery"), "items": [DOCTYPE]})
	return data
