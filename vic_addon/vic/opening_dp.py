"""DP Opening: uang muka pembelian dari saldo go-live dipotong ke Purchase Invoice.

Saldo uang muka pembelian waktu go-live masuk lewat jurnal opening (GL `is_opening = Yes`), cuma
totalan per akun - gak ada rincian per supplier. Biar saldo itu bisa motong hutang:

1. Centang **Potong DP Opening** di Purchase Invoice -> muncul tabel **Opening DP Allocations**.
2. Pilih akun uang muka (cuma akun yang punya saldo opening), isi nilai yang dipotong. Sisa saldo
   akun = saldo opening - yang udah dipotong di Purchase Invoice lain yang submitted.
3. Waktu submit dibikin Journal Entry otomatis (nempel ke invoice, jadi outstanding-nya turun):

	Dr Hutang (supplier, against invoice ini)   / Cr Uang Muka Pembelian (akun di tabel)

   Biaya / persediaan di invoice tetap penuh - yang kepotong hutangnya.
4. Cancel invoice -> jurnalnya ikut dicancel, saldo akun balik lagi.

PPN atas DP opening gak dihitung di sini (diedit sendiri di invoice kalau perlu). Sementara cuma buat
invoice & akun dalam mata uang company, sama kayak Reverse Journal DP.
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import flt

CHECK_FIELD = "custom_deduct_opening_dp"
TABLE_FIELD = "custom_opening_dp_allocations"
TOTAL_FIELD = "custom_total_opening_dp_allocated"
JOURNAL_FIELD = "custom_opening_dp_invoice"
TOLERANCE = 0.005


def get_opening_balance(company, account):
	"""Saldo opening akun (debit - credit jurnal opening yang gak dicancel)."""
	gle = frappe.qb.DocType("GL Entry")
	value = (
		frappe.qb.from_(gle)
		.select(Sum(gle.debit) - Sum(gle.credit))
		.where(
			(gle.company == company)
			& (gle.account == account)
			& (gle.is_opening == "Yes")
			& (gle.is_cancelled == 0)
		)
	).run()
	return flt(value[0][0] if value else 0, 2)


def get_allocated(account, exclude=None):
	"""Total yang udah dipotong dari akun ini di Purchase Invoice submitted (selain `exclude`)."""
	row = frappe.qb.DocType("Opening DP Allocation")
	invoice = frappe.qb.DocType("Purchase Invoice")
	query = (
		frappe.qb.from_(row)
		.inner_join(invoice)
		.on(invoice.name == row.parent)
		.select(Sum(row.allocated_amount))
		.where(
			(row.parenttype == "Purchase Invoice")
			& (row.parentfield == TABLE_FIELD)
			& (row.account == account)
			& (invoice.docstatus == 1)
		)
	)
	if exclude:
		query = query.where(invoice.name != exclude)
	value = query.run()
	return flt(value[0][0] if value else 0, 2)


@frappe.whitelist()
def get_balance(company, account, invoice=None):
	"""{opening_balance, available_amount} buat baris tabel (dipanggil dari form)."""
	frappe.has_permission("Purchase Invoice", "read", throw=True)
	opening = get_opening_balance(company, account)
	return {
		"opening_balance": opening,
		"available_amount": flt(opening - get_allocated(account, invoice), 2),
	}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def account_query(doctype, txt, searchfield, start, page_len, filters):
	"""Pilihan akun di tabel: semua akun aset (ledger) company ini, account type apa aja.

	Urutannya: akun yang punya saldo opening dulu, lalu akun "uang muka", baru sisanya. Saldo opening
	ditampilin di deskripsi pilihan.
	"""
	company = (filters or {}).get("company")
	if not company:
		return []

	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "root_type": "Asset", "is_group": 0, "disabled": 0},
		or_filters={"name": ["like", f"%{txt}%"], "account_name": ["like", f"%{txt}%"]},
		pluck="name",
		order_by="name",
		limit_page_length=0,
	)
	if not accounts:
		return []

	gle = frappe.qb.DocType("GL Entry")
	balances = dict(
		(
			frappe.qb.from_(gle)
			.select(gle.account, Sum(gle.debit) - Sum(gle.credit))
			.where(
				(gle.company == company)
				& (gle.is_opening == "Yes")
				& (gle.is_cancelled == 0)
				& (gle.account.isin(accounts))
			)
			.groupby(gle.account)
		).run()
	)

	def sort_key(name):
		return (flt(balances.get(name)) <= 0, "uang muka" not in name.lower(), name)

	rows = []
	for name in sorted(accounts, key=sort_key):
		opening = flt(balances.get(name), 2)
		label = _("Saldo opening: {0}").format(frappe.format_value(opening, "Currency")) if opening else _("Belum ada saldo opening")
		rows.append((name, label))

	start, page_len = int(start or 0), int(page_len or 20)
	return rows[start : start + page_len]


def validate_opening_dp(doc, method=None):
	"""Hook `validate` Purchase Invoice: cek & isi ulang tabel Opening DP Allocations."""
	if not doc.get(CHECK_FIELD) or doc.get("custom_is_dp") or doc.get("is_return"):
		if doc.get(CHECK_FIELD) and (doc.get("custom_is_dp") or doc.get("is_return")):
			doc.set(CHECK_FIELD, 0)
		doc.set(TABLE_FIELD, [])
		doc.set(TOTAL_FIELD, 0)
		return

	rows = [row for row in doc.get(TABLE_FIELD) or [] if flt(row.allocated_amount) > TOLERANCE]
	if not rows:
		frappe.throw(
			_("Fill the Opening DP Allocations table, or untick Potong DP Opening."),
			title=_("DP Opening"),
		)
	if len(rows) != len(doc.get(TABLE_FIELD) or []):
		doc.set(TABLE_FIELD, rows)

	validate_currency(doc)

	seen = set()
	for row in rows:
		if row.account in seen:
			frappe.throw(_("Row #{0}: Account {1} is listed twice.").format(row.idx, row.account))
		seen.add(row.account)

		account = frappe.get_cached_value(
			"Account", row.account, ["company", "is_group", "root_type", "account_currency"], as_dict=True
		)
		if not account or account.company != doc.company or account.is_group:
			frappe.throw(
				_("Row #{0}: {1} is not a ledger account of company {2}.").format(row.idx, row.account, doc.company)
			)

		row.opening_balance = get_opening_balance(doc.company, row.account)
		if row.opening_balance <= 0:
			frappe.throw(
				_(
					"Row #{0}: {1} has no opening balance yet. Post the opening balance first through a Journal Entry with Is Opening = Yes."
				).format(row.idx, row.account),
				title=_("DP Opening"),
			)
		row.available_amount = flt(row.opening_balance - get_allocated(row.account, doc.name), 2)
		if flt(row.allocated_amount) > row.available_amount + TOLERANCE:
			frappe.throw(
				_("Row #{0}: Allocated {1} is more than the remaining opening balance {2} of {3}.").format(
					row.idx, flt(row.allocated_amount), row.available_amount, row.account
				),
				title=_("DP Opening Over Allocated"),
			)

	total = flt(sum(flt(row.allocated_amount) for row in rows), 2)
	doc.set(TOTAL_FIELD, total)

	# sisa tagihan setelah DP dari Item DP (kalau ada) - DP opening gak boleh lebih dari itu
	invoice_total = flt(doc.get("base_rounded_total") or doc.base_grand_total)
	remaining = flt(invoice_total - flt(doc.get("custom_total_dp_allocated")), 2)
	if total > remaining + TOLERANCE:
		frappe.throw(
			_("Total DP Opening ({0}) is more than this invoice's remaining payable ({1}).").format(
				total, remaining
			),
			title=_("DP Opening Over Allocated"),
		)


def validate_currency(doc):
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	accounts = [doc.credit_to] + [row.account for row in doc.get(TABLE_FIELD) or []]
	foreign = [
		account
		for account in accounts
		if (frappe.get_cached_value("Account", account, "account_currency") or company_currency)
		!= company_currency
	]
	if doc.currency != company_currency or foreign:
		frappe.throw(
			_("DP Opening only supports invoices and accounts in the company currency ({0}) for now.").format(
				company_currency
			)
			+ (" " + ", ".join(foreign) if foreign else "")
		)


def make_opening_dp_journal(doc, method=None):
	"""Hook `on_submit` Purchase Invoice: jurnal pemotongan DP opening."""
	rows = [row for row in doc.get(TABLE_FIELD) or [] if flt(row.allocated_amount) > TOLERANCE]
	if not doc.get(CHECK_FIELD) or not rows:
		return

	cost_center = doc.get("cost_center") or frappe.get_cached_value("Company", doc.company, "cost_center")
	total = flt(sum(flt(row.allocated_amount) for row in rows), 2)

	accounts = [
		{
			# hutang ke supplier berkurang, nempel ke invoice ini biar outstanding-nya turun
			"account": doc.credit_to,
			"party_type": "Supplier",
			"party": doc.supplier,
			"reference_type": doc.doctype,
			"reference_name": doc.name,
			"cost_center": cost_center,
			"debit_in_account_currency": total,
		}
	]
	for row in rows:
		line = {
			"account": row.account,
			"cost_center": cost_center,
			"credit_in_account_currency": flt(row.allocated_amount, 2),
			"user_remark": row.remarks,
		}
		# akun uang muka bertipe Payable wajib ada party-nya - pakai supplier invoice ini
		if frappe.get_cached_value("Account", row.account, "account_type") in ("Payable", "Receivable"):
			line.update(party_type="Supplier", party=doc.supplier)
		accounts.append(line)

	remarks = "; ".join(f"{row.account}: {row.remarks}" for row in rows if row.remarks)
	journal = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": doc.company,
			"posting_date": doc.posting_date,
			"user_remark": _("DP Opening deducted from {0}").format(doc.name) + (f" ({remarks})" if remarks else ""),
			JOURNAL_FIELD: doc.name,
			"accounts": accounts,
		}
	)
	journal.flags.ignore_permissions = True
	journal.insert()
	journal.submit()

	frappe.msgprint(
		_("DP Opening deducted through {0}.").format(frappe.utils.get_link_to_form("Journal Entry", journal.name)),
		indicator="green",
		alert=True,
	)


def cancel_opening_dp_journal(doc, method=None):
	"""Hook `before_cancel` Purchase Invoice: jurnal DP opening dicancel duluan (dia nempel ke invoice)."""
	for name in frappe.get_all(
		"Journal Entry", filters={JOURNAL_FIELD: doc.name, "docstatus": 1}, pluck="name"
	):
		journal = frappe.get_doc("Journal Entry", name)
		journal.flags.ignore_permissions = True
		journal.cancel()
