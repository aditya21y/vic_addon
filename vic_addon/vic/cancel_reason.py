"""Reason for Cancel: setiap pembatalan dokumen transaksi wajib ada alasannya.

Alasannya diisi user di dialog sebelum cancel (public/js/cancel_reason.js), dikirim ke
`set_cancel_reason` dan dititip di cache per user + dokumen, terus ditulis ke field
`custom_cancel_reason` waktu dokumennya beneran dibatalin (before_cancel). Jadi kalau cancel-nya
gagal (kena validasi), dokumen yang masih submitted gak ikut ketulis alasannya.

Dokumen yang ikut kebatal bareng dokumen lain - "Cancel All" dokumen terhubung, atau dibatalin
otomatis sama kode (mis. PR dropship waktu DN-nya dibatalin) - dapat alasan
"Ikut dibatalkan bersama <dokumen>: <alasan>".

Project gak punya tombol cancel (bukan dokumen submit); di sana alasannya wajib diisi waktu
Status diganti jadi Cancelled (mandatory_depends_on di custom field-nya).
"""

import frappe
from frappe import _

FIELD = "custom_cancel_reason"
DOCTYPES = (
	"Request for Quotation",
	"Supplier Quotation",
	"Quotation",
	"Sales Order",
	"Payment Request",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
	"Payment Entry",
	"Delivery Note",
	"Sales Invoice",
)
CACHE_TTL = 60 * 60  # bulk cancel > 20 dokumen jalan di background, kasih waktu longgar
CASCADE_CMD = "frappe.desk.form.linked_with.cancel_all_linked_docs"


def _key(doctype, name):
	return f"vic_cancel_reason|{frappe.session.user}|{doctype}|{name}"


def _parent_key():
	return f"vic_cancel_reason_parent|{frappe.session.user}"


@frappe.whitelist()
def set_cancel_reason(doctype, names, reason):
	"""Titip alasan cancel buat satu / beberapa dokumen (dari form atau bulk cancel list view)."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Reason for Cancel wajib diisi."))
	if doctype not in DOCTYPES:
		frappe.throw(_("Reason for Cancel tidak dipakai di {0}.").format(_(doctype)))

	names = frappe.parse_json(names)
	if isinstance(names, str):
		names = [names]

	for name in names:
		frappe.has_permission(doctype, "cancel", name, throw=True)
		frappe.cache.set_value(_key(doctype, name), reason, expires_in_sec=CACHE_TTL)

	# dari form (satu dokumen): dokumen terhubung yang dibatalin lewat "Cancel All" ikut alasan ini
	if len(names) == 1:
		frappe.cache.set_value(
			_parent_key(),
			{"doctype": doctype, "name": names[0], "reason": reason},
			expires_in_sec=CACHE_TTL,
		)


def set_reason_on_cancel(doc, method=None):
	"""before_cancel: tulis alasan ke dokumen, atau tolak kalau gak ada alasannya."""
	key = _key(doc.doctype, doc.name)
	reason = frappe.cache.get_value(key) or doc.flags.cancel_reason or _cascade_reason(doc)

	if reason:
		frappe.cache.delete_value(key)
		doc.set(FIELD, reason)
	elif not _is_system_cancel():
		frappe.throw(
			_("Isi Reason for Cancel dulu sebelum membatalkan {0} {1}.").format(_(doc.doctype), doc.name),
			title=_("Reason for Cancel"),
		)

	# dokumen lain yang ikut dibatalin di request yang sama (oleh kode) ngikut dokumen ini
	if not frappe.flags.vic_cancel_parent:
		frappe.flags.vic_cancel_parent = {
			"doctype": doc.doctype,
			"name": doc.name,
			"reason": doc.get(FIELD) or "",
		}


def clear_cancel_parent(doc, method=None):
	"""on_cancel: dokumen induk selesai dibatalin, konteksnya dilepas (penting buat bulk cancel)."""
	parent = frappe.flags.vic_cancel_parent
	if parent and parent["doctype"] == doc.doctype and parent["name"] == doc.name:
		frappe.flags.vic_cancel_parent = None


def _cascade_reason(doc):
	parent = frappe.flags.vic_cancel_parent
	if not parent and frappe.form_dict.get("cmd") == CASCADE_CMD:
		parent = frappe.cache.get_value(_parent_key())
	if not parent or not parent.get("reason"):
		return None
	if parent["doctype"] == doc.doctype and parent["name"] == doc.name:
		return None
	return _("Ikut dibatalkan bersama {0} {1}: {2}").format(
		_(parent["doctype"]), parent["name"], parent["reason"]
	)


def _is_system_cancel():
	"""Cancel dari patch / migrate / install / test gak perlu alasan."""
	flags = frappe.flags
	return bool(flags.in_patch or flags.in_migrate or flags.in_install or flags.in_test)
