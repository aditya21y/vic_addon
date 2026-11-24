// Deposit Status di list view PO (kolom + filter standar dari custom field) dikasih warna, sama
// kayak indikator deposit di form (vendor_deposit.js). Status-nya dihitung di vic/vendor_deposit.py.
const DEPOSIT_STATUS_COLORS = {
	Unpaid: "orange",
	"Partly Paid": "blue",
	Paid: "green",
	"Partly Returned": "purple",
	Returned: "gray",
};

frappe.listview_settings["Purchase Order"] = frappe.listview_settings["Purchase Order"] || {};
frappe.listview_settings["Purchase Order"].formatters = Object.assign(
	frappe.listview_settings["Purchase Order"].formatters || {},
	{
		custom_deposit_status(value) {
			if (!value) return "";
			const color = DEPOSIT_STATUS_COLORS[value] || "gray";
			return `<span class="indicator-pill ${color}"><span>${__(value)}</span></span>`;
		},
	}
);
