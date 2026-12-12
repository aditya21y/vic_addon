"""Payment Terms Template di Sales Order / Purchase Order bisa diganti setelah submit.

Syaratnya belum ada invoice dari order itu: Sales Invoice (termasuk Invoice DP) buat SO, Purchase
Invoice buat PO - draft maupun submitted. Kalau udah ada, invoice-nya harus di-cancel (atau draft-nya
dihapus) dulu, karena jatuh tempo invoice diambil dari payment terms order-nya.

Payment Schedule dibikin ulang di server dari template baru. Tabelnya gak bisa diedit manual setelah
submit - cuma ikut berubah lewat ganti template.

Field-nya dibuka lewat property setter `allow_on_submit` (payment_terms_template + payment_schedule).
"""

import frappe
from frappe import _
from frappe.utils import flt, get_link_to_form, getdate

# order -> invoice yang nyambung ke order itu: (doctype yang dicek, field link ke order, doctype invoice)
LINKED_INVOICES = {
	"Sales Order": (
		("Sales Invoice Item", "sales_order", "Sales Invoice"),
		("Sales Invoice", "custom_dp_order", "Sales Invoice"),  # Invoice DP (skema Item DP)
	),
	"Purchase Order": (("Purchase Invoice Item", "purchase_order", "Purchase Invoice"),),
}


def update_payment_terms_after_submit(doc, method=None):
	"""Hook `before_update_after_submit` Sales Order & Purchase Order."""
	before = doc.get_doc_before_save()
	if not before:
		return

	if (doc.payment_terms_template or "") == (before.payment_terms_template or ""):
		if schedule_signature(doc) != schedule_signature(before):
			frappe.throw(
				_("Payment Schedule can only be changed after submission by changing the Payment Terms Template.")
			)
		return

	invoices = get_linked_invoices(doc)
	if invoices:
		frappe.throw(
			_("Payment Terms cannot be changed because invoices already exist for {0}. Cancel or delete these invoices first:")
			.format(doc.name)
			+ "<br>"
			+ "<br>".join(get_link_to_form(dt, name) for dt, name in invoices),
			title=_("Invoice Exists"),
		)

	# jadwal baru dari template baru (yang dikirim form diabaikan, dihitung ulang di server)
	doc.payment_schedule = []
	doc.set_payment_schedule()
	doc.add_comment(
		"Info",
		_("Payment Terms Template changed from {0} to {1}").format(
			before.payment_terms_template or "-", doc.payment_terms_template or "-"
		),
	)


def get_linked_invoices(doc):
	"""Invoice (draft / submitted) dari order ini: [(doctype, name)]."""
	found = []
	for table, link_field, invoice_doctype in LINKED_INVOICES.get(doc.doctype, ()):
		if not frappe.get_meta(table).has_field(link_field):
			continue
		if table == invoice_doctype:
			names = frappe.get_all(table, {link_field: doc.name, "docstatus": ("<", 2)}, pluck="name")
		else:
			names = frappe.get_all(
				table, {link_field: doc.name, "docstatus": ("<", 2)}, pluck="parent", distinct=True
			)
		found += [(invoice_doctype, name) for name in names if (invoice_doctype, name) not in found]
	return found


def schedule_signature(doc):
	return [
		(
			row.get("payment_term") or "",
			str(getdate(row.due_date)) if row.get("due_date") else "",
			flt(row.get("invoice_portion"), 6),
			flt(row.get("payment_amount"), 2),
		)
		for row in doc.get("payment_schedule") or []
	]
