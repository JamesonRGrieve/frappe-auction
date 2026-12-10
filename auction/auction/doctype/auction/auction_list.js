// SPDX-License-Identifier: AGPL-3.0-or-later
// The auction list: the live figures (price with whether the reserve is met, bids, time left) instead of the
// random ID. Times left are counted from the server's clock in the site's zone, so they read the same for
// every user whatever their own time zone.
frappe.listview_settings["Auction"] = {
	hide_name_column: true,
	hide_name_filter: true,
	add_fields: ["reserve_price", "auction_type", "status", "starts_at", "currency"],

	formatters: {
		current_price(value, df, doc) {
			const price = value ? format_currency(value, doc.currency) : "";
			if (!doc.reserve_price || doc.auction_type !== "English" || !value) return price;
			const met = value >= doc.reserve_price;
			const label = met ? __("reserve met") : __("reserve not met");
			return `${price} <span class="text-muted small">· ${label}</span>`;
		},
		ends_at(value, df, doc) {
			if (["Sold", "Unsold"].includes(doc.status)) return __(doc.status);
			// Stored datetimes are in the site's zone; now_datetime() would read the user's.
			const now = moment(frappe.datetime.system_datetime());
			const starts = moment(doc.starts_at);
			if (now.isBefore(starts)) return `${__("starts in")} ${starts.from(now, true)}`;
			const ends = moment(value);
			return now.isBefore(ends) ? `${__("ends in")} ${ends.from(now, true)}` : __("closing");
		},
	},
};
