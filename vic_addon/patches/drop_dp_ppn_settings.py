"""Buang setting PPN Uang Muka (DP) di Company: Enable PPN DP Pembelian / Penjualan + akun penampungnya.

Alur Advance Invoice (Payment Request) udah gak dipakai - DP pakai Invoice DP (Item DP) - jadi PPN-nya
gak dialihin ke akun penampung lagi. Fixtures cuma nambah/ngubah, jadi custom field-nya dihapus lewat
patch. Kolom & jurnal lama gak disentuh; Payment Entry yang barisnya udah terlanjur dialihin tetap
dipindahin saldonya waktu submit (vic/dp_ppn.py).
"""

import frappe

FIELDS = (
	"Company-custom_dp_ppn_section",
	"Company-custom_enable_purchase_dp_ppn",
	"Company-custom_purchase_dp_ppn_account",
	"Company-custom_dp_ppn_column",
	"Company-custom_enable_sales_dp_ppn",
	"Company-custom_sales_dp_ppn_account",
)


def execute():
	# hapus langsung (bukan delete_doc): gak perlu antrean Redis, dan kolom DB-nya emang dibiarin
	for name in FIELDS:
		frappe.db.delete("Custom Field", {"name": name})
		frappe.db.delete("Property Setter", {"doc_type": "Company", "field_name": name.split("-", 1)[1]})

	frappe.clear_cache(doctype="Company")
