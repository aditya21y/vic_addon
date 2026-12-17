"""Delivery Note Manual: surat jalan per pengiriman dari satu Delivery Note.

Delivery Note asli dipakai buat BAST (satu dokumen buat semua barangnya), sementara barangnya bisa
dikirim beberapa kali. Tiap pengiriman dicetak dari dokumen ini. Cuma buat print: gak ada stok,
jurnal, atau status yang kesentuh, makanya gak perlu submit.

- Nomor: nomor Delivery Note + urutan dibikinnya - `VDO-11260001-1`, `VDO-11260001-2`, dst.
- Qty yang udah masuk satu DN Manual gak bisa ditarik lagi ke DN Manual lain. DN Manual dihapus ->
  qty-nya bisa ditarik lagi.

Nama field-nya sengaja sama kayak Delivery Note (termasuk yang `custom_`), biar isinya kesalin
sendiri lewat mapper dan template print Delivery Order dipakai bareng.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cint, flt, nowdate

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

		unknown = [number for number in numbers if number not in get_serial_nos(source)]
		if unknown:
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
	if delivery_note.docstatus != 1:
		frappe.throw(_("Delivery Note {0} must be submitted.").format(name))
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
def make_delivery_note_manual(source_name, target_doc=None):
	"""Create > Delivery Note Manual di Delivery Note: isinya sisa barang yang belum masuk DN Manual."""
	get_delivery_note(source_name)
	used_qty, used_serial_nos = get_used(source_name)

	def get_left(source):
		return flt(flt(source.qty) - used_qty.get(source.name, 0), source.precision("qty"))

	def update_item(source, target, source_parent):
		target.qty = get_left(source)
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
				"condition": lambda source: get_left(source) > 0,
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

	return doc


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
