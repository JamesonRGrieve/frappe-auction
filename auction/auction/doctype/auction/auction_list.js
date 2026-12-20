// SPDX-License-Identifier: AGPL-3.0-or-later
// The auction list: the live figures (price with whether the reserve is met, bids, time left) instead of the
// random ID. Times left are counted from the server's clock in the site's zone, so they read the same for
// every user whatever their own time zone.
/**
 * @typedef {FrappeDoc & {
 *   readonly currency: string,
 *   readonly reserve_price?: number,
 *   readonly auction_type: string,
 *   readonly status: string,
 *   readonly starts_at: string,
 * }} AuctionListRow
 */

frappe.listview_settings["Auction"] = {
	hide_name_column: true,
	hide_name_filter: true,
	add_fields: ["reserve_price", "auction_type", "status", "starts_at", "currency"],

	formatters: {
		/**
		 * @param {string | null} value
		 * @param {FrappeDocField} _df
		 * @param {FrappeDoc} doc
		 */
		current_price(value, _df, doc) {
			const row = /** @type {AuctionListRow} */ (doc);
			const amount = /** @type {number | null} */ (/** @type {unknown} */ (value));
			const price = amount ? format_currency(amount, row.currency) : "";
			if (!row.reserve_price || row.auction_type !== "English" || !amount) return price;
			const met = amount >= row.reserve_price;
			const label = met ? __("reserve met") : __("reserve not met");
			return `${price} <span class="text-muted small">· ${label}</span>`;
		},
		/**
		 * @param {string | null} value
		 * @param {FrappeDocField} _df
		 * @param {FrappeDoc} doc
		 */
		ends_at(value, _df, doc) {
			const row = /** @type {AuctionListRow} */ (doc);
			if (["Sold", "Unsold"].includes(row.status)) return __(row.status);
			// Stored datetimes are in the site's zone; now_datetime() would read the user's.
			const now = moment(frappe.datetime.system_datetime());
			const starts = moment(row.starts_at);
			if (now.isBefore(starts)) return `${__("starts in")} ${starts.from(now, true)}`;
			const ends = moment(/** @type {string} */ (value));
			return now.isBefore(ends) ? `${__("ends in")} ${ends.from(now, true)}` : __("closing");
		},
	},
};
