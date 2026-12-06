"""Naming series VIC: bulan ikut tanggal dokumen, reset bulanan / tahunan, amend pakai suffix `R`.

Frappe cuma punya variable `.YY.` / `.MM.` / `.YYYY.` yang selalu ambil tanggal HARI INI,
padahal nomor dokumen harusnya ikut tanggal dokumennya sendiri (posting date / transaction
date). Di sini ditambah variable baru lewat hook `naming_series_variables`:

	.MMYY.    -> 1126   (November 2026, dari tanggal dokumen)
	.YYMM.    -> 2611
	.YYYYMM.  -> 202611

Series VIC bentuknya `<PREFIX>-.MMYY.####` -> `VQ-11260001`. **Prefix diatur di Document Naming
Settings** (options + default `naming_series` doctype-nya) - prefix di `VIC_SERIES` cuma isian awal
buat doctype yang belum pernah di-set. Yang ditentuin di sini cuma daftar doctype-nya & aturan
reset counter (bulanan / tahunan). Jumlah digit diatur di **VIC Naming Settings** (default 4).

Counter di tabel `Series` kuncinya prefix sebelum nomor (`VQ-1126`), jadi bawaannya kepisah per
bulan (reset bulanan). Doctype yang reset-nya tahunan: sebelum dinomorin, counter bulan itu
dinaikin ke nomor terakhir di tahun yang sama (semua bulan) - nomornya nyambung setahun penuh,
bulannya tetap kecetak.

Series dipilih otomatis waktu penamaan: retur pakai prefix `R` di depan series-nya (`RVDO-...`,
`RVJAP-...`), Payment Entry ngikut Payment Type (Receive JCI, Pay JCO, Internal Transfer JIT) kalau
series dengan prefix itu ada di setting.

Buat dokumen amend, nomornya `VQ-11260001R1` (bukan `...-1` kayak default).
"""

import re

import frappe
from frappe.model.naming import NamingSeries, parse_naming_series
from frappe.utils import cint, getdate, now_datetime

YEARLY = "Yearly"
MONTHLY = "Monthly"

# doctype -> (prefix awal, reset counter). Prefix awal cuma dipakai kalau doctype-nya belum punya
# setting naming series; setelah di-set lewat Document Naming Settings, prefix dari situ yang dipakai.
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
	"""`VQ` -> `VQ-.MMYY.####` (bentuk series VIC bawaan, dipakai waktu doctype belum punya setting)."""
	return f"{prefix}-.MMYY.{'#' * (digits or get_series_digits())}"


# ---------------------------------------------------------------------------------------------
# Series dari setting (Document Naming Settings), bukan dari kode
# ---------------------------------------------------------------------------------------------
#
# Prefix tiap doctype diatur lewat Document Naming Settings (options + default field
# `naming_series`). Prefix di VIC_SERIES cuma isian awal waktu doctype-nya belum pernah di-set.
# Contoh: Purchase Invoice di-set `VJAP-.MMYY.####` -> PI jadi VJAP-12260001, returnya RVJAP-...


def get_series_head(series):
	"""Prefix tulisan di depan series: `VJAP-.MMYY.####` -> `VJAP`, `ACC-PINV-.YYYY.-` -> `ACC-PINV`."""
	return (series or "").split(".", 1)[0].rstrip("-")


def get_configured_series(doctype):
	"""Options `naming_series` doctype ini sesuai setting (property setter ikut kebaca lewat meta)."""
	field = frappe.get_meta(doctype).get_field("naming_series")
	if not field:
		return []
	return [line.strip() for line in (field.options or "").split("\n") if line.strip()]


def get_base_series(doctype):
	"""Series utama doctype ini: default di setting, kalau gak ada ya option pertama. Doctype yang
	belum punya setting sama sekali pakai bentuk VIC bawaan dari VIC_SERIES."""
	options = get_configured_series(doctype)
	field = frappe.get_meta(doctype).get_field("naming_series")
	default = (field.default or "").strip() if field else ""
	if default and default in options:
		return default
	if options:
		return options[0]
	return make_series(VIC_SERIES[doctype][0])


def is_return_series(series, options):
	"""Series retur = `R` + head series lain yang ada di options (`RVJAP-...` kalau ada `VJAP-...`)."""
	head = get_series_head(series)
	if not head.startswith(RETURN_PREFIX):
		return False
	return any(get_series_head(option) == head[len(RETURN_PREFIX) :] for option in options)


def to_return_series(series, options):
	"""Versi retur dari series ini. Kalau di options udah ada series retur yang cocok, itu yang dipakai;
	kalau belum, dibentuk sendiri: `VJAP-.MMYY.####` -> `RVJAP-.MMYY.####`."""
	head = get_series_head(series)
	wanted = RETURN_PREFIX + head
	for option in options:
		if get_series_head(option) == wanted:
			return option
	return RETURN_PREFIX + series


def from_return_series(series, options):
	"""Kebalikan `to_return_series`: `RVJAP-...` -> option `VJAP-...`."""
	head = get_series_head(series)[len(RETURN_PREFIX) :]
	for option in options:
		if get_series_head(option) == head:
			return option
	return series


def pick_series(doc):
	"""Series buat dokumen ini.

	- Pilihan user dipakai kalau ada di options, kalau enggak series utama dari setting.
	- Retur (SI / PI / DN / PR): versi `R` dari series itu; dokumen biasa yang kepilih series retur
	  dibalikin ke series normalnya.
	- Payment Entry: kalau di options ada series dengan prefix Payment Type-nya (Receive JCI, Pay JCO,
	  Internal Transfer JIT - boleh dikasih awalan, mis. VJCI / VJCO), itu yang dipakai. Prefix PE diganti di setting dan gak ada yang cocok ->
	  pilihan user / series utama.
	"""
	options = get_configured_series(doc.doctype)
	chosen = doc.get("naming_series")
	if chosen not in options:
		chosen = get_base_series(doc.doctype)

	if doc.doctype == "Payment Entry":
		wanted = PAYMENT_ENTRY_PREFIX.get(doc.get("payment_type"))
		if wanted:
			heads = {option: get_series_head(option) for option in options}
			# persis dulu (JCO), lalu yang dikasih awalan di setting (VJCO)
			for match in (lambda h: h == wanted, lambda h: h.endswith(wanted)):
				for option, head in heads.items():
					if match(head):
						return option
		return chosen

	if doc.doctype in RETURN_DOCTYPES:
		returning = is_return_series(chosen, options)
		if doc.get("is_return"):
			return chosen if returning else to_return_series(chosen, options)
		if returning:
			return from_return_series(chosen, options)

	return chosen


def get_series_options(doctype, digits=None):
	"""Series yang kepakai doctype ini (buat preview di VIC Naming Settings): options dari setting,
	plus versi retur yang dibentuk otomatis kalau belum ada di options."""
	options = get_configured_series(doctype) or default_series_options(doctype, digits)
	if doctype in RETURN_DOCTYPES:
		for option in list(options):
			if not is_return_series(option, options):
				variant = to_return_series(option, options)
				if variant not in options:
					options.append(variant)
	return options


def default_series_options(doctype, digits=None):
	"""Options awal dari VIC_SERIES (doctype yang belum pernah di-set): series normal dulu (jadi
	default), lalu varian retur / PE."""
	prefix = VIC_SERIES[doctype][0]
	if doctype == "Payment Entry":
		prefixes = list(dict.fromkeys(PAYMENT_ENTRY_PREFIX.values()))
	else:
		prefixes = [prefix]
		if doctype in RETURN_DOCTYPES:
			prefixes.append(RETURN_PREFIX + prefix)

	return [make_series(p, digits) for p in prefixes]


def set_series_digits(series, digits):
	"""Ganti jumlah `#` nomor urut di ujung series: `VJAP-.MMYY.####` + 5 -> `VJAP-.MMYY.#####`."""
	match = re.search(r"#+(?!.*#)", series)
	if not match:
		return series
	return series[: match.start()] + "#" * digits + series[match.end() :]


def set_naming_series(doc, method=None):
	"""Hook `before_naming`: series VIC dipilih otomatis sesuai setting & jenis dokumennya."""
	if doc.doctype not in VIC_SERIES or doc.name or doc.get("amended_from"):
		return
	if not doc.meta.get_field("naming_series"):
		return

	doc.naming_series = pick_series(doc)


def apply_naming_series(digits=None):
	"""Rapihin options + default naming_series doctype di VIC_SERIES (after_install / after_migrate /
	VIC Naming Settings disimpan).

	Prefix gak disentuh - itu punya Document Naming Settings. Yang diatur di sini:
	- doctype yang belum pernah di-set (belum ada property setter options) -> diisi series VIC bawaan
	- jumlah digit nomor urut di semua option & default ngikut VIC Naming Settings
	"""
	digits = digits or get_series_digits()

	for doctype in VIC_SERIES:
		meta = frappe.get_meta(doctype)
		field = meta.get_field("naming_series")
		if not field:
			continue

		if frappe.db.exists("Property Setter", f"{doctype}-naming_series-options"):
			options = [set_series_digits(o, digits) for o in get_configured_series(doctype)]
			default = (field.default or "").strip()
			default = set_series_digits(default, digits) if default else ""
			if default not in options:
				default = options[0] if options else ""
		else:
			options = default_series_options(doctype, digits)
			default = options[0]

		if not options:
			continue

		values = {"options": "\n".join(options), "default": default}
		for prop, value in values.items():
			name = f"{doctype}-naming_series-{prop}"
			current = frappe.db.get_value("Property Setter", name, "value")
			if current == value:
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
