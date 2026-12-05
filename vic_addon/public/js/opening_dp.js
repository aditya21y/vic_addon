// DP Opening di Purchase Invoice & Sales Invoice: centang "Potong DP Opening" -> tabel Opening DP
// Allocations muncul. Akun yang ditawarin akun uang muka sisi invoice-nya (aset buat PI, kewajiban
// buat SI); saldo & sisa-nya keisi otomatis (lihat vic/opening_dp.py).
//
// File ini dipasang di dua doctype, jadi bisa kebaca dua kali dalam satu sesi (buka PI, terus SI).
// Handler child table "Opening DP Allocation" dipakai bareng - dijaga biar cuma kepasang sekali,
// kalau enggak tiap ganti akun saldonya diambil dobel.
if (!window.vic_opening_dp_loaded) {
	window.vic_opening_dp_loaded = true;

	["Purchase Invoice", "Sales Invoice"].forEach((doctype) => {
		frappe.ui.form.on(doctype, {
			setup(frm) {
				frm.set_query("account", "custom_opening_dp_allocations", () => ({
					query: "vic_addon.vic.opening_dp.account_query",
					filters: { company: frm.doc.company, invoice_doctype: frm.doctype },
				}));
			},

			custom_deduct_opening_dp(frm) {
				if (!frm.doc.custom_deduct_opening_dp) {
					frm.clear_table("custom_opening_dp_allocations");
					frm.refresh_field("custom_opening_dp_allocations");
					frm.set_value("custom_total_opening_dp_allocated", 0);
				} else if (!(frm.doc.custom_opening_dp_allocations || []).length) {
					frm.add_child("custom_opening_dp_allocations");
					frm.refresh_field("custom_opening_dp_allocations");
				}
			},
		});
	});

	frappe.ui.form.on("Opening DP Allocation", {
		account(frm, cdt, cdn) {
			const row = locals[cdt][cdn];
			if (!row.account) return;
			frappe
				.xcall("vic_addon.vic.opening_dp.get_balance", {
					company: frm.doc.company,
					account: row.account,
					invoice: frm.is_new() ? null : frm.doc.name,
					doctype: frm.doctype,
				})
				.then((r) => {
					frappe.model.set_value(cdt, cdn, "opening_balance", r.opening_balance);
					frappe.model.set_value(cdt, cdn, "available_amount", r.available_amount);
					if (!row.allocated_amount) {
						// default: sisa saldo, tapi gak lebih dari sisa tagihan invoice
						const total = flt(frm.doc.base_rounded_total || frm.doc.base_grand_total);
						const used = flt(frm.doc.custom_total_dp_allocated) + vic_opening_dp_total(frm, cdn);
						const remaining = Math.max(total - used, 0);
						frappe.model.set_value(cdt, cdn, "allocated_amount", Math.min(r.available_amount, remaining));
					}
				});
		},

		allocated_amount(frm) {
			frm.set_value("custom_total_opening_dp_allocated", vic_opening_dp_total(frm));
		},

		custom_opening_dp_allocations_remove(frm) {
			frm.set_value("custom_total_opening_dp_allocated", vic_opening_dp_total(frm));
		},
	});
}

function vic_opening_dp_total(frm, exclude_cdn) {
	return (frm.doc.custom_opening_dp_allocations || [])
		.filter((row) => row.name !== exclude_cdn)
		.reduce((sum, row) => sum + flt(row.allocated_amount), 0);
}
