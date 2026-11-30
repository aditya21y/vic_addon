# Copyright (c) 2026, aditya and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from vic_addon.vic import naming

MAX_DIGITS = 10


class VICNamingSettings(Document):
	def validate(self):
		digits = cint(self.series_digits)
		if not 1 <= digits <= MAX_DIGITS:
			frappe.throw(_("Series Digits harus antara 1 dan {0}.").format(MAX_DIGITS))

	def on_update(self):
		# options + default naming_series semua doctype VIC ikut jumlah digit yang baru
		naming.apply_naming_series(cint(self.series_digits))


@frappe.whitelist()
def get_series_preview():
	"""Daftar series VIC buat ditampilin di form setting."""
	digits = naming.get_series_digits()
	rows = []
	for doctype, (_prefix, reset) in naming.VIC_SERIES.items():
		rows.append(
			{
				"doctype": doctype,
				"series": naming.get_series_options(doctype, digits),
				"reset": reset,
			}
		)
	return rows
