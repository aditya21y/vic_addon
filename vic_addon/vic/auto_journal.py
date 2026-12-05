"""Link ke Journal Entry yang dibikin otomatis sama sistem, biar dari dokumen sumbernya kelihatan
jurnal apa aja yang kebentuk (gak "ujug-ujug" muncul di GL).

Jurnal otomatis yang ada:

| Jurnal | Dibikin dari | Penanda di Journal Entry |
| --- | --- | --- |
| Reverse Journal DP | invoice progress/final SI/PI yang narik DP (dp_item_invoice.py) | `custom_dp_invoice_type` + `custom_dp_invoice` |
| Reklas PPN Tertunda | tombol di Purchase Invoice (ppn_tertunda.py) | `custom_ppn_tertunda_invoice` |
| Reklas PPN DP | Payment Entry DP dari Advance Invoice (dp_ppn.py) | `custom_dp_ppn_payment_entry` |
| Potong DP Opening | Purchase Invoice / Sales Invoice yang centang Potong DP Opening (opening_dp.py) | `custom_opening_dp_invoice` (PI) / `custom_opening_dp_sales_invoice` (SI) |

Ditampilin sebagai indikator dashboard yang bisa diklik (`public/js/auto_journal.js`).
"""

import frappe
from frappe import _


@frappe.whitelist()
def get_auto_journals(doctype, name):
	"""[{label, journal, amount, draft}] jurnal otomatis yang nyangkut ke dokumen ini."""
	if doctype not in ("Sales Invoice", "Purchase Invoice", "Payment Entry"):
		return []

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")

	rows = []

	def add(label, filters, include_draft=False):
		filters = dict(filters, docstatus=["<", 2] if include_draft else 1)
		for je in frappe.get_all(
			"Journal Entry", filters=filters, fields=["name", "docstatus", "total_debit"], order_by="creation asc"
		):
			rows.append(
				{"label": label, "journal": je.name, "amount": je.total_debit, "draft": je.docstatus == 0}
			)

	if doctype in ("Sales Invoice", "Purchase Invoice"):
		# invoice progress/final: DP yang dibalik di invoice ini
		add(_("DP Reversed"), {"custom_dp_invoice_type": doctype, "custom_dp_invoice": name})

		# invoice DP: dibalik di invoice progress/final mana
		if doc.get("custom_is_dp"):
			from vic_addon.vic.dp_item_invoice import get_progress_invoices_using

			for invoice in get_progress_invoices_using(doctype, name):
				add(
					_("DP Reversed in {0}").format(invoice),
					{"custom_dp_invoice_type": doctype, "custom_dp_invoice": invoice},
				)

	if doctype == "Purchase Invoice":
		add(_("PPN Tertunda Reclass"), {"custom_ppn_tertunda_invoice": name}, include_draft=True)
		add(_("DP Opening"), {"custom_opening_dp_invoice": name})

	if doctype == "Sales Invoice":
		add(_("DP Opening"), {"custom_opening_dp_sales_invoice": name})

	if doctype == "Payment Entry":
		add(_("PPN DP Reclass"), {"custom_dp_ppn_payment_entry": name})

	return rows
