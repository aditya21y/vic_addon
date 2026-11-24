"""Isi Deposit Returned & Deposit Status di Purchase Order lama yang punya deposit.

Field-nya baru ditambah (status tampil di list view). Patch jalan sebelum fixtures disinkronin waktu
migrate, jadi custom field-nya dibikin dulu dari fixtures kalau belum ada - sama kayak
`set_ppn_tertunda_status`.
"""

import frappe

from vic_addon.patches.set_ppn_tertunda_status import ensure_custom_fields

REQUIRED_FIELDS = (
	"Purchase Order-custom_deposit_returned",
	"Purchase Order-custom_deposit_status",
	"Journal Entry-custom_deposit_purchase_order",
)


def execute():
	ensure_custom_fields(REQUIRED_FIELDS)

	from vic_addon.vic.vendor_deposit import refresh_deposit

	for name in frappe.get_all(
		"Purchase Order",
		filters={"docstatus": ["<", 2]},
		or_filters={"custom_deposit_amount": [">", 0], "custom_deposit_paid": [">", 0]},
		pluck="name",
	):
		refresh_deposit(name)
