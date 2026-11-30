"""Naming series VIC: bulan ikut tanggal dokumen, reset bulanan / tahunan, amend pakai suffix `R`.

Frappe cuma punya variable `.YY.` / `.MM.` / `.YYYY.` yang selalu ambil tanggal HARI INI,
padahal nomor dokumen harusnya ikut tanggal dokumennya sendiri (posting date / transaction
date). Di sini ditambah variable baru lewat hook `naming_series_variables`:

	.MMYY.    -> 1126   (November 2026, dari tanggal dokumen)
	.YYMM.    -> 2611
	.YYYYMM.  -> 202611

Series VIC (`VIC_SERIES`) bentuknya `<PREFIX>-.MMYY.####` -> `VQ-11260001`. Jumlah digit diatur di
**VIC Naming Settings** (default 4); options + default naming_series tiap doctype ditulis ulang
dari sini (`apply_naming_series`) tiap migrate / setting disimpan.

Counter di tabel `Series` kuncinya prefix sebelum nomor (`VQ-1126`), jadi bawaannya kepisah per
bulan (reset bulanan). Doctype yang reset-nya tahunan: sebelum dinomorin, counter bulan itu
dinaikin ke nomor terakhir di tahun yang sama (semua bulan) - nomornya nyambung setahun penuh,
bulannya tetap kecetak.

Series dipilih otomatis waktu penamaan: retur pakai prefix `R` di depan (`RVDO-...`), Payment
Entry ngikut Payment Type (Receive JCI, Pay JCO, Internal Transfer JIT).

Buat dokumen amend, nomornya `VQ-11260001R1` (bukan `...-1` kayak default).
"""

import frappe
from frappe.model.naming import NamingSeries, parse_naming_series
from frappe.utils import cint, getdate, now_datetime

YEARLY = "Yearly"
MONTHLY = "Monthly"

# doctype -> (prefix, reset counter). Nomor: <prefix>-<MMYY><nomor urut>, contoh VQ-11260001
VIC_SERIES = {
	"Opportunity": ("VR", YEARLY),  # RFQ
	"Request for Quotation": ("VI", YEARLY),  # Inquiry
	"Costing": ("VC", YEARLY),
	"Quotation": ("VQ", YEARLY),
	"Sales Order": ("VPR", YEARLY),
	"Purchase Order": ("VPO", YEARLY),
	"Purchase Receipt": ("VPL", YEARLY),  # GR
	"Delivery Note": ("VDO", YEARLY),  # DO
	"Sales Invoice": ("JAR", YEARLY),  # dicetak INV- (Invoice) / KWT- (Kwitansi)
	"Purchase Invoice": ("JAP", MONTHLY),
	"Payment Entry": ("JCI", MONTHLY),  # prefix aslinya ngikut Payment Type, lihat di bawah
	"Journal Entry": ("JV", MONTHLY),
}
PAYMENT_ENTRY_PREFIX = {"Receive": "JCI", "Pay": "JCO", "Internal Transfer": "JIT"}
# retur: prefix-nya dikasih R di depan (RJAR, RJAP, RVDO, RVPL)
RETURN_DOCTYPES = ("Sales Invoice", "Purchase Invoice", "Delivery Note", "Purchase Receipt")
RETURN_PREFIX = "R"
DEFAULT_DIGITS = 4
SETTINGS_DOCTYPE = "VIC Naming Settings"

# Doctype yang pakai aturan naming di modul ini (sync counter + amend suffix R).
NAMING_DOCTYPES = (
	*VIC_SERIES,
	# di luar VIC_SERIES: tetap series lama (.YYMM., reset bulanan)
	"Supplier Quotation",
	"Material Request",
	"Stock Entry",
	"Stock Reconciliation",
	# VIC
	"Loan Memo",
)

# Field tanggal yang jadi acuan bulan. Diambil yang pertama ketemu di dokumen,
# jadi Delivery Note / Stock Entry ikut `posting_date`, Sales Order ikut `transaction_date`.
DATE_FIELDS = ("posting_date", "transaction_date", "date")

# Override kalau ada doctype yang field tanggalnya beda dari urutan di atas.
DATE_FIELD_OVERRIDES: dict[str, str] = {}

AMEND_SUFFIX = "R"


def get_naming_date(doc):
	"""Tanggal yang dipakai buat variable bulan/tahun di naming series."""
	override = getattr(frappe.local, "vic_naming_date", None)
	if override:
		return override

	if doc:
		fieldnames = (DATE_FIELD_OVERRIDES.get(doc.doctype),) if DATE_FIELD_OVERRIDES.get(doc.doctype) else DATE_FIELDS
		for fieldname in fieldnames:
			value = doc.get(fieldname)
			if value:
				return getdate(value)

	return now_datetime().date()


def parse_mmyy(doc, part=None):
	"""Variable `.MMYY.` -> contoh `1126` untuk November 2026."""
	return get_naming_date(doc).strftime("%m%y")


def parse_yymm(doc, part=None):
	"""Variable `.YYMM.` -> contoh `2502` untuk Februari 2025."""
	return get_naming_date(doc).strftime("%y%m")


def parse_yyyymm(doc, part=None):
	"""Variable `.YYYYMM.` -> contoh `202502`."""
	return get_naming_date(doc).strftime("%Y%m")


def sync_series_counter(doc, method=None):
	"""Samain counter `Series` dengan nomor terakhir yang beneran ada di bulan tersebut.

	Hook `before_naming`. Doctype yang reset tahunan: nomor terakhir dicari di semua bulan pada
	tahun dokumen. Normalnya counter di tabel `Series` udah bener, tapi kalau ada
	dokumen hasil import / migrasi (namanya diisi manual) counter-nya bisa ketinggalan dan
	bikin nomor duplikat. Ini mastiin nomor baru = nomor terakhir di bulan itu + 1.
	"""
	if doc.name or doc.get("amended_from"):
		return

	series = doc.get("naming_series")
	if not series:
		return

	prefix, digits = get_series_prefix(doc, series)
	if not prefix or not digits:
		return

	if get_reset(doc.doctype) == YEARLY:
		# counter bulan ini nyambung dari nomor terakhir di tahun yang sama
		prefixes = get_year_prefixes(doc, series)
		last_number = max(
			max(get_last_number_in_series(doc.doctype, key, digits) for key in prefixes),
			max(get_series_current(key) for key in prefixes),
		)
	else:
		last_number = get_last_number_in_series(doc.doctype, prefix, digits)

	if last_number > get_series_current(prefix):
		set_series_current(prefix, last_number)


def set_amended_name(doc, method=None):
	"""Kasih nomor dokumen amend pakai suffix `R`: `SAL-ORD-2502-00001R1`, `...R2`, dst.

	Hook `autoname`. Cuma jalan buat dokumen amend, dokumen baru tetap pakai naming series
	standar frappe. Biar bisa sampai sini, `Document Naming Settings` di-set `Default Naming`
	buat doctype ini lewat `setup_amend_naming_rule`.
	"""
	if doc.name or not doc.get("amended_from"):
		return

	base = doc.amended_from
	revision = 0

	if frappe.db.get_value(doc.doctype, doc.amended_from, "amended_from"):
		# amend dari dokumen yang udah pernah di-amend, lanjutin nomor revisinya
		previous_base, suffix, previous_revision = doc.amended_from.rpartition(AMEND_SUFFIX)
		if suffix and previous_revision.isdigit():
			base, revision = previous_base, cint(previous_revision)

	revision += 1
	while frappe.db.exists(doc.doctype, f"{base}{AMEND_SUFFIX}{revision}"):
		revision += 1

	doc.name = f"{base}{AMEND_SUFFIX}{revision}"


def setup_amend_naming_rule():
	"""Set `Default Naming` buat doctype di `NAMING_DOCTYPES` biar suffix `R` yang dipakai.

	Kalau aturannya `Amend Counter` (default frappe), frappe udah nentuin nama `...-1`
	sebelum hook `autoname` jalan, jadi suffix `R` gak akan kepakai.

	Gak bisa dijadiin fixture karena `Document Naming Settings` itu Single doctype, makanya
	dijalanin lewat hook `after_install` & `after_migrate`.
	"""
	settings = frappe.get_single("Document Naming Settings")
	overrides = {row.document_type: row for row in settings.amend_naming_override}
	changed = False

	for doctype in NAMING_DOCTYPES:
		row = overrides.get(doctype)
		if row and row.action == "Default Naming":
			continue

		if row:
			row.action = "Default Naming"
		else:
			settings.append(
				"amend_naming_override", {"document_type": doctype, "action": "Default Naming"}
			)
		changed = True

	if changed:
		settings.flags.ignore_permissions = True
		settings.save()


def get_series_prefix(doc, series):
	"""Prefix yang jadi key counter di tabel `Series`, contoh `SAL-ORD-2502-` dan 5 digit."""
	captured = {}

	def capture_prefix(partial_series, digits):
		captured["prefix"] = partial_series
		captured["digits"] = digits
		return "#" * digits

	# NamingSeries() nambahin `.#####` kalau seriesnya belum ada bagian nomornya
	parse_naming_series(NamingSeries(series).series, doc=doc, number_generator=capture_prefix)

	return captured.get("prefix"), captured.get("digits")


def get_last_number_in_series(doctype, prefix, digits):
	"""Nomor terakhir yang kepakai buat prefix ini, contoh 12 dari `SAL-ORD-2502-00012`.

	Filter panjang nama biar dokumen amend (`...00012R1`) gak keitung.
	"""
	last_name = frappe.db.sql(
		f"""select max(`name`) from `tab{doctype}` where `name` like %s and length(`name`) = %s""",
		(f"{prefix}%", len(prefix) + digits),
	)

	if not (last_name and last_name[0][0]):
		return 0

	return cint(last_name[0][0][len(prefix) :])


def get_series_current(prefix):
	return cint(frappe.db.get_value("Series", prefix, "current", order_by="name"))


def set_series_current(prefix, value):
	series = frappe.qb.DocType("Series")

	if frappe.db.get_value("Series", prefix, "name", order_by="name") is None:
		frappe.qb.into(series).insert(prefix, cint(value)).columns("name", "current").run()
	else:
		frappe.qb.update(series).set(series.current, cint(value)).where(series.name == prefix).run()


def get_reset(doctype):
	return VIC_SERIES.get(doctype, (None, MONTHLY))[1]


def get_year_prefixes(doc, series):
	"""Prefix counter tiap bulan di tahun dokumen: `VQ-0126` ... `VQ-1226`."""
	year = get_naming_date(doc).year
	prefixes = set()
	try:
		for month in range(1, 13):
			frappe.local.vic_naming_date = getdate(f"{year}-{month:02d}-01")
			prefixes.add(get_series_prefix(doc, series)[0])
	finally:
		frappe.local.vic_naming_date = None

	return sorted(prefix for prefix in prefixes if prefix)


def get_series_digits():
	"""Jumlah digit nomor urut series VIC (VIC Naming Settings, default 4)."""
	try:
		digits = cint(frappe.db.get_single_value(SETTINGS_DOCTYPE, "series_digits"))
	except Exception:
		# doctype setting-nya belum ke-sync (lagi migrate / install)
		digits = 0

	return digits if digits > 0 else DEFAULT_DIGITS


def make_series(prefix, digits=None):
	"""`VQ` -> `VQ-.MMYY.####`."""
	return f"{prefix}-.MMYY.{'#' * (digits or get_series_digits())}"


def get_prefix(doc):
	"""Prefix series VIC buat dokumen ini (Payment Type di PE, R di depan buat retur)."""
	prefix = VIC_SERIES[doc.doctype][0]
	if doc.doctype == "Payment Entry":
		prefix = PAYMENT_ENTRY_PREFIX.get(doc.get("payment_type"), prefix)
	if doc.doctype in RETURN_DOCTYPES and doc.get("is_return"):
		prefix = RETURN_PREFIX + prefix

	return prefix


def get_series_options(doctype, digits=None):
	"""Isi options naming_series: series normal dulu (jadi default), lalu varian retur / PE."""
	prefix = VIC_SERIES[doctype][0]
	if doctype == "Payment Entry":
		prefixes = list(dict.fromkeys(PAYMENT_ENTRY_PREFIX.values()))
	else:
		prefixes = [prefix]
		if doctype in RETURN_DOCTYPES:
			prefixes.append(RETURN_PREFIX + prefix)

	return [make_series(p, digits) for p in prefixes]


def set_naming_series(doc, method=None):
	"""Hook `before_naming`: series VIC dipilih otomatis sesuai jenis dokumennya."""
	if doc.doctype not in VIC_SERIES or doc.name or doc.get("amended_from"):
		return
	if not doc.meta.get_field("naming_series"):
		return

	doc.naming_series = make_series(get_prefix(doc))


def apply_naming_series(digits=None):
	"""Tulis options + default naming_series doctype di VIC_SERIES (after_migrate & simpan setting).

	Property setter-nya gak dikasih module, jadi gak ikut ke-export ke fixtures - sumbernya di sini.
	"""
	digits = digits or get_series_digits()

	for doctype in VIC_SERIES:
		meta = frappe.get_meta(doctype)
		if not meta.get_field("naming_series"):
			continue

		options = get_series_options(doctype, digits)
		values = {"options": "\n".join(options), "default": options[0]}
		for prop, value in values.items():
			name = f"{doctype}-naming_series-{prop}"
			current = frappe.db.get_value("Property Setter", name, ["value", "module"], as_dict=True)
			if current and current.value == value and not current.module:
				continue

			frappe.make_property_setter(
				{
					"doctype": doctype,
					"fieldname": "naming_series",
					"property": prop,
					"value": value,
					"property_type": "Text" if prop == "options" else "Data",
				},
				is_system_generated=False,
				# options ditulis duluan waktu default lama belum ada di options baru (ganti digit);
				# validasinya jalan pas default ditulis, waktu dua-duanya udah nyambung
				validate_fields_for_doctype=prop != "options",
			)

		frappe.clear_cache(doctype=doctype)
