"""Isi PPN Tertunda Status di Purchase Invoice lama yang dicentang PPN Tertunda.

Field `custom_ppn_tertunda_status` baru ditambah (tampil di list view): jurnal reklas submitted ->
Reclassed, invoice DP yang udah dibalik di invoice progress/final -> Reversed, sisanya Not Reclassed.
"""

import frappe


def execute():
	from vic_addon.vic.ppn_tertunda import refresh_status

	for name in frappe.get_all(
		"Purchase Invoice", filters={"custom_ppn_tertunda": 1, "docstatus": ["<", 2]}, pluck="name"
	):
		refresh_status(name)
