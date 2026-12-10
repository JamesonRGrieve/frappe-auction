// SPDX-License-Identifier: AGPL-3.0-or-later
// The Auction form opens on its live figures: price, bids, reserve, time left, and the start and end. Staff
// screens show site time unlabelled and without seconds, in the user's date and time formats (FDM, 2026-12-10).
// The countdown runs from the server's seconds, so neither the browser's clock nor the user's zone can shift it.
const AUCTION_REFRESH_MS = 30000;
const AUCTION_TICK_MS = 1000;

const auctionSiteTime = (value) => {
	const date = frappe.datetime.get_user_date_fmt().toUpperCase();
	const time = frappe.datetime.get_user_time_fmt().replace(/:ss/, "");
	return moment(value).format(`${date} ${time}`);
};

const auctionDuration = (seconds) => {
	const d = Math.floor(seconds / 86400);
	const h = Math.floor((seconds % 86400) / 3600);
	const m = Math.floor((seconds % 3600) / 60);
	const s = seconds % 60;
	return [d && `${d}d`, (d || h) && `${h}h`, `${m}m`, `${s}s`].filter(Boolean).join(" ");
};

const auctionReserve = (frm, state) => {
	if (!frm.doc.reserve_price) return __("No reserve");
	if (state.reserve_met === true) return __("Met");
	if (state.reserve_met === false) return __("Not met");
	return ["Sold", "Unsold"].includes(state.status) ? __(state.status) : __("Hidden until the close");
};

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
	refresh(frm) {
		clearInterval(frm.auction_timer);
		// A whole lot size reads as 1, not 1.000.
		frm.set_df_property("quantity", "precision", Number.isInteger(frm.doc.quantity) ? "0" : "");
		if (frm.is_new()) return;

		const name = frm.doc.name;
		const field = frm.get_field("live_summary");
		let state = null;
		let loadedAt = 0;
		let fetchedAt = 0;
		const draw = () => state && field.$wrapper.html(auctionLive(frm, state, loadedAt));
		const load = () =>
			frappe.call({ method: "auction.api.desk_state", args: { auction: name }, type: "GET" }).then((r) => {
				state = r.message;
				loadedAt = Date.now();
				draw();
			});

		load();
		fetchedAt = Date.now();
		frm.auction_timer = setInterval(() => {
			// Stop once the form shows another document or is left.
			if (frm.doc.name !== name || !frm.$wrapper.is(":visible")) {
				clearInterval(frm.auction_timer);
				return;
			}
			if (Date.now() - fetchedAt >= AUCTION_REFRESH_MS) {
				fetchedAt = Date.now();
				load();
			} else {
				draw();
			}
		}, AUCTION_TICK_MS);
	},
});
