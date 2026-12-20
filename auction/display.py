# SPDX-License-Identifier: AGPL-3.0-or-later
"""How an auction reads on its pages and in the desk: times in the site's time zone with the zone named, the
lot's picture and description (the item's when the auction has none), and the headline figures (price, bids,
time left) as text, so a page shows them before any script runs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from zoneinfo import ZoneInfo

import frappe
from auction import rules
from frappe import _
from frappe.utils import fmt_money, format_datetime, get_datetime, get_system_timezone

if TYPE_CHECKING:
	from collections.abc import Mapping

	from auction.auction.doctype.auction.auction import Auction


def site_time(value: datetime | str, zone: str | None = None) -> str:
	"""A stored datetime as the site's clock reads it, with its zone: `12-13-2026 18:52:07 MST`. Datetimes are
	stored in the site's time zone (`zone` defaults to it), so this names the zone rather than converting."""
	moment = get_datetime(value)
	name = moment.replace(tzinfo=ZoneInfo(zone or get_system_timezone())).tzname()
	return f"{format_datetime(moment)} {name}"


def instant(value: datetime | str) -> str:
	"""A stored datetime as an ISO 8601 instant with the site's offset, for a buyer's browser to show in the
	buyer's own zone; `site_time` is the text it falls back to."""
	return get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone())).isoformat()


# What a buyer reads for each format: the doctype's names ("English", "Uniform Price") are staff terms.
FORMAT_LABELS = {
	rules.ENGLISH: "Live bidding",
	rules.DUTCH: "Falling price",
	rules.SEALED: "Sealed bids",
	rules.UNIFORM: "Sealed bids",
	rules.BEST_OFFER: "Make an offer",
}


def format_label(auction_type: str) -> str:
	return _(FORMAT_LABELS[auction_type])


def lot_image(auction: Auction) -> str | None:
	return cast("str | None", auction.image or frappe.db.get_value("Item", auction.item, "image") or None)


def lot_description(auction: Auction) -> str | None:
	return cast("str | None", auction.description or frappe.db.get_value("Item", auction.item, "description") or None)


def headline(state: Mapping[str, object]) -> dict[str, str]:
	"""The price line, the note under it and the time line of `engine.public_state`, as the page's script
	writes them on its first render."""
	currency = cast("str", state["currency"])

	def money(value: object) -> str:
		return "" if value is None else fmt_money(cast("float", value), currency=currency)

	bids = _("{0} bids").format(state["bid_count"])
	kind = state["auction_type"]
	if kind == rules.ENGLISH:
		price = money(state["current_price"] if state["current_price"] is not None else state["minimum_bid"])
		note = bids if state["current_price"] is not None else _("Starting bid")
		if state.get("reserve_met") is False:
			note += " · " + _("reserve not met")
	elif kind in rules.BLIND_FORMATS:
		price = money(state["current_price"]) if state["current_price"] else ""
		note = (
			_("Winning price")
			if state["current_price"]
			else _("Lowest bid") + f" {money(state['minimum_bid'])} · {bids}"
		)
	elif kind == rules.BEST_OFFER:
		price = money(state["current_price"] or state["asking_price"])
		note = _("Sold") if state["current_price"] else _("Asking price")
	else:
		price = money(state["current_price"])
		left = rules.units_text(Decimal(str(state["units_left"])))
		note = _("{0} left").format(left) + f" · {_('floor')} {money(state['floor_price'])}"

	if state["status"] in ("Sold", "Unsold"):
		time = _(cast("str", state["status"]))
	elif state["seconds_to_start"]:
		time = _("Starts in") + " " + rules.duration_text(cast("int", state["seconds_to_start"]))
	elif state["seconds_to_end"]:
		time = _("Ends in") + " " + rules.duration_text(cast("int", state["seconds_to_end"]))
	else:
		time = _("Closing…")
	return {"price": price, "note": note, "time": time}
