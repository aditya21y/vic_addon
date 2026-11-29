"""PPN atas uang muka (alur Advance Invoice / Payment Request): sisa logika buat dokumen lama.

Dulu PPN di Advance Invoice dialihin ke akun penampung "PPN Masukan Belum Ditagih" (setting
*Enable PPN DP Pembelian / Penjualan* di Company), terus dipindah ke akun aslinya lewat Journal Entry
waktu Payment Entry DP-nya disubmit. Alur Advance Invoice udah gak dipakai (DP pakai Invoice DP / Item
DP) dan setting Company-nya udah dibuang (patch `drop_dp_ppn_settings`), jadi gak ada lagi PPN yang
dialihin.

Yang disisain cuma pemindahan saldonya: Payment Entry yang baris pajaknya *udah terlanjur* dialihin
(nyimpen akun asli di `custom_original_account_head`) tetap dibikinin jurnal pemindahan waktu submit,
dan jurnalnya ikut dibatalin kalau Payment Entry-nya dibatalin.
"""

import frappe
from frappe import _
from frappe.utils import flt

ORIGINAL_ACCOUNT_FIELD = "custom_original_account_head"


def make_vat_reclass_entry(doc, method=None):
	"""Hook `on_submit` Payment Entry: pindahin PPN dari akun penampung ke akun aslinya."""
	rows = get_reclass_rows(doc)
	if not rows:
		return

	entry = frappe.new_doc("Journal Entry")
	entry.voucher_type = "Journal Entry"
	entry.company = doc.company
	entry.posting_date = doc.posting_date
	entry.custom_dp_ppn_payment_entry = doc.name
	entry.user_remark = _("PPN uang muka dipindahkan dari akun penampung, mengikuti {0}").format(
		doc.name
	)

	# DP pembelian: PPN-nya tadi didebit ke akun penampung, jadi sekarang penampungnya dikredit.
	# DP penjualan kebalikannya - PPN keluaran dikredit duluan, penampungnya yang didebit.
	from_holding_is_credit = doc.payment_type == "Pay"

	for account, holding, amount, cost_center in rows:
		entry.append(
			"accounts",
			{
				"account": account if from_holding_is_credit else holding,
				"debit_in_account_currency": amount,
				"cost_center": cost_center,
				"reference_type": "Payment Entry",
				"reference_name": doc.name,
			},
		)
		entry.append(
			"accounts",
			{
				"account": holding if from_holding_is_credit else account,
				"credit_in_account_currency": amount,
				"cost_center": cost_center,
				"reference_type": "Payment Entry",
				"reference_name": doc.name,
			},
		)

	entry.flags.ignore_permissions = True
	entry.insert()
	entry.submit()

	frappe.msgprint(
		_("PPN uang muka dipindahkan lewat Journal Entry {0}").format(
			frappe.utils.get_link_to_form("Journal Entry", entry.name)
		),
		title=_("PPN Uang Muka"),
		indicator="green",
	)


def get_reclass_rows(doc):
	"""Baris pajak yang akunnya pernah dialihin: (akun asli, akun penampung, nilai, cost center).

	Yang dipakai jejak di barisnya sendiri, bukan centangan di company. Kalau centangannya
	dimatiin setelah DP kebayar, saldonya tetap nyangkut di akun penampung dan tetap harus
	dipindahin.
	"""
	rows = []

	for tax in doc.get("taxes") or []:
		original = tax.get(ORIGINAL_ACCOUNT_FIELD)
		amount = flt(tax.get("base_tax_amount"))

		if not original or original == tax.account_head or not amount:
			continue

		rows.append((original, tax.account_head, abs(amount), tax.get("cost_center")))

	return rows


def cancel_vat_reclass_entry(doc, method=None):
	"""Hook `on_cancel` Payment Entry: jurnal pemindahan PPN-nya ikut dibatalin."""
	names = frappe.get_all(
		"Journal Entry",
		filters={"custom_dp_ppn_payment_entry": doc.name, "docstatus": 1},
		pluck="name",
	)

	for name in names:
		entry = frappe.get_doc("Journal Entry", name)
		entry.flags.ignore_permissions = True
		entry.cancel()
