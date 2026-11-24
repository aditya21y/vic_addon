"""Deposit ke supplier (uang jaminan) yang ditagih lewat Purchase Order.

Nominalnya diisi di header PO (**Deposit Amount**, mata uang perusahaan, bisa diubah setelah
submit). Begitu PO disubmit, tombol **Pay Deposit** bikin Payment Entry:

	Dr  Vendor Deposit Account (setting Company)   <- akun aset, party supplier ikut kecatat di GL
	Cr  Bank / Kas dari Mode of Payment yang dipilih user

Paid Amount = sisa deposit yang belum dibayar (boleh dikurangin, bayar sebagian). Payment Entry-nya
ditandain lewat field **Deposit for Purchase Order** dan sengaja **gak** punya baris References:
deposit bukan uang muka barang, jadi gak boleh nambah Advance Paid PO atau ketarik "Get Advances"
di Purchase Invoice. Akun deposit bukan akun hutang, jadi ERPNext gak bikin Payment Ledger Entry -
saldo deposit per supplier dibaca dari General Ledger (filter akun deposit + party).

Tanpa PPN/PPh.

**Deposit Paid** di PO = total Payment Entry deposit yang submitted, dihitung ulang tiap Payment
Entry-nya disubmit / dibatalin.

**Return Deposit** (penuh / sebagian) lewat tombol di PO, bikin **draft Journal Entry** yang ngredit
akun deposit (party supplier). Lawannya salah satu:

	Bank / Cash      : Dr Bank / Kas                                 <- supplier transfer balik
	Purchase Invoice : Dr Hutang supplier (reference ke PI-nya)      <- dipotong dari tagihan PI

Akun deposit bukan akun hutang, jadi gak bisa dialokasiin langsung di PI - makanya lewat jurnal yang
nge-debit hutang dengan reference ke PI itu (outstanding PI-nya berkurang). Jurnalnya nyimpen nomor PO
(`custom_deposit_purchase_order`); **Deposit Returned** di PO = total kredit akun deposit di jurnal
submitted itu, dihitung ulang tiap jurnalnya disubmit / dibatalin.

**Deposit Status** (list view PO): Unpaid / Partly Paid / Paid / Partly Returned / Returned, dihitung
dari tiga angka itu (`get_status`). PO tanpa deposit statusnya kosong.

Company yang nyalain *Book Advance Payments in Separate Party Account*: ERPNext nimpa akun party
Payment Entry ke akun uang muka waktu validate (`set_liability_account`), jalan sebelum hook apa pun.
Deposit bukan uang muka, jadi Payment Entry yang akun party-nya Vendor Deposit Account dilewatin -
baik bayar deposit maupun pengembaliannya. Lihat `VICPaymentEntry`.
"""

import frappe
from frappe import _
from frappe.utils import flt, get_link_to_form, today

from erpnext.accounts.doctype.payment_entry.payment_entry import PaymentEntry

PO_FIELD = "custom_deposit_purchase_order"
TOLERANCE = 0.005

# Deposit Status di PO (`custom_deposit_status`, tampil di list view)
STATUS_FIELD = "custom_deposit_status"
UNPAID = "Unpaid"
PARTLY_PAID = "Partly Paid"
PAID = "Paid"
PARTLY_RETURNED = "Partly Returned"
RETURNED = "Returned"

# Return Deposit: lawan akun deposit di jurnalnya
RETURN_TO_BANK = "Bank / Cash"
RETURN_TO_INVOICE = "Purchase Invoice"


class VICPaymentEntry(PaymentEntry):
	def set_liability_account(self):
		"""Akun deposit jangan ditimpa ke akun uang muka - Payment Entry lain tetap jalan bawaan."""
		account = get_deposit_account(self.company, throw=False) if self.company else None
		if account and self.party_account == account and self.docstatus == 0 and self.custom_deposit_purchase_order:
			self.book_advance_payments_in_separate_party_account = False
			self.is_opening = "No"
			return

		super().set_liability_account()


def get_deposit_account(company, throw=True):
	account = frappe.get_cached_value("Company", company, "custom_vendor_deposit_account")
	if not account and throw:
		frappe.throw(
			_("Set the Vendor Deposit Account in Company {0} first.").format(frappe.bold(company)),
			title=_("Vendor Deposit"),
		)
	return account


def get_paid(purchase_order, exclude=None):
	"""Deposit order ini yang udah dibayar lewat Payment Entry submitted (mata uang perusahaan)."""
	filters = {PO_FIELD: purchase_order, "docstatus": 1}
	if exclude:
		filters["name"] = ["!=", exclude]
	return sum(
		flt(row.base_received_amount)
		for row in frappe.get_all("Payment Entry", filters=filters, fields=["base_received_amount"])
	)


def get_returned(purchase_order, exclude=None):
	"""Deposit order ini yang udah dibalikin lewat Journal Entry submitted: kredit - debit akun
	deposit di jurnal yang nyimpen nomor PO-nya (mata uang perusahaan)."""
	entry = frappe.qb.DocType("Journal Entry")
	row = frappe.qb.DocType("Journal Entry Account")
	query = (
		frappe.qb.from_(row)
		.join(entry)
		.on(entry.name == row.parent)
		.select(row.account, row.credit, row.debit, entry.company)
		.where((entry[PO_FIELD] == purchase_order) & (entry.docstatus == 1))
	)
	if exclude:
		query = query.where(entry.name != exclude)

	return sum(
		flt(r.credit) - flt(r.debit)
		for r in query.run(as_dict=True)
		if r.account == get_deposit_account(r.company, throw=False)
	)


def get_status(amount, paid, returned):
	if returned > TOLERANCE:
		return RETURNED if returned + TOLERANCE >= paid else PARTLY_RETURNED
	if paid > TOLERANCE:
		return PARTLY_PAID if paid + TOLERANCE < amount else PAID
	return UNPAID if amount > TOLERANCE else None


def refresh_deposit(purchase_order):
	"""Deposit Paid, Deposit Returned, dan Deposit Status di PO dihitung ulang dari PE & JE-nya."""
	amount = flt(frappe.db.get_value("Purchase Order", purchase_order, "custom_deposit_amount"))
	paid = get_paid(purchase_order)
	returned = get_returned(purchase_order)
	frappe.db.set_value(
		"Purchase Order",
		purchase_order,
		{
			"custom_deposit_paid": paid,
			"custom_deposit_returned": returned,
			STATUS_FIELD: get_status(amount, paid, returned),
		},
	)


# ---------------------------------------------------------------------------------------------
# Tombol Pay Deposit di Purchase Order
# ---------------------------------------------------------------------------------------------


@frappe.whitelist()
def make_deposit_payment(purchase_order):
	"""Payment Entry deposit (belum disimpan) buat dibuka di form."""
	order = frappe.get_doc("Purchase Order", purchase_order)
	order.check_permission("read")

	if order.docstatus != 1:
		frappe.throw(_("Submit the Purchase Order first."))

	remaining = flt(order.get("custom_deposit_amount")) - get_paid(order.name)
	if remaining <= TOLERANCE:
		frappe.throw(_("The deposit of {0} is already fully paid.").format(order.name))

	from erpnext.accounts.doctype.journal_entry.journal_entry import get_default_bank_cash_account

	deposit_account = get_deposit_account(order.company)
	bank = get_default_bank_cash_account(order.company, "Bank") or {}
	currency = frappe.get_cached_value("Company", order.company, "default_currency")

	doc = frappe.new_doc("Payment Entry")
	doc.update(
		{
			"payment_type": "Pay",
			"company": order.company,
			"posting_date": today(),
			"party_type": "Supplier",
			"party": order.supplier,
			"party_name": order.supplier_name,
			PO_FIELD: order.name,
			"paid_from": bank.get("account"),
			"paid_from_account_currency": bank.get("account_currency") or currency,
			"paid_to": deposit_account,
			"paid_to_account_currency": currency,
			"paid_amount": remaining,
			"received_amount": remaining,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"project": order.get("project"),
			"cost_center": order.get("cost_center"),
			"remarks": _("Deposit for Purchase Order {0}").format(order.name),
		}
	)
	# party_account dibaca dari paid_to (akun deposit), jadi set_missing_values gak nimpa pakai
	# akun hutang supplier
	doc.setup_party_account_field()
	doc.set_missing_values()
	return doc.as_dict()


# ---------------------------------------------------------------------------------------------
# Hook
# ---------------------------------------------------------------------------------------------


def validate_deposit_payment(doc, method=None):
	"""Hook `validate` Payment Entry: Payment Entry deposit harus nyocok sama PO-nya."""
	if not doc.get(PO_FIELD):
		return

	order = frappe.db.get_value(
		"Purchase Order",
		doc.get(PO_FIELD),
		["supplier", "company", "docstatus", "custom_deposit_amount"],
		as_dict=True,
	)
	if not order or order.docstatus != 1:
		frappe.throw(_("Purchase Order {0} must be submitted.").format(doc.get(PO_FIELD)))

	if doc.payment_type != "Pay" or doc.party_type != "Supplier" or doc.party != order.supplier:
		frappe.throw(_("A deposit payment must be a Pay to supplier {0}.").format(frappe.bold(order.supplier)))
	if doc.company != order.company:
		frappe.throw(_("Purchase Order {0} belongs to another company.").format(doc.get(PO_FIELD)))

	account = get_deposit_account(doc.company)
	if doc.paid_to != account:
		frappe.throw(_("The account paid to must be the Vendor Deposit Account {0}.").format(frappe.bold(account)))
	if doc.get("references"):
		frappe.throw(
			_("A deposit payment cannot have references: a deposit is not an advance for the goods."),
			title=_("Vendor Deposit"),
		)
	if doc.get("taxes") or doc.get("deductions"):
		frappe.throw(_("A deposit payment has no taxes or deductions."), title=_("Vendor Deposit"))

	paid = get_paid(doc.get(PO_FIELD), exclude=doc.name) + flt(doc.base_received_amount)
	if paid > flt(order.custom_deposit_amount) + TOLERANCE:
		frappe.throw(
			_("Total deposit paid for {0} would be {1}, more than its Deposit Amount {2}.").format(
				doc.get(PO_FIELD),
				frappe.format(paid, {"fieldtype": "Currency"}),
				frappe.format(order.custom_deposit_amount, {"fieldtype": "Currency"}),
			),
			title=_("Vendor Deposit"),
		)


def update_deposit_paid(doc, method=None):
	"""Hook `on_submit` / `on_cancel` Payment Entry & Journal Entry: angka + status deposit di PO
	dihitung ulang.

	Link ke PE / JE deposit-nya sendiri ditampilin di form lewat JS (indikator di
	`public/js/vendor_deposit.js`), bukan field.
	"""
	if doc.get(PO_FIELD):
		refresh_deposit(doc.get(PO_FIELD))


def block_cancel_after_return(doc, method=None):
	"""Hook `before_cancel` Payment Entry: PE deposit gak bisa dibatalin kalau sisa yang dibayar jadi
	lebih kecil dari yang udah dibalikin - batalin jurnal Return Deposit-nya dulu."""
	if not doc.get(PO_FIELD):
		return

	returned = get_returned(doc.get(PO_FIELD))
	if get_paid(doc.get(PO_FIELD), exclude=doc.name) + TOLERANCE < returned:
		frappe.throw(
			_("{0} of the deposit for {1} is already returned. Cancel the Return Deposit Journal Entry first.").format(
				frappe.format(returned, {"fieldtype": "Currency"}), doc.get(PO_FIELD)
			),
			title=_("Vendor Deposit"),
		)


def validate_deposit_amount(doc, method=None):
	"""Hook PO: Deposit Amount gak boleh minus, dan setelah submit gak boleh di bawah yang udah dibayar.
	Deposit Status ikut di-set dari situ."""
	amount = flt(doc.get("custom_deposit_amount"))
	if amount < 0:
		frappe.throw(_("Deposit Amount cannot be negative."))

	if doc.docstatus == 1:
		paid = get_paid(doc.name)
		if amount < paid - TOLERANCE:
			frappe.throw(
				_("Deposit Amount cannot be less than the deposit already paid ({0}).").format(
					frappe.format(paid, {"fieldtype": "Currency"})
				)
			)
		returned = get_returned(doc.name)
	else:
		# draft (termasuk hasil amend/duplikat): belum ada PE / JE deposit yang bisa nempel
		paid = returned = 0
		doc.custom_deposit_paid = 0
		doc.custom_deposit_returned = 0

	doc.set(STATUS_FIELD, get_status(amount, paid, returned))


# ---------------------------------------------------------------------------------------------
# Tombol Return Deposit di Purchase Order
# ---------------------------------------------------------------------------------------------


@frappe.whitelist()
def make_deposit_return(purchase_order, amount, return_to, account=None, purchase_invoice=None, posting_date=None):
	"""Draft Journal Entry pengembalian deposit, balikin namanya.

	Kalau PO-nya masih punya draft Return Deposit, draft itu yang dibalikin - gak dibikin dobel.
	"""
	order = frappe.get_doc("Purchase Order", purchase_order)
	order.check_permission("read")
	frappe.has_permission("Journal Entry", "create", throw=True)

	existing = frappe.db.get_value("Journal Entry", {PO_FIELD: order.name, "docstatus": 0}, "name")
	if existing:
		return {"journal_entry": existing, "existing": 1}

	entry = build_deposit_return(order, flt(amount), return_to, account, purchase_invoice, posting_date)
	entry.insert()

	return {"journal_entry": entry.name, "existing": 0}


def build_deposit_return(order, amount, return_to, account=None, purchase_invoice=None, posting_date=None):
	if order.docstatus != 1:
		frappe.throw(_("Submit the Purchase Order first."))

	remaining = get_paid(order.name) - get_returned(order.name)
	if remaining <= TOLERANCE:
		frappe.throw(_("No paid deposit left to return for {0}.").format(order.name), title=_("Vendor Deposit"))
	if amount <= 0 or amount > remaining + TOLERANCE:
		frappe.throw(
			_("Return amount must be more than 0 and at most the remaining deposit {0}.").format(
				frappe.format(remaining, {"fieldtype": "Currency"})
			),
			title=_("Vendor Deposit"),
		)

	currency = frappe.get_cached_value("Company", order.company, "default_currency")
	cost_center = order.get("cost_center") or frappe.get_cached_value("Company", order.company, "cost_center")
	common = {"cost_center": cost_center, "project": order.get("project")}

	entry = frappe.new_doc("Journal Entry")
	entry.company = order.company
	entry.posting_date = posting_date or today()
	entry.set(PO_FIELD, order.name)

	if return_to == RETURN_TO_BANK:
		account_type = frappe.get_cached_value("Account", account, "account_type") if account else None
		if account_type not in ("Bank", "Cash"):
			frappe.throw(_("Select a Bank or Cash account."), title=_("Vendor Deposit"))
		check_company_currency(account, currency)

		entry.voucher_type = "Bank Entry" if account_type == "Bank" else "Cash Entry"
		if account_type == "Bank":
			# Bank Entry wajib Reference No & Date - diisi nomor PO, bisa diganti no. transfer
			entry.cheque_no = order.name
			entry.cheque_date = entry.posting_date
		entry.append("accounts", {"account": account, "debit_in_account_currency": amount, **common})
		entry.user_remark = _("Return Deposit Purchase Order {0} ({1})").format(order.name, order.supplier_name)

	elif return_to == RETURN_TO_INVOICE:
		invoice = get_return_invoice(order, purchase_invoice, amount)
		check_company_currency(invoice.credit_to, currency)

		entry.voucher_type = "Journal Entry"
		entry.append(
			"accounts",
			{
				"account": invoice.credit_to,
				"party_type": "Supplier",
				"party": order.supplier,
				"debit_in_account_currency": amount,
				"reference_type": "Purchase Invoice",
				"reference_name": invoice.name,
				**common,
			},
		)
		entry.user_remark = _("Return Deposit Purchase Order {0} dipotong dari tagihan {1}").format(
			order.name, invoice.bill_no or invoice.name
		)

	else:
		frappe.throw(_("Choose where the deposit is returned to."), title=_("Vendor Deposit"))

	entry.append(
		"accounts",
		{
			"account": get_deposit_account(order.company),
			# party ikut kecatat di GL akun deposit, sama kayak waktu bayar (PE)
			"party_type": "Supplier",
			"party": order.supplier,
			"credit_in_account_currency": amount,
			**common,
		},
	)
	return entry


def get_return_invoice(order, purchase_invoice, amount):
	"""Purchase Invoice tempat deposit dipotong: supplier & company sama, submitted, outstanding cukup."""
	if not purchase_invoice:
		frappe.throw(_("Select the Purchase Invoice to deduct the deposit from."), title=_("Vendor Deposit"))

	invoice = frappe.db.get_value(
		"Purchase Invoice",
		purchase_invoice,
		["name", "supplier", "company", "docstatus", "credit_to", "outstanding_amount", "bill_no", "is_return"],
		as_dict=True,
	)
	if (
		not invoice
		or invoice.docstatus != 1
		or invoice.is_return
		or invoice.supplier != order.supplier
		or invoice.company != order.company
	):
		frappe.throw(
			_("Purchase Invoice {0} must be a submitted invoice of supplier {1}.").format(
				purchase_invoice, frappe.bold(order.supplier)
			),
			title=_("Vendor Deposit"),
		)
	if amount > flt(invoice.outstanding_amount) + TOLERANCE:
		frappe.throw(
			_("Return amount is more than the outstanding of {0} ({1}).").format(
				invoice.name, frappe.format(invoice.outstanding_amount, {"fieldtype": "Currency"})
			),
			title=_("Vendor Deposit"),
		)
	return invoice


def check_company_currency(account, currency):
	if frappe.get_cached_value("Account", account, "account_currency") != currency:
		frappe.throw(
			_("Account {0} must be in company currency {1}.").format(frappe.bold(account), currency),
			title=_("Vendor Deposit"),
		)


def validate_deposit_return(doc, method=None):
	"""Hook `validate` Journal Entry: jurnal Return Deposit harus nyocok sama PO-nya, dan totalnya
	gak boleh lewat deposit yang udah dibayar."""
	if not doc.get(PO_FIELD):
		return

	order = frappe.db.get_value(
		"Purchase Order", doc.get(PO_FIELD), ["supplier", "company", "docstatus"], as_dict=True
	)
	if not order or order.docstatus != 1:
		frappe.throw(_("Purchase Order {0} must be submitted.").format(doc.get(PO_FIELD)))
	if doc.company != order.company:
		frappe.throw(_("Purchase Order {0} belongs to another company.").format(doc.get(PO_FIELD)))

	account = get_deposit_account(doc.company)
	rows = [row for row in doc.accounts if row.account == account]
	if any(row.party_type != "Supplier" or row.party != order.supplier for row in rows):
		frappe.throw(
			_("Rows with the Vendor Deposit Account {0} must have party Supplier {1}.").format(
				frappe.bold(account), frappe.bold(order.supplier)
			),
			title=_("Vendor Deposit"),
		)

	amount = sum(flt(row.credit) - flt(row.debit) for row in rows)
	if amount <= TOLERANCE:
		frappe.throw(
			_("A Return Deposit Journal Entry must credit the Vendor Deposit Account {0}.").format(frappe.bold(account)),
			title=_("Vendor Deposit"),
		)

	paid = get_paid(doc.get(PO_FIELD))
	returned = get_returned(doc.get(PO_FIELD), exclude=doc.name)
	if returned + amount > paid + TOLERANCE:
		frappe.throw(
			_("Total deposit returned for {0} would be {1}, more than the deposit paid {2}.").format(
				get_link_to_form("Purchase Order", doc.get(PO_FIELD)),
				frappe.format(returned + amount, {"fieldtype": "Currency"}),
				frappe.format(paid, {"fieldtype": "Currency"}),
			),
			title=_("Vendor Deposit"),
		)
