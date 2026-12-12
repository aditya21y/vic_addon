"""Buang checkbox Show VAT for WAPU di Sales Order.

VAT WAPU di kertas sekarang cuma di Quotation & Sales Invoice (SI bisa isi nominal PPN manual).
Fixtures cuma nambah/ngubah, jadi custom field-nya dihapus lewat patch (kolom DB lama dibiarin).
"""

import frappe

FIELDNAME = "custom_show_vat_for_wapu"


def execute():
	frappe.db.delete("Custom Field", {"name": f"Sales Order-{FIELDNAME}"})
	frappe.db.delete("Property Setter", {"doc_type": "Sales Order", "field_name": FIELDNAME})
	frappe.clear_cache(doctype="Sales Order")
