// List view semua doctype: ID (nomor dokumen) jadi kolom paling depan.
//
// Bawaan Frappe kolom pertama list view itu Title doctype-nya (mis. nama customer di Sales Invoice,
// judul di Material Request) dan ID baru nongol di kolom paling kanan - itu pun cuma kalau doctype-nya
// punya Title. Di sini dibalik: kolom pertama (yang ada checkbox + link ke dokumen) isinya ID, Title
// pindah jadi kolom biasa persis di sebelahnya, kolom ID di ujung kanan dibuang biar gak dobel.
//
// Report view gak kena (dia punya setup_columns sendiri). Doctype tanpa Title udah ID dari awal.
(() => {
	const ListView = frappe.views && frappe.views.ListView;
	if (!ListView || ListView.prototype.__vic_id_first) return;
	ListView.prototype.__vic_id_first = true;

	const setup_columns = ListView.prototype.setup_columns;
	ListView.prototype.setup_columns = async function (...args) {
		await setup_columns.apply(this, args);
		vic_put_id_first(this);
	};

	function vic_put_id_first(listview) {
		const columns = listview.columns || [];
		const subject = columns[0];
		if (!subject || subject.type !== "Subject" || !subject.df || subject.df.fieldname === "name") {
			return;
		}

		const title_df = subject.df;
		const is_id_column = (col) => col.type === "Field" && col.df && col.df.fieldname === "name";

		// kolom ID di ujung kanan (ditambahin Frappe buat doctype yang punya Title) gak perlu lagi
		const rest = columns.slice(1).filter((col) => !is_id_column(col));
		// Title masuk lagi sebagai kolom biasa, persis setelah kolom Tag (yang tersembunyi)
		const already_listed = rest.some((col) => col.df && col.df.fieldname === title_df.fieldname);
		const tag_index = rest.findIndex((col) => col.type === "Tag");
		if (!already_listed) {
			rest.splice(tag_index + 1, 0, { type: "Field", df: title_df });
		}

		listview.columns = [{ type: "Subject", df: { label: __("ID"), fieldname: "name" } }, ...rest];
	}
})();
