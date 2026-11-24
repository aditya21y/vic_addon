"""Isi PPN Tertunda Status di Purchase Invoice lama yang dicentang PPN Tertunda.

Field `custom_ppn_tertunda_status` baru ditambah (tampil di list view): jurnal reklas submitted ->
Reclassed, invoice DP yang udah dibalik di invoice progress/final -> Reversed, sisanya Not Reclassed.

Patch jalan sebelum fixtures disinkronin waktu migrate, jadi custom field yang dibutuhin (status-nya
sendiri + Is DP Invoice yang dipakai ngitung Reversed) dibikin dulu di sini dari fixtures kalau belum
ada - kalau enggak, kolomnya belum ada dan update-nya gagal (Unknown column).
"""

import json

import frappe

REQUIRED_FIELDS = (
	"Purchase Invoice-custom_ppn_tertunda_status",
	"Purchase Invoice-custom_is_dp",
)


def execute():
	ensure_custom_fields(REQUIRED_FIELDS)

	from vic_addon.vic.ppn_tertunda import refresh_status

	for name in frappe.get_all(
		"Purchase Invoice", filters={"custom_ppn_tertunda": 1, "docstatus": ["<", 2]}, pluck="name"
	):
		refresh_status(name)


def ensure_custom_fields(names):
	"""Custom field dari fixtures dibikin duluan kalau belum ada (dipakai patch lain juga)."""
	path = frappe.get_app_path("vic_addon", "fixtures", "custom_field.json")
	with open(path) as f:
		records = {row["name"]: row for row in json.load(f)}

	for name in names:
		if frappe.db.exists("Custom Field", name):
			continue
		record = dict(records[name])
		for key in ("modified", "creation", "owner", "modified_by"):
			record.pop(key, None)
		frappe.get_doc(record).insert(ignore_permissions=True)
		frappe.clear_cache(doctype=record["dt"])
