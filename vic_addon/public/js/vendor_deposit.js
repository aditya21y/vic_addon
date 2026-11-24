// Deposit ke supplier - lihat vic_addon/vic/vendor_deposit.py.
// PO: tombol Pay Deposit selama deposit belum lunas (dan belum ada yang dibalikin), tombol Return
// Deposit selama masih ada deposit dibayar yang belum dibalikin. Payment Entry deposit: Account Paid
// To disaring ke akun deposit (bawaannya cuma akun hutang).

frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		const paid = flt(frm.doc.custom_deposit_paid);
		const returned = flt(frm.doc.custom_deposit_returned);
		if (frm.doc.docstatus !== 1 || (flt(frm.doc.custom_deposit_amount) <= 0 && paid <= 0)) return;

		show_deposit_status(frm);

		if (paid - returned > 0.005) {
			frm.add_custom_button(__("Return Deposit"), () => return_deposit(frm));
		}

		if (!returned && flt(frm.doc.custom_deposit_amount) - paid > 0.005) {
			frm.add_custom_button(__("Pay Deposit"), () =>
				frappe.call({
					method: "vic_addon.vic.vendor_deposit.make_deposit_payment",
					args: { purchase_order: frm.doc.name },
					freeze: true,
					callback({ message }) {
						if (!message) return;
						const doc = frappe.model.sync(message)[0];
						frappe.set_route("Form", doc.doctype, doc.name);
					},
				})
			);
		}
	},
});

// Status deposit sebagai indikator dashboard, nilainya bisa diklik langsung ke Payment Entry
// deposit-nya. Deposit PE gak punya baris References, jadi gak nongol di Connections bawaan PO -
// makanya ditarik sendiri (filter custom_deposit_purchase_order). Kalau ada yang dibalikin, muncul
// indikator kedua ke Journal Entry Return Deposit-nya.
function show_deposit_status(frm) {
	const amount = flt(frm.doc.custom_deposit_amount);
	const paid = flt(frm.doc.custom_deposit_paid);
	const returned = flt(frm.doc.custom_deposit_returned);
	const money = (v) => format_currency(v, frm.doc.currency);

	// PE deposit-nya diambil dulu, nomornya ditempelin di label indikator + nilainya bisa diklik ke PE.
	frappe.db
		.get_list("Payment Entry", {
			filters: { custom_deposit_purchase_order: frm.doc.name, docstatus: 1 },
			fields: ["name"],
			order_by: "posting_date desc, creation desc",
			limit: 0,
		})
		.then((rows) => {
			let color, label;
			if (paid <= 0.005) {
				[color, label] = ["orange", __("Deposit Unpaid: {0}", [money(amount)])];
			} else if (paid + 0.005 < amount) {
				[color, label] = ["blue", __("Deposit Partial: {0} / {1}", [money(paid), money(amount)])];
			} else {
				[color, label] = ["green", __("Deposit Paid: {0}", [money(paid)])];
			}
			add_linked_indicator(frm, label, color, "Payment Entry", rows || []);
		});

	if (returned <= 0.005) return;

	frappe.db
		.get_list("Journal Entry", {
			filters: { custom_deposit_purchase_order: frm.doc.name, docstatus: 1 },
			fields: ["name"],
			order_by: "posting_date desc, creation desc",
			limit: 0,
		})
		.then((rows) => {
			const label =
				returned + 0.005 >= paid
					? __("Deposit Returned: {0}", [money(returned)])
					: __("Deposit Partly Returned: {0} / {1}", [money(returned), money(paid)]);
			add_linked_indicator(frm, label, "purple", "Journal Entry", rows || []);
		});
}

// Indikator + nomor dokumen terakhir (+N kalau lebih dari satu); diklik: satu dokumen dibuka
// langsung, lebih dari satu ke list-nya.
function add_linked_indicator(frm, label, color, doctype, rows) {
	const extra = rows.length ? " · " + rows[0].name + (rows.length > 1 ? " (+" + (rows.length - 1) + ")" : "") : "";
	const $indicator = frm.dashboard.add_indicator(label + extra, color);

	if (!rows.length) return;
	$indicator
		.css("cursor", "pointer")
		.attr("title", __("Open {0}", [__(doctype)]))
		.on("click", () => {
			if (rows.length === 1) {
				frappe.set_route("Form", doctype, rows[0].name);
			} else {
				frappe.set_route("List", doctype, { custom_deposit_purchase_order: frm.doc.name, docstatus: 1 });
			}
		});
}

// Return Deposit: draft Journal Entry yang ngredit akun deposit. Lawannya Bank / Kas (supplier
// transfer balik) atau hutang ke Purchase Invoice supplier ini (dipotong dari tagihan) - akun deposit
// bukan akun hutang, jadi gak bisa dialokasiin langsung di PI.
function return_deposit(frm) {
	const remaining = flt(frm.doc.custom_deposit_paid) - flt(frm.doc.custom_deposit_returned);
	const dialog = new frappe.ui.Dialog({
		title: __("Return Deposit"),
		fields: [
			{
				fieldtype: "Currency",
				fieldname: "amount",
				label: __("Amount"),
				options: "Company:company:default_currency",
				default: remaining,
				reqd: 1,
				description: __("Remaining deposit: {0}", [format_currency(remaining, frm.doc.currency)]),
			},
			{
				fieldtype: "Select",
				fieldname: "return_to",
				label: __("Return To"),
				options: ["Bank / Cash", "Purchase Invoice"],
				default: "Bank / Cash",
				reqd: 1,
				description: __("Bank / Cash: the supplier transfers it back. Purchase Invoice: deducted from the supplier's invoice."),
			},
			{
				fieldtype: "Link",
				fieldname: "account",
				label: __("Bank / Cash Account"),
				options: "Account",
				depends_on: "eval:doc.return_to === 'Bank / Cash'",
				mandatory_depends_on: "eval:doc.return_to === 'Bank / Cash'",
				get_query: () => ({
					filters: { company: frm.doc.company, is_group: 0, account_type: ["in", ["Bank", "Cash"]] },
				}),
			},
			{
				fieldtype: "Link",
				fieldname: "purchase_invoice",
				label: __("Purchase Invoice"),
				options: "Purchase Invoice",
				depends_on: "eval:doc.return_to === 'Purchase Invoice'",
				mandatory_depends_on: "eval:doc.return_to === 'Purchase Invoice'",
				get_query: () => ({
					filters: {
						company: frm.doc.company,
						supplier: frm.doc.supplier,
						docstatus: 1,
						is_return: 0,
						outstanding_amount: [">", 0],
					},
				}),
				onchange() {
					const invoice = dialog.get_value("purchase_invoice");
					const field = dialog.get_field("purchase_invoice");
					if (!invoice) {
						field.set_description("");
						return;
					}
					frappe.db.get_value("Purchase Invoice", invoice, "outstanding_amount").then(({ message }) => {
						field.set_description(
							__("Outstanding: {0}", [format_currency((message || {}).outstanding_amount, frm.doc.currency)])
						);
					});
				},
			},
			{
				fieldtype: "Date",
				fieldname: "posting_date",
				label: __("Posting Date"),
				default: frappe.datetime.get_today(),
				reqd: 1,
			},
		],
		primary_action_label: __("Create Journal Entry"),
		primary_action(values) {
			frappe.call({
				method: "vic_addon.vic.vendor_deposit.make_deposit_return",
				args: { purchase_order: frm.doc.name, ...values },
				freeze: true,
				callback({ message }) {
					if (!message) return;
					dialog.hide();
					// masih ada draft-nya: itu yang dibuka, gak dibikin dobel
					frappe.show_alert({
						message: message.existing
							? __("Draft Journal Entry {0} already exists for this deposit", [message.journal_entry])
							: __("Draft Journal Entry {0} created", [message.journal_entry]),
						indicator: message.existing ? "orange" : "green",
					});
					frappe.set_route("Form", "Journal Entry", message.journal_entry);
				},
			});
		},
	});

	frappe.db.get_value("Company", frm.doc.company, "default_bank_account").then(({ message }) => {
		const account = (message || {}).default_bank_account;
		if (account && !dialog.get_value("account")) dialog.set_value("account", account);
	});
	dialog.show();
}

frappe.ui.form.on("Payment Entry", {
	refresh(frm) {
		if (!frm.doc.custom_deposit_purchase_order) return;

		frm.set_query("paid_to", () => ({
			filters: { company: frm.doc.company, is_group: 0, root_type: "Asset" },
		}));
	},
});
