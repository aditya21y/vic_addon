// Reason for Cancel: sebelum dokumen dibatalin (tombol Cancel di form / bulk Cancel di list view)
// user wajib isi alasan di dialog. Alasannya dititip ke server dulu, baru ditulis ke field
// Reason for Cancel waktu cancel-nya berhasil (lihat vic/cancel_reason.py).
(() => {
	const DOCTYPES = [
		"Request for Quotation",
		"Supplier Quotation",
		"Quotation",
		"Sales Order",
		"Payment Request",
		"Purchase Order",
		"Purchase Receipt",
		"Purchase Invoice",
		"Payment Entry",
		"Delivery Note",
		"Sales Invoice",
	];
	const FIELD = "custom_cancel_reason";

	const ask_reason = (doctype, names, on_done, on_abort) => {
		const label =
			names.length === 1
				? `${__(doctype)} <b>${frappe.utils.escape_html(names[0])}</b>`
				: __("{0} dokumen {1}", [names.length, __(doctype)]);
		let submitted = false;
		const dialog = new frappe.ui.Dialog({
			title: __("Reason for Cancel"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${__("Kenapa {0} dibatalkan?", [label])}</p>`,
				},
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason for Cancel"), reqd: 1 },
			],
			primary_action_label: __("Cancel Document"),
			primary_action(values) {
				const reason = (values.reason || "").trim();
				if (!reason) {
					frappe.msgprint(__("Reason for Cancel wajib diisi."));
					return;
				}
				frappe
					.call({
						method: "vic_addon.vic.cancel_reason.set_cancel_reason",
						args: { doctype, names, reason },
						freeze: true,
					})
					.then((r) => {
						if (r.exc) return;
						submitted = true;
						dialog.hide();
						on_done();
					});
			},
		});
		dialog.onhide = () => !submitted && on_abort && on_abort();
		dialog.show();
	};

	// form: dialog alasan muncul duluan, gantiin konfirmasi "Permanently Cancel?" bawaan
	const Form = frappe.ui.form.Form;
	if (Form && !Form.prototype.__vic_cancel_reason) {
		Form.prototype.__vic_cancel_reason = true;
		const savecancel = Form.prototype.savecancel;
		const _cancel = Form.prototype._cancel;

		Form.prototype.savecancel = function (btn, callback, on_error) {
			if (!DOCTYPES.includes(this.doctype)) return savecancel.apply(this, arguments);
			this.validate_form_action("Cancel");
			const args = arguments;
			ask_reason(
				this.doctype,
				[this.docname],
				() => {
					this.__vic_skip_cancel_confirm = true;
					savecancel.apply(this, args);
				},
				() => this.handle_save_fail(btn, on_error)
			);
		};

		Form.prototype._cancel = function (btn, callback, on_error, skip_confirm) {
			if (this.__vic_skip_cancel_confirm) {
				this.__vic_skip_cancel_confirm = false;
				skip_confirm = true;
			}
			return _cancel.call(this, btn, callback, on_error, skip_confirm);
		};

		// dokumen yang udah dibatalin: alasannya ditampilin di atas form
		$(document).on("form-refresh", (e, frm) => {
			if (!frm || !DOCTYPES.includes(frm.doctype)) return;
			if (frm.doc.docstatus === 2 && frm.doc[FIELD]) {
				frm.dashboard.set_headline_alert(
					`<b>${__("Reason for Cancel")}:</b> ${frappe.utils.escape_html(frm.doc[FIELD])}`,
					"red"
				);
			}
		});
	}

	// list view: bulk Cancel juga minta satu alasan buat semua dokumen yang dicentang
	const Bulk = frappe.ui.BulkOperations;
	if (Bulk && !Bulk.prototype.__vic_cancel_reason) {
		Bulk.prototype.__vic_cancel_reason = true;
		const submit_or_cancel = Bulk.prototype.submit_or_cancel;

		Bulk.prototype.submit_or_cancel = function (docnames, action = "submit", done = null) {
			if (String(action).toLowerCase() !== "cancel" || !DOCTYPES.includes(this.doctype)) {
				return submit_or_cancel.apply(this, arguments);
			}
			return new Promise((resolve) => {
				ask_reason(
					this.doctype,
					docnames,
					() => resolve(submit_or_cancel.call(this, docnames, action, done)),
					() => {
						done && done();
						resolve();
					}
				);
			});
		};
	}
})();
