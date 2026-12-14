// SPDX-License-Identifier: AGPL-3.0-or-later
// The Auction form opens on its live figures: price, bids, reserve, time left, and the start and end. Staff
// screens show site time unlabelled and without seconds, in the user's date and time formats (FDM, 2026-12-10).
// The countdown runs from the server's seconds, so neither the browser's clock nor the user's zone can shift it.

/**
 * The Auction fields this script reads.
 * @typedef {FrappeDoc & { readonly reserve_price?: number, readonly quantity: number }} AuctionDoc
 * The slice of `auction.api.desk_state` (engine.public_state with display.headline and the stored start and end)
 * that this form draws.
 * @typedef {{ readonly price: string, readonly note: string, readonly time: string }} AuctionHeadline
 * @typedef {{
 *   readonly status: string,
 *   readonly bid_count: number,
 *   readonly reserve_met?: boolean | null,
 *   readonly seconds_to_start: number,
 *   readonly seconds_to_end: number,
 *   readonly headline: AuctionHeadline,
 *   readonly starts_at: string,
 *   readonly ends_at: string,
 * }} AuctionDeskState
 */

const AUCTION_REFRESH_MS = 30000;
const AUCTION_TICK_MS = 1000;
/** Each open Auction form's countdown, so a refresh replaces it rather than adding a second one. */
const auctionTimers = /** @type {WeakMap<FrappeForm<AuctionDoc>, number>} */ (new WeakMap());

/**
 * A stored site datetime in the user's date and time formats, without seconds.
 * @param {string} value
 * @returns {string}
 */
const auctionSiteTime = (value) => {
	const date = frappe.datetime.get_user_date_fmt().toUpperCase();
	const time = frappe.datetime.get_user_time_fmt().replace(/:ss/, "");
	return moment(value).format(`${date} ${time}`);
};

/**
 * @param {number} seconds
 * @returns {string} "1d 2h 3m 4s", leaving out leading zero days and hours
 */
const auctionDuration = (seconds) => {
	const d = Math.floor(seconds / 86400);
	const h = Math.floor((seconds % 86400) / 3600);
	const m = Math.floor((seconds % 3600) / 60);
	const s = seconds % 60;
	return [d && `${d}d`, (d || h) && `${h}h`, `${m}m`, `${s}s`].filter(Boolean).join(" ");
};

/**
 * @param {FrappeForm<AuctionDoc>} frm
 * @param {AuctionDeskState} state
 * @returns {string}
 */
const auctionReserve = (frm, state) => {
	if (!frm.doc.reserve_price) return __("No reserve");
	if (state.reserve_met === true) return __("Met");
	if (state.reserve_met === false) return __("Not met");
	return ["Sold", "Unsold"].includes(state.status) ? __(state.status) : __("Hidden until the close");
};

/**
 * @param {FrappeForm<AuctionDoc>} frm
 * @param {AuctionDeskState} state
 * @param {number} loadedAt when `state` arrived, in the browser's milliseconds
 * @returns {string} the live summary's markup
 */
const auctionLive = (frm, state, loadedAt) => {
	const passed = Math.floor((Date.now() - loadedAt) / 1000);
	const toStart = Math.max(0, state.seconds_to_start - passed);
	const toEnd = Math.max(0, state.seconds_to_end - passed);
	let time = state.headline.time;
	if (!["Sold", "Unsold"].includes(state.status)) {
		if (toStart) time = `${__("Starts in")} ${auctionDuration(toStart)}`;
		else if (toEnd) time = `${__("Ends in")} ${auctionDuration(toEnd)}`;
		else time = __("Closing…");
	}
	/**
	 * @param {string} label
	 * @param {string | number} value
	 * @param {string} [note]
	 */
	const tile = (label, value, note) => `
		<div class="col-sm-6 col-lg-3 mb-3">
			<div class="text-muted small">${frappe.utils.escape_html(label)}</div>
			<div class="h4 mb-0">${frappe.utils.escape_html(String(value))}</div>
			${note ? `<div class="text-muted small">${frappe.utils.escape_html(note)}</div>` : ""}
		</div>`;
	return `<div class="row">
		${tile(__("Current price"), state.headline.price || "—", state.headline.note)}
		${tile(__("Bids"), state.bid_count)}
		${tile(__("Reserve"), auctionReserve(frm, state))}
		${tile(__("Time left"), time)}
	</div>
	<div class="text-muted small">
		${__("Starts")} ${frappe.utils.escape_html(auctionSiteTime(state.starts_at))} ·
		${__("Ends")} ${frappe.utils.escape_html(auctionSiteTime(state.ends_at))}
	</div>`;
};

frappe.ui.form.on("Auction", {
	/** @param {FrappeForm<AuctionDoc>} frm */
	refresh(frm) {
		clearInterval(auctionTimers.get(frm));
		// A whole lot size reads as 1, not 1.000.
		frm.set_df_property("quantity", "precision", Number.isInteger(frm.doc.quantity) ? "0" : "");
		if (frm.is_new()) return;

		const name = frm.doc.name;
		const field = frm.get_field("live_summary");
		/** @type {AuctionDeskState | null} */
		let state = null;
		let loadedAt = 0;
		let fetchedAt = 0;
		const draw = () => state && field.$wrapper.html(auctionLive(frm, state, loadedAt));
		const load = () =>
			frappe
				.call(/** @type {FrappeCallOptions<AuctionDeskState>} */ ({ method: "auction.api.desk_state", args: { auction: name }, type: "GET" }))
				.then((r) => {
					state = r.message;
					loadedAt = Date.now();
					draw();
				});

		load();
		fetchedAt = Date.now();
		const timer = setInterval(() => {
			// Stop once the form shows another document or is left.
			if (frm.doc.name !== name || !frm.$wrapper.is(":visible")) {
				clearInterval(timer);
				return;
			}
			if (Date.now() - fetchedAt >= AUCTION_REFRESH_MS) {
				fetchedAt = Date.now();
				load();
			} else {
				draw();
			}
		}, AUCTION_TICK_MS);
		auctionTimers.set(frm, timer);
	},
});
