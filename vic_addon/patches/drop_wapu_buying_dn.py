"""Buang checkbox Show VAT for WAPU di Delivery Note, Purchase Order, dan Purchase Receipt.

VAT WAPU di kertas cuma dipakai alur penjualan (Quotation, Sales Order, Sales Invoice) - di DO & alur
pembelian gak kepakai. Fixtures cuma nambah/ngubah, jadi custom field-nya dihapus lewat patch (langsung,
tanpa antrean Redis; kolom DB lama dibiarin).
"""

import frappe

DOCTYPES = ("Delivery Note", "Purchase Order", "Purchase Receipt")
FIELDNAME = "custom_show_vat_for_wapu"


def execute():
	for doctype in DOCTYPES:
		frappe.db.delete("Custom Field", {"name": f"{doctype}-{FIELDNAME}"})
		frappe.db.delete("Property Setter", {"doc_type": doctype, "field_name": FIELDNAME})
		frappe.clear_cache(doctype=doctype)
