"""Retensi di Sales Invoice & Purchase Invoice: ditahan otomatis di invoice progress, ditagih balik di
invoice retensi.

Retensi = sisa bayar yang ditahan customer padahal barang udah dikirim penuh (mis. termin SO
"dp 20%, 75% progress, 5% retensi"). Alurnya, bareng skema DP Item (`dp_item_invoice.py`):

	1. Invoice DP       centang Is DP Invoice                       -> DPP 20%
	2. Invoice progress centang Is Progress Invoice + pilih termin  -> barang penuh, baris RETENSI
	                    minus 5% x DPP barang ketambah sendiri, DP ditarik ke tabel DP Invoices
	3. Invoice retensi  centang Is Retention Invoice + pilih SO     -> satu baris RETENSI plus senilai
	                    retensi yang ditahan & belum ditagih, sisa DP dibalik semua

Baris RETENSI pakai akun neraca **Piutang Retensi** (bukan Penjualan): penjualan tetap diakui penuh
waktu barang dikirim, PPN & faktur ngikut tagihan, dan sisa retensi = saldo akun itu.

Pembelian sama persis, arahnya kebalik: retensi yang kita tahan ke supplier pakai akun **Hutang
Retensi** (kewajiban), dari termin retensi di Payment Schedule PO. Invoice retensinya dibikin dari
tombol Create > Retention Invoice di Purchase Order.

Persen retensi diambil dari baris Payment Schedule SO yang termin-nya retensi: Payment Term-nya
dicentang *Is Retention*, atau namanya/deskripsinya mengandung "retensi"/"retention".

ERPNext nolak rate minus kecuali *Allow Negative rates for Items* nyala di Selling Settings (SI) /
Buying Settings (PI) - setelan global, gak bisa per baris. Karena itu di sini ada penjaga sendiri: yang boleh minus cuma baris
RETENSI di invoice progress.
"""

import frappe
from frappe import _
from frappe.utils import flt

from vic_addon.vic.dp_item_invoice import TOLERANCE, get_link, get_term_row, validate_term_not_used

RETENTION_WORDS = ("retensi", "retention")

# invoice doctype -> sisi-nya
SIDES = {
	"Sales Invoice": frappe._dict(
		order_doctype="Sales Order",
		order_field="sales_order",
		party_field="customer",
		item_account="income_account",
		account_field="custom_retention_account",
		account_label="Piutang Retensi",
	),
	"Purchase Invoice": frappe._dict(
		order_doctype="Purchase Order",
		order_field="purchase_order",
		party_field="supplier",
		item_account="expense_account",
		account_field="custom_purchase_retention_account",
		account_label="Hutang Retensi",
	),
}
INVOICE_OF_ORDER = {side.order_doctype: doctype for doctype, side in SIDES.items()}


# ---------------------------------------------------------------------------------------------
# Hook
# ---------------------------------------------------------------------------------------------


def set_retention(doc, method=None):
	"""Hook `before_validate` SI/PI: susun baris RETENSI buat invoice progress / retensi."""
	if doc.docstatus != 0:
		return

	flags = [doc.get("custom_is_dp"), doc.get("custom_is_progress"), doc.get("custom_is_retention")]
	if sum(1 for flag in flags if flag) > 1:
		frappe.throw(_("Pick only one of Is DP Invoice, Is Progress Invoice, or Is Retention Invoice."))

	if doc.get("custom_is_progress"):
		set_progress_invoice(doc)
	elif doc.get("custom_is_retention"):
		set_retention_invoice(doc)


def validate_negative_rates(doc, method=None):
	"""Hook `validate` SI/PI: rate minus cuma boleh di baris RETENSI invoice progress."""
	if doc.get("is_return"):
		return

	item = get_settings(doc.company, doc.doctype, throw=False).item
	for row in doc.get("items") or []:
		if flt(row.rate) >= 0:
			continue
		if not (item and row.item_code == item and doc.get("custom_is_progress")):
			frappe.throw(
				_("Row #{0}: rate of {1} cannot be negative. Only the retention line of a Progress Invoice can be.").format(
					row.idx, frappe.bold(row.item_code)
				),
				title=_("Negative Rate"),
			)


def block_cancel_of_billed_retention(doc, method=None):
	"""Hook `before_cancel`: invoice progress yang retensinya udah ditagih gak boleh dicancel duluan."""
	if not (doc.get("custom_is_progress") and doc.get("custom_dp_order")):
		return

	settings = get_settings(doc.company, doc.doctype, throw=False)
	if not settings.item:
		return

	order = doc.custom_dp_order
	withheld_here = -sum(flt(row.amount) for row in doc.items if row.item_code == settings.item)
	remaining = get_withheld(order, settings.item, doc.doctype) - get_billed(order, settings.item, doctype=doc.doctype)
	if withheld_here > remaining + TOLERANCE:
		frappe.throw(
			_("The retention of {0} is already billed in {1}. Cancel the retention invoice first.").format(
				order,
				", ".join(get_link(doc.doctype, name) for name in get_retention_invoices(order, doc.doctype)),
			),
			title=_("Retention Already Billed"),
		)


# ---------------------------------------------------------------------------------------------
# Invoice progress
# ---------------------------------------------------------------------------------------------


def set_progress_invoice(doc):
	side = SIDES[doc.doctype]
	settings = get_settings(doc.company, doc.doctype)

	orders = {
		row.get(side.order_field)
		for row in doc.items
		if row.get(side.order_field) and row.item_code != settings.item
	}
	if len(orders) != 1:
		frappe.throw(_("A Progress Invoice must bill items from exactly one {0}.").format(_(side.order_doctype)))

	order = frappe.get_doc(side.order_doctype, orders.pop())
	doc.custom_dp_order = order.name

	# termin yang ditagih: wajib baris schedule SO yang bukan termin retensi
	term = get_term_row(order, doc.get("custom_progress_term"))
	if is_retention_term(term):
		frappe.throw(_("Pick the progress term, not the retention term, in Progress Term."))
	# termin yang udah ditagih invoice DP gak boleh dipilih lagi (progress lain boleh - kirim bertahap)
	validate_term_not_used(doc, order, term, allow_progress=True)

	rows = [row for row in doc.items if row.item_code != settings.item]
	percent = get_retention_percent(order)
	# qty x rate, bukan `amount`: di before_validate kolom amount belum dihitung ulang kalau qty diubah
	base = sum(flt(row.qty) * flt(row.rate) for row in rows if row.get(side.order_field) == order.name)
	amount = flt(base * percent / 100, doc.precision("net_total"))

	doc.set("items", rows)
	if amount:
		append_retention_row(doc, settings, -amount, percent, order.name)

	# disimpan pertama kali dengan tabel DP masih kosong -> DP order ini ditarik otomatis (porsi
	# default, masih bisa diedit sesudahnya)
	if doc.is_new() and not doc.get("custom_dp_allocations"):
		from vic_addon.vic.dp_item_invoice import get_default_allocations

		for row in get_default_allocations(doc):
			doc.append("custom_dp_allocations", row)


# ---------------------------------------------------------------------------------------------
# Invoice retensi
# ---------------------------------------------------------------------------------------------


def set_retention_invoice(doc):
	side = SIDES[doc.doctype]
	settings = get_settings(doc.company, doc.doctype)

	if not doc.get("custom_dp_order"):
		frappe.throw(_("Select the {0} whose retention is billed.").format(_(side.order_doctype)))

	order = frappe.get_doc(side.order_doctype, doc.custom_dp_order)
	party = doc.get(side.party_field)
	if order.docstatus != 1 or order.get(side.party_field) != party or order.company != doc.company:
		frappe.throw(_("{0} must be a submitted {1} of {2}.").format(order.name, _(side.order_doctype), party))

	remaining = get_withheld(order.name, settings.item, doc.doctype) - get_billed(
		order.name, settings.item, exclude=doc.name, doctype=doc.doctype
	)
	remaining = flt(remaining, doc.precision("net_total"))
	if remaining <= TOLERANCE:
		frappe.throw(
			_("There is no unbilled retention left for {0}.").format(order.name), title=_("No Retention Left")
		)

	doc.set("items", [])
	append_retention_row(doc, settings, remaining, get_retention_percent(order), order.name, link_order=True)

	# pajaknya ngikut order kalau invoice-nya belum punya (baris pajak pembelian juga bawa
	# Add/Deduct & kategori-nya)
	if not doc.get("taxes") and order.get("taxes"):
		doc.taxes_and_charges = order.taxes_and_charges
		fields = ["charge_type", "account_head", "description", "rate", "cost_center", "included_in_print_rate"]
		if doc.doctype == "Purchase Invoice":
			fields += ["category", "add_deduct_tax"]
		for tax in order.taxes:
			if tax.charge_type == "Actual":
				continue
			doc.append("taxes", {field: tax.get(field) for field in fields})

	doc.payment_terms_template = None
	doc.set("payment_schedule", [])
	if doc.meta.has_field("update_stock"):
		doc.update_stock = 0

	# sisa DP order ini dibalik di invoice retensi (dokumen baru yang tabelnya masih kosong) - maksimal
	# senilai retensinya, biar tagihannya gak minus kalau DP-nya belum habis kebalik di invoice progress
	if doc.is_new() and not doc.get("custom_dp_allocations"):
		from vic_addon.vic.dp_item_invoice import compute_row_totals, get_default_allocations, get_dp_rate

		# `remaining` di mata uang invoice, Allocated di base (kurs DP-nya) - dikonversi per DP
		room = remaining
		for row in get_default_allocations(doc):
			rate = get_dp_rate(doc.doctype, row["dp_invoice"])
			allocated = min(flt(row["allocated_amount"]), room * rate)
			if allocated <= TOLERANCE:
				break
			row["allocated_amount"] = flt(allocated, 2)
			row.update(compute_row_totals(row["dp_invoice"], doc.doctype, row["allocated_amount"]))
			doc.append("custom_dp_allocations", row)
			room -= allocated / rate

	# Kalau ada DP yang dibalik di sini, pembulatan grand total dimatiin: DP yang dibalik ikut angka
	# persis (mis. 2.830,50), jadi tagihannya juga harus persis - kalau dibulatin jadi 2.830, DP-nya
	# kelebihan 0,50 dan invoice-nya ditolak.
	if doc.get("custom_dp_allocations"):
		doc.disable_rounded_total = 1

	warn_unreversed_dp(doc, order.name)


def warn_unreversed_dp(doc, order):
	"""Invoice retensi biasanya tagihan terakhir order-nya: kalau masih ada DP yang belum dibalik,
	kasih tau - DP itu masih nyangkut di akun uang muka dan tagihannya bakal kebayar dobel."""
	from vic_addon.vic.dp_item_invoice import get_allocated_elsewhere, get_dp_invoices, get_dp_rate

	# dihitung di mata uang invoice (DP valas dikonversi pakai kurs DP-nya sendiri)
	allocated_here = {row.dp_invoice: flt(row.allocated_amount) for row in doc.get("custom_dp_allocations") or []}
	left = 0
	for dp in get_dp_invoices(doc.doctype, order, submitted_only=True):
		base_left = (
			flt(dp.base_net_total)
			- get_allocated_elsewhere(doc.doctype, dp.name, doc.name)
			- allocated_here.get(dp.name, 0)
		)
		left += base_left / get_dp_rate(doc.doctype, dp.name)
	left = flt(left, 2)
	if left > TOLERANCE:
		frappe.msgprint(
			_("DP of {0} still has {1} (DPP) not reversed after this invoice. Reverse it in a progress invoice, otherwise it is paid twice.").format(
				order, frappe.utils.fmt_money(left, currency=doc.currency)
			),
			title=_("DP Not Fully Reversed"),
			indicator="orange",
		)


# ---------------------------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------------------------


def append_retention_row(doc, settings, amount, percent, order, link_order=False):
	side = SIDES[doc.doctype]
	item = frappe.get_cached_doc("Item", settings.item)
	doc.append(
		"items",
		{
			"item_code": item.name,
			"item_name": item.item_name,
			"description": _("Retensi {0}% - {1}").format(frappe.format(percent, {"fieldtype": "Float"}), order),
			"qty": 1,
			"uom": item.stock_uom,
			"stock_uom": item.stock_uom,
			"conversion_factor": 1,
			"price_list_rate": 0,
			"discount_percentage": 0,
			"discount_amount": 0,
			"rate": amount,
			side.item_account: settings.account,
			"cost_center": doc.get("cost_center") or frappe.get_cached_value("Company", doc.company, "cost_center"),
			# invoice retensi: biar muncul di tab Connections SO-nya (cuma link, so_detail tetap kosong).
			# Baris RETENSI minus di invoice progress gak di-link - invoice-nya udah nempel lewat baris
			# barangnya, dan DPP baris yang nempel SO dipakai ngitung porsi DP yang dibalik.
			# SO Closed / On Hold gak di-link: ERPNext nolak invoice yang barisnya nunjuk SO begitu,
			# padahal retensi bisa aja ditagih jauh sesudah SO-nya ditutup.
			side.order_field: order if link_order and is_linkable_order(order, side.order_doctype) else None,
		},
	)


def is_linkable_order(order, order_doctype="Sales Order"):
	return frappe.db.get_value(order_doctype, order, "status") not in ("Closed", "On Hold")


def get_settings(company, doctype="Sales Invoice", throw=True):
	side = SIDES[doctype]
	values = frappe.get_cached_value(
		"Company", company, ["custom_retention_item", side.account_field], as_dict=True
	) or frappe._dict()
	settings = frappe._dict(item=values.custom_retention_item, account=values.get(side.account_field))

	if throw and not (settings.item and settings.account):
		frappe.throw(
			_("Set the Retention Item and the {0} account in Company {1} first.").format(
				side.account_label, frappe.bold(company)
			),
			title=_("Retention Not Set Up"),
		)
	return settings


def is_retention_term(row):
	if row.get("payment_term") and frappe.get_cached_value("Payment Term", row.payment_term, "custom_is_retention"):
		return True
	text = " ".join(filter(None, [row.get("payment_term"), row.get("description")])).lower()
	return any(word in text for word in RETENTION_WORDS)


def get_retention_percent(order):
	return sum(flt(row.invoice_portion) for row in order.get("payment_schedule") or [] if is_retention_term(row))


def get_withheld(order, item, doctype="Sales Invoice"):
	"""Retensi yang ditahan di invoice progress submitted order ini (angka positif)."""
	return -flt(_sum_retention_rows(order, item, "custom_is_progress", doctype=doctype))


def get_billed(order, item, exclude=None, doctype="Sales Invoice"):
	"""Retensi yang udah ditagih di invoice retensi submitted order ini."""
	return flt(_sum_retention_rows(order, item, "custom_is_retention", exclude, doctype))


def _sum_retention_rows(order, item, flag, exclude=None, doctype="Sales Invoice"):
	row = frappe.qb.DocType(f"{doctype} Item")
	invoice = frappe.qb.DocType(doctype)
	query = (
		frappe.qb.from_(row)
		.inner_join(invoice)
		.on(invoice.name == row.parent)
		.select(frappe.query_builder.functions.Sum(row.amount))
		.where(
			(row.item_code == item)
			& (invoice.docstatus == 1)
			& (invoice[flag] == 1)
			& (invoice.custom_dp_order == order)
		)
	)
	if exclude:
		query = query.where(invoice.name != exclude)
	result = query.run()
	return flt(result[0][0]) if result else 0


def get_retention_invoices(order, doctype="Sales Invoice"):
	return frappe.get_all(
		doctype,
		filters={"custom_is_retention": 1, "custom_dp_order": order, "docstatus": 1},
		pluck="name",
	)


@frappe.whitelist()
def get_progress_terms(order, invoice=None, order_doctype="Sales Order"):
	"""Pilihan Progress Term buat form: baris schedule order selain termin retensi dan selain termin
	yang udah ditagih invoice DP."""
	if order_doctype not in INVOICE_OF_ORDER:
		frappe.throw(_("Invalid order type."))
	order_doc = frappe.get_doc(order_doctype, order)
	order_doc.check_permission("read")

	from vic_addon.vic.dp_item_invoice import get_term_label, get_used_terms

	dp_terms = {
		idx
		for idx, rows in get_used_terms(order, exclude=invoice, doctype=INVOICE_OF_ORDER[order_doctype]).items()
		if any(row.kind == "dp" for row in rows)
	}

	return [
		{"label": get_term_label(row), "portion": flt(row.invoice_portion)}
		for row in order_doc.get("payment_schedule") or []
		if not is_retention_term(row) and row.idx not in dp_terms
	]


# ---------------------------------------------------------------------------------------------
# Tombol Create > Retention Invoice di Sales Order
# ---------------------------------------------------------------------------------------------
#
# SO yang barangnya udah ketagih semua (% Billed 100) gak bisa bikin Sales Invoice lewat mapper
# bawaan, dan SI baru yang Items-nya kosong ditolak form (Items wajib). Jadi invoice retensinya
# dibikin dari sini: dokumennya udah keisi baris RETENSI, pajak, dan sisa DP sebelum dibuka.


@frappe.whitelist()
def get_unbilled_retention(sales_order=None, purchase_order=None):
	"""Retensi order ini yang udah ditahan di invoice progress tapi belum ditagih."""
	order_doctype, name = ("Purchase Order", purchase_order) if purchase_order else ("Sales Order", sales_order)
	doctype = INVOICE_OF_ORDER[order_doctype]
	order = frappe.get_doc(order_doctype, name)
	order.check_permission("read")

	settings = get_settings(order.company, doctype, throw=False)
	if not settings.item:
		return 0
	return flt(
		get_withheld(order.name, settings.item, doctype) - get_billed(order.name, settings.item, doctype=doctype), 2
	)


@frappe.whitelist()
def make_retention_invoice(source_name):
	"""Tombol Create > Retention Invoice di Sales Order."""
	return build_retention_invoice("Sales Order", source_name)


@frappe.whitelist()
def make_purchase_retention_invoice(source_name):
	"""Tombol Create > Retention Invoice di Purchase Order."""
	return build_retention_invoice("Purchase Order", source_name)


def build_retention_invoice(order_doctype, source_name):
	doctype = INVOICE_OF_ORDER[order_doctype]
	side = SIDES[doctype]
	order = frappe.get_doc(order_doctype, source_name)
	order.check_permission("read")

	doc = frappe.new_doc(doctype)
	doc.update(
		{
			side.party_field: order.get(side.party_field),
			"company": order.company,
			"currency": order.currency,
			"conversion_rate": order.conversion_rate,
			"project": order.get("project"),
			"cost_center": order.get("cost_center"),
			"custom_is_retention": 1,
			"custom_dp_order": order.name,
		}
	)
	price_list = "selling_price_list" if doctype == "Sales Invoice" else "buying_price_list"
	doc.set(price_list, order.get(price_list))
	doc.run_method("set_missing_values")
	set_retention_invoice(doc)
	doc.run_method("calculate_taxes_and_totals")
	return doc
