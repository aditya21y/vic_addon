"""PPN Masukan Tertunda: PPN pembelian yang faktur pajaknya belum diterima.

Selama faktur pajaknya belum ada, PPN-nya gak boleh langsung masuk PPN Masukan. Jadi:

1. Di Purchase Invoice user nyentang **PPN Tertunda**, terus milih manual akun
   PPN Masukan Tertunda di baris PPN tabel pajak. Waktu submit dicek: kalau dicentang, harus ada
   baris yang pakai akun itu.
2. Begitu fakturnya dateng, tombol **Create > Reklas PPN Tertunda** di invoice yang udah submit
   bikin **draft** Journal Entry:

	Dr PPN Masukan            xxx
	    Cr PPN Masukan Tertunda   xxx

   Sengaja draft: tanggal posting (tanggal faktur diterima) dan akunnya masih bisa dicek/diubah
   sebelum disubmit.

Dua akunnya diset per company (tab Accounts, bagian "PPN Masukan Tertunda"). Jurnalnya nyimpen
link ke invoice-nya (`custom_ppn_tertunda_invoice`), jadi satu invoice cuma dapat satu jurnal
reklas, dan invoice-nya gak bisa dibatalin selama jurnal reklasnya masih submitted.
"""

import frappe
from frappe import _
from frappe.utils import flt, get_link_to_form, nowdate

INVOICE_LINK_FIELD = "custom_ppn_tertunda_invoice"

# Status reklas di Purchase Invoice (field `custom_ppn_tertunda_status`, tampil di list view)
STATUS_FIELD = "custom_ppn_tertunda_status"
NOT_RECLASSED = "Not Reclassed"
RECLASSED = "Reclassed"
# invoice DP yang udah dibalik di invoice progress/final: PPN tertunda-nya ikut kebalik, gak perlu reklas
REVERSED = "Reversed"


def get_accounts(company):
	"""(akun PPN Masukan Tertunda, akun PPN Masukan) dari Company."""
	return frappe.db.get_value(
		"Company", company, ["custom_ppn_masukan_tertunda_account", "custom_ppn_masukan_account"]
	) or (None, None)


def get_deferred_amounts(doc, deferred_account):
	"""Nilai PPN tertunda per cost center, persis yang dijurnal invoice-nya ke akun itu.

	Nilainya `base_tax_amount_after_discount_amount` - angka yang dipakai ERPNext waktu bikin GL
	pajak. Baris `Add` nambah saldo debit, `Deduct` ngurangin.
	"""
	amounts = {}

	for tax in doc.get("taxes") or []:
		if tax.account_head != deferred_account:
			continue

		amount = flt(tax.base_tax_amount_after_discount_amount)
		if tax.add_deduct_tax == "Deduct":
			amount = -amount

		amounts[tax.cost_center] = amounts.get(tax.cost_center, 0) + amount

	return {cost_center: amount for cost_center, amount in amounts.items() if flt(amount, 2)}


def set_ppn_tertunda_account(doc, method=None):
	"""Hook `before_validate` Purchase Invoice: akun baris PPN ngikut centangan PPN Tertunda.

	Dicentang -> baris yang pakai akun PPN Masukan (COA Company) dialihin ke akun PPN Masukan
	Tertunda. Dilepas -> dibalikin lagi. Swap-nya antar dua akun Company, jadi bolak-balik aman
	dan idempoten. Akun Company belum di-set -> dilewatin (validasi submit yang negur).
	"""
	# status reklas: invoice baru / yang centangannya diubah ikut di-set (yang udah Reclassed dibiarin)
	if not doc.get("custom_ppn_tertunda"):
		doc.set(STATUS_FIELD, None)
	elif doc.get(STATUS_FIELD) not in (RECLASSED, REVERSED):
		doc.set(STATUS_FIELD, NOT_RECLASSED)

	deferred_account, vat_account = get_accounts(doc.company)
	if not (deferred_account and vat_account):
		return

	if doc.get("custom_ppn_tertunda"):
		source, target = vat_account, deferred_account
	else:
		source, target = deferred_account, vat_account

	for tax in doc.get("taxes") or []:
		if tax.account_head == source:
			tax.account_head = target


def validate_ppn_tertunda(doc, method=None):
	"""Hook `before_submit` Purchase Invoice: yang dicentang PPN Tertunda wajib punya baris
	PPN Masukan Tertunda - kalau enggak, gak ada yang bisa direklas nanti.

	Dicek waktu submit, bukan waktu simpan, biar draft-nya bebas disimpan sambil tabel pajaknya
	dilengkapi.
	"""
	if not doc.get("custom_ppn_tertunda"):
		return

	deferred_account, vat_account = get_accounts(doc.company)
	if not (deferred_account and vat_account):
		frappe.throw(
			_("Set COA PPN Masukan Tertunda and COA PPN Masukan in Company {0} (Accounts tab) first.").format(
				get_link_to_form("Company", doc.company)
			),
			title=_("PPN Tertunda Not Set Up"),
		)

	if not get_deferred_amounts(doc, deferred_account):
		frappe.throw(
			_("PPN Tertunda is checked, but no row in Purchase Taxes and Charges uses account {0}. Select it as the Account Head of the PPN row, or uncheck PPN Tertunda.").format(
				frappe.bold(deferred_account)
			),
			title=_("PPN Masukan Tertunda Missing"),
		)


@frappe.whitelist()
def make_reclass_entry(purchase_invoice):
	"""Tombol Reklas PPN Tertunda: bikin draft Journal Entry, balikin namanya.

	Kalau invoice-nya udah punya jurnal reklas (draft atau submitted), yang dibalikin jurnal itu -
	gak dibikin dobel.
	"""
	doc = frappe.get_doc("Purchase Invoice", purchase_invoice)
	doc.check_permission("read")
	frappe.has_permission("Journal Entry", "create", throw=True)

	existing = frappe.db.get_value(
		"Journal Entry", {INVOICE_LINK_FIELD: doc.name, "docstatus": ["<", 2]}, "name"
	)
	if existing:
		return {"journal_entry": existing, "existing": 1}

	entry = build_reclass_entry(doc)
	entry.insert()

	return {"journal_entry": entry.name, "existing": 0}


def build_reclass_entry(doc, posting_date=None):
	"""Journal Entry reklas (belum disimpan) buat satu Purchase Invoice. Nolak (throw) kalau invoice-nya
	gak bisa direklas: belum submit / gak dicentang PPN Tertunda, invoice DP yang udah dibalik, akun
	Company belum di-set, atau gak ada PPN tertunda-nya."""
	if doc.docstatus != 1 or not doc.get("custom_ppn_tertunda"):
		frappe.throw(
			_("Only a submitted Purchase Invoice with PPN Tertunda checked can be reclassified."),
			title=_("Cannot Reclassify"),
		)

	# invoice DP yang udah dibalik di invoice final: PPN tertunda-nya ikut kebalik (akun tertunda udah
	# dikredit lewat Reverse Journal), jadi gak ada lagi yang bisa direklas
	if doc.get("custom_is_dp"):
		from vic_addon.vic.dp_item_invoice import get_progress_invoices_using

		used_in = get_progress_invoices_using(doc.doctype, doc.name)
		if used_in:
			frappe.throw(
				_("DP Invoice {0} is already reversed in {1}, so its PPN Tertunda was reversed too. Nothing to reclassify.").format(
					doc.name, ", ".join(get_link_to_form(doc.doctype, name) for name in used_in)
				),
				title=_("Cannot Reclassify"),
			)

	deferred_account, vat_account = get_accounts(doc.company)
	if not (deferred_account and vat_account):
		frappe.throw(
			_("Set COA PPN Masukan Tertunda and COA PPN Masukan in Company {0} (Accounts tab) first.").format(
				get_link_to_form("Company", doc.company)
			),
			title=_("PPN Tertunda Not Set Up"),
		)

	amounts = get_deferred_amounts(doc, deferred_account)
	if not amounts:
		frappe.throw(
			_("No PPN Masukan Tertunda ({0}) on this invoice.").format(frappe.bold(deferred_account)),
			title=_("Nothing to Reclassify"),
		)

	entry = frappe.new_doc("Journal Entry")
	entry.voucher_type = "Journal Entry"
	entry.company = doc.company
	entry.posting_date = posting_date or nowdate()
	entry.set(INVOICE_LINK_FIELD, doc.name)
	entry.user_remark = _("Reklas PPN Masukan Tertunda ke PPN Masukan atas {0} ({1})").format(
		doc.name, doc.get("bill_no") or doc.supplier_name or doc.supplier
	)

	for cost_center, amount in amounts.items():
		# nilai minus (mis. debit note) = arahnya kebalik
		debit_account, credit_account = (vat_account, deferred_account) if amount > 0 else (deferred_account, vat_account)

		entry.append(
			"accounts",
			{"account": debit_account, "debit_in_account_currency": abs(amount), "cost_center": cost_center},
		)
		entry.append(
			"accounts",
			{"account": credit_account, "credit_in_account_currency": abs(amount), "cost_center": cost_center},
		)

	return entry


@frappe.whitelist()
def bulk_reclass(invoices, posting_date=None, submit=1):
	"""Aksi list view Purchase Invoice: reklas PPN tertunda banyak invoice sekaligus.

	Satu Journal Entry per invoice (link, status, & pengaman cancel-nya tetap per invoice). Draft reklas
	yang udah ada dipakai ulang (tanggalnya diganti), gak dibikin dobel. Invoice yang gak eligible
	dilewatin + alasannya dilaporin; satu invoice gagal gak ngebatalin yang lain (savepoint).
	"""
	invoices = frappe.parse_json(invoices) if isinstance(invoices, str) else invoices
	submit = frappe.utils.cint(submit)
	frappe.has_permission("Journal Entry", "create", throw=True)
	if submit:
		frappe.has_permission("Journal Entry", "submit", throw=True)

	done, skipped = [], []
	for name in invoices or []:
		doc = frappe.get_doc("Purchase Invoice", name)
		if not doc.has_permission("read"):
			skipped.append({"invoice": name, "reason": _("No permission")})
			continue
		if doc.docstatus != 1 or not doc.get("custom_ppn_tertunda"):
			skipped.append({"invoice": name, "reason": _("Not submitted or PPN Tertunda not checked")})
			continue
		status = get_status(name)
		if status != NOT_RECLASSED:
			skipped.append({"invoice": name, "reason": _("Already {0}").format(_(status))})
			continue

		savepoint = "ppn_reclass_" + frappe.scrub(name).replace("-", "_")
		frappe.db.savepoint(savepoint)
		try:
			draft = frappe.db.get_value("Journal Entry", {INVOICE_LINK_FIELD: name, "docstatus": 0}, "name")
			if draft:
				entry = frappe.get_doc("Journal Entry", draft)
				if posting_date:
					entry.posting_date = posting_date
				entry.save()
			else:
				entry = build_reclass_entry(doc, posting_date)
				entry.insert()
			if submit:
				entry.submit()
			done.append({"invoice": name, "journal_entry": entry.name, "submitted": submit})
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_last_message()
			skipped.append({"invoice": name, "reason": frappe.utils.strip_html(str(e))[:200]})

	return {"done": done, "skipped": skipped}


def get_status(invoice):
	"""Status PPN tertunda satu Purchase Invoice: Reclassed (jurnal reklas submitted), Reversed (invoice
	DP yang udah dibalik di invoice progress/final submitted), selain itu Not Reclassed."""
	if frappe.db.exists("Journal Entry", {INVOICE_LINK_FIELD: invoice, "docstatus": 1}):
		return RECLASSED

	if frappe.db.get_value("Purchase Invoice", invoice, "custom_is_dp"):
		from vic_addon.vic.dp_item_invoice import get_progress_invoices_using

		if get_progress_invoices_using("Purchase Invoice", invoice):
			return REVERSED

	return NOT_RECLASSED


def refresh_status(invoice):
	"""Hitung ulang & simpan status PPN tertunda invoice ini (cuma yang dicentang PPN Tertunda)."""
	if not frappe.db.get_value("Purchase Invoice", invoice, "custom_ppn_tertunda"):
		return
	frappe.db.set_value("Purchase Invoice", invoice, STATUS_FIELD, get_status(invoice))


def update_status_from_journal(doc, method=None):
	"""Hook `on_submit` / `on_cancel` Journal Entry: jurnal reklas submit -> invoice-nya Reclassed,
	dibatalin -> dihitung ulang (Not Reclassed / Reversed). Status ini yang nampil di list view."""
	invoice = doc.get(INVOICE_LINK_FIELD)
	if invoice and frappe.db.exists("Purchase Invoice", invoice):
		refresh_status(invoice)


def update_dp_status_from_invoice(doc, method=None):
	"""Hook `on_submit` / `on_cancel` Purchase Invoice: invoice DP yang dibalik di tabel DP Allocations
	invoice ini statusnya dihitung ulang - dibalik -> Reversed, invoice ini dicancel -> balik lagi."""
	for invoice in {row.dp_invoice for row in doc.get("custom_dp_allocations") or [] if row.dp_invoice}:
		refresh_status(invoice)


def block_cancel_after_dp_reversed(doc, method=None):
	"""Hook `before_cancel` Journal Entry: jurnal reklas invoice DP yang udah dibalik di invoice final
	gak boleh dicancel - Reverse Journal-nya udah ngebalik PPN dari akun PPN Masukan (hasil reklas ini),
	jadi kalau reklasnya dicancel PPN Masukan minus. Cancel invoice final-nya dulu."""
	invoice = doc.get(INVOICE_LINK_FIELD)
	if not invoice or not frappe.db.get_value("Purchase Invoice", invoice, "custom_is_dp"):
		return

	from vic_addon.vic.dp_item_invoice import get_progress_invoices_using

	used_in = get_progress_invoices_using("Purchase Invoice", invoice)
	if used_in:
		frappe.throw(
			_("DP Invoice {0} is already reversed in {1} using the reclassified PPN Masukan. Cancel those invoices first.").format(
				invoice, ", ".join(get_link_to_form("Purchase Invoice", name) for name in used_in)
			),
			title=_("Cannot Cancel Reclass"),
		)
