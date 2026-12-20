# SPDX-License-Identifier: AGPL-3.0-or-later
"""/auctions: the published auctions that are open or coming up, soonest to end first, each with its picture,
price, bid count and time left as its own page shows them."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from auction import display, engine, stores
from auction.engine import CLOSED_STATUSES
from frappe import _

if TYPE_CHECKING:
	from auction.auction.doctype.auction.auction import Auction

no_cache = 1


def get_context(context: frappe._dict[str, object]) -> None:
	context.title = _("Auctions")
	names = frappe.get_all(
		"Auction",
		filters={"published": 1, "status": ["not in", CLOSED_STATUSES], **stores.filters()},
		pluck="name",
		order_by="ends_at asc",
	)
	context.auctions = [_card(cast("Auction", frappe.get_doc("Auction", name))) for name in names]


def _card(auction: Auction) -> frappe._dict[str, object]:
	state = engine.public_state(auction, frappe.session.user)
	return frappe._dict(
		title=auction.title,
		route=auction.route,
		format_label=display.format_label(auction.auction_type),
		image=display.lot_image(auction),
		headline=display.headline(state),
		state=state,
	)
