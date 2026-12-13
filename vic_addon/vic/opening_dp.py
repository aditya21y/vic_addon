"""DP Opening: saldo uang muka dari go-live dipotong ke Purchase Invoice / Sales Invoice.

Saldo uang muka waktu go-live masuk lewat jurnal opening (GL `is_opening = Yes`, atau jurnal yang
lawannya akun Temporary Opening - lihat `opening_condition`), cuma totalan per akun - gak ada rincian per supplier / customer. Biar saldo itu bisa motong hutang / piutang:

1. Centang **Potong DP Opening** di invoice -> muncul tabel **Opening DP Allocations**.
2. Pilih akun uang muka (cuma akun yang punya saldo opening), isi nilai yang dipotong. Sisa saldo
   akun = saldo opening - yang udah dipotong di invoice lain yang submitted.
3. Waktu submit dibikin Journal Entry otomatis (nempel ke invoice, jadi outstanding-nya turun):

	Purchase Invoice: Dr Hutang (supplier, against invoice)    / Cr Uang Muka Pembelian (akun di tabel)
	Sales Invoice:    Dr Uang Muka Penjualan (akun di tabel)   / Cr Piutang (customer, against invoice)

   Biaya / persediaan / pendapatan di invoice tetap penuh - yang kepotong hutang / piutangnya.
4. Cancel invoice -> jurnalnya ikut dicancel, saldo akun balik lagi.

Uang muka pembelian itu aset (saldo normal debit), uang muka penjualan itu kewajiban (saldo normal
kredit) - "saldo opening" di sini selalu dihitung ke arah saldo normal akunnya, jadi angkanya positif
buat dua-duanya.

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
TOLERANCE = 0.005

# yang beda antara sisi pembelian & penjualan
CONFIG = {
	"Purchase Invoice": frappe._dict(
		party_type="Supplier",
		party_field="supplier",
		# akun hutang di invoice
		party_account_field="credit_to",
		# akun uang muka yang bisa dipilih
		root_type="Asset",
		# Journal Entry -> invoice asalnya
		journal_field="custom_opening_dp_invoice",
	),
	"Sales Invoice": frappe._dict(
		party_type="Customer",
		party_field="customer",
		party_account_field="debit_to",
		root_type="Liability",
		journal_field="custom_opening_dp_sales_invoice",
	),
}
DEBIT_NORMAL = ("Asset", "Expense")


def get_config(doctype):
	if doctype not in CONFIG:
		frappe.throw(_("DP Opening is not available for {0}.").format(doctype))
	return CONFIG[doctype]


def opening_condition(gle, company):
	"""GL Entry yang dihitung sebagai saldo opening: ditandain opening (`is_opening = Yes`), ATAU
	vouchernya nyentuh akun Temporary Opening - jurnal saldo awal uang muka per customer / supplier
	yang dibikin pakai voucher type Journal Entry biasa (gak dicentang Is Opening) tetap kebaca.

	Akun Temporary-nya cuma yang namanya "opening" / "pembukaan" (`get_opening_accounts`): akun
	Temporary lain kayak Ayat Silang dipakai transaksi rutin - kalau ikut dihitung, jurnal biasa yang
	lewat situ dan nyentuh akun uang muka bakal nambahin saldo opening."""
	temp = frappe.qb.DocType("GL Entry")
	temporary_accounts = get_opening_accounts(company)
	condition = gle.is_opening == "Yes"
	if temporary_accounts:
		opening_vouchers = (
			frappe.qb.from_(temp)
			.select(temp.voucher_no)
			.distinct()
			.where(
				(temp.company == company)
				& (temp.account.isin(temporary_accounts))
				& (temp.is_cancelled == 0)
			)
		)
		condition = condition | gle.voucher_no.isin(opening_vouchers)
	return condition


OPENING_ACCOUNT_WORDS = ("opening", "pembukaan")


def get_opening_accounts(company):
	"""Akun Temporary company ini yang khusus saldo awal (namanya ada "opening" / "pembukaan"),
	mis. 71002 TEMPORARY OPENING - bukan 71001 AYAT SILANG."""
	return [
		row.name
		for row in frappe.get_all(
			"Account", {"company": company, "account_type": "Temporary"}, ["name", "account_name"]
		)
		if any(word in (row.account_name or "").lower() for word in OPENING_ACCOUNT_WORDS)
	]


def get_opening_balance(company, account):
	"""Saldo opening akun (lihat `opening_condition`, yang gak dicancel), ke arah saldo normal
	akunnya: debit - credit buat aset, credit - debit buat kewajiban."""
	gle = frappe.qb.DocType("GL Entry")
	value = (
		frappe.qb.from_(gle)
		.select(Sum(gle.debit) - Sum(gle.credit))
		.where(
			(gle.company == company)
			& (gle.account == account)
			& opening_condition(gle, company)
			& (gle.is_cancelled == 0)
		)
	).run()
	balance = flt(value[0][0] if value else 0, 2)
	if frappe.get_cached_value("Account", account, "root_type") not in DEBIT_NORMAL:
		balance = -balance
	return flt(balance, 2)


def get_allocated(account, exclude=None):
	"""Total yang udah dipotong dari akun ini di invoice submitted (selain `exclude`).

	Baris child table ikut docstatus parent-nya, jadi gak perlu join ke invoice - dan otomatis
	ngitung Purchase Invoice maupun Sales Invoice yang motong akun yang sama."""
	row = frappe.qb.DocType("Opening DP Allocation")
	query = (
		frappe.qb.from_(row)
		.select(Sum(row.allocated_amount))
		.where(
			(row.parenttype.isin(list(CONFIG)))
			& (row.parentfield == TABLE_FIELD)
			& (row.account == account)
			& (row.docstatus == 1)
		)
	)
	if exclude:
		query = query.where(row.parent != exclude)
	value = query.run()
	return flt(value[0][0] if value else 0, 2)


@frappe.whitelist()
def get_balance(company, account, invoice=None, doctype="Purchase Invoice"):
	"""{opening_balance, available_amount} buat baris tabel (dipanggil dari form)."""
	get_config(doctype)
	frappe.has_permission(doctype, "read", throw=True)
	opening = get_opening_balance(company, account)
	return {
		"opening_balance": opening,
		"available_amount": flt(opening - get_allocated(account, invoice), 2),
	}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def account_query(doctype, txt, searchfield, start, page_len, filters):
	"""Pilihan akun di tabel: semua akun ledger company ini dengan root type uang muka sisi invoice-nya
	(aset buat Purchase Invoice, kewajiban buat Sales Invoice), account type apa aja.

	Urutannya: akun yang punya saldo opening dulu, lalu akun "uang muka", baru sisanya. Saldo opening
	ditampilin di deskripsi pilihan.
	"""
	filters = filters or {}
	company = filters.get("company")
	if not company:
		return []
	config = get_config(filters.get("invoice_doctype") or "Purchase Invoice")

	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "root_type": config.root_type, "is_group": 0, "disabled": 0},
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
				& opening_condition(gle, company)
				& (gle.is_cancelled == 0)
				& (gle.account.isin(accounts))
			)
			.groupby(gle.account)
		).run()
	)
	sign = 1 if config.root_type in DEBIT_NORMAL else -1

	def opening(name):
		return flt(sign * flt(balances.get(name)), 2)

	def sort_key(name):
		return (opening(name) <= 0, "uang muka" not in name.lower(), name)

	rows = []
	for name in sorted(accounts, key=sort_key):
		value = opening(name)
		label = _("Saldo opening: {0}").format(frappe.format_value(value, "Currency")) if value else _("Belum ada saldo opening")
		rows.append((name, label))

	start, page_len = int(start or 0), int(page_len or 20)
	return rows[start : start + page_len]


def validate_opening_dp(doc, method=None):
	"""Hook `validate` Purchase Invoice / Sales Invoice: cek & isi ulang tabel Opening DP Allocations."""
	config = get_config(doc.doctype)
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

	validate_currency(doc, config)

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
		if account.root_type != config.root_type:
			frappe.throw(
				_("Row #{0}: {1} is not a {2} account - DP Opening on {3} takes {2} accounts only.").format(
					row.idx, row.account, _(config.root_type), _(doc.doctype)
				),
				title=_("DP Opening"),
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
			_("Total DP Opening ({0}) is more than this invoice's remaining outstanding ({1}).").format(
				total, remaining
			),
			title=_("DP Opening Over Allocated"),
		)


def validate_currency(doc, config):
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	accounts = [doc.get(config.party_account_field)] + [row.account for row in doc.get(TABLE_FIELD) or []]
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
	"""Hook `on_submit` Purchase Invoice / Sales Invoice: jurnal pemotongan DP opening."""
	rows = [row for row in doc.get(TABLE_FIELD) or [] if flt(row.allocated_amount) > TOLERANCE]
	if not doc.get(CHECK_FIELD) or not rows:
		return

	config = get_config(doc.doctype)
	party = doc.get(config.party_field)
	cost_center = doc.get("cost_center") or frappe.get_cached_value("Company", doc.company, "cost_center")
	total = flt(sum(flt(row.allocated_amount) for row in rows), 2)
	# Purchase Invoice: hutang di-debit, uang muka di-kredit. Sales Invoice kebalikannya.
	party_side, advance_side = (
		("debit_in_account_currency", "credit_in_account_currency")
		if doc.doctype == "Purchase Invoice"
		else ("credit_in_account_currency", "debit_in_account_currency")
	)

	accounts = [
		{
			# hutang / piutang berkurang, nempel ke invoice ini biar outstanding-nya turun
			"account": doc.get(config.party_account_field),
			"party_type": config.party_type,
			"party": party,
			"reference_type": doc.doctype,
			"reference_name": doc.name,
			"cost_center": cost_center,
			party_side: total,
		}
	]
	for row in rows:
		line = {
			"account": row.account,
			"cost_center": cost_center,
			advance_side: flt(row.allocated_amount, 2),
			"user_remark": row.remarks,
		}
		# akun uang muka bertipe Payable / Receivable wajib ada party-nya - pakai party invoice ini
		if frappe.get_cached_value("Account", row.account, "account_type") in ("Payable", "Receivable"):
			line.update(party_type=config.party_type, party=party)
		accounts.append(line)

	remarks = "; ".join(f"{row.account}: {row.remarks}" for row in rows if row.remarks)
	journal = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": doc.company,
			"posting_date": doc.posting_date,
			"user_remark": _("DP Opening deducted from {0}").format(doc.name) + (f" ({remarks})" if remarks else ""),
			config.journal_field: doc.name,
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
	"""Hook `before_cancel` Purchase Invoice / Sales Invoice: jurnal DP opening dicancel duluan
	(dia nempel ke invoice)."""
	config = get_config(doc.doctype)
	for name in frappe.get_all(
		"Journal Entry", filters={config.journal_field: doc.name, "docstatus": 1}, pluck="name"
	):
		journal = frappe.get_doc("Journal Entry", name)
		journal.flags.ignore_permissions = True
		journal.cancel()
