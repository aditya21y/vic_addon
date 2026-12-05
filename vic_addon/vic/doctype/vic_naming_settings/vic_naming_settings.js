// Copyright (c) 2026, aditya and contributors
// For license information, please see license.txt

frappe.ui.form.on("VIC Naming Settings", {
	refresh(frm) {
		frappe
			.xcall("vic_addon.vic.doctype.vic_naming_settings.vic_naming_settings.get_series_preview")
			.then((rows) => {
				const reset_label = { Yearly: __("Tahunan"), Monthly: __("Bulanan") };
				const body = rows
					.map(
						(row) => `<tr>
							<td>${__(row.doctype)}</td>
							<td>${row.series.map((s) => `<code>${frappe.utils.escape_html(s)}</code>`).join("<br>")}</td>
							<td>${reset_label[row.reset] || row.reset}</td>
						</tr>`
					)
					.join("");
				frm.get_field("series_preview").$wrapper.html(`
					<p class="text-muted">${__(
						"Prefix series diatur di Document Naming Settings; di sini cuma jumlah digit nomor urut. Series dipilih otomatis waktu dokumen dibuat: retur pakai prefix R di depan series-nya, Payment Entry ngikut Payment Type (Receive JCI / Pay JCO / Internal Transfer JIT, kalau series-nya ada). .MMYY. = bulan & tahun dari tanggal dokumen."
					)}</p>
					<table class="table table-bordered">
						<thead><tr><th>${__("Doctype")}</th><th>${__("Series")}</th><th>${__("Reset Counter")}</th></tr></thead>
						<tbody>${body}</tbody>
					</table>`);
			});
	},
});
