# SPDX-License-Identifier: AGPL-3.0-or-later
"""/auction-hold?bid=<Auction Bid> (this module is auction_hold.py: Frappe finds a www page's controller by its
name with "-" turned into "_"): where a buyer authorizes the hold for their own bid, purchase or offer,
through the auction gateway's card form (an ``auction.gateways`` adapter)."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from auction import engine, holds, stores
from frappe import _

if TYPE_CHECKING:
	from auction.auction.doctype.auction.auction import Auction
	from auction.auction.doctype.auction_bid.auction_bid import AuctionBid
	from auction.engine import BidRow

no_cache = 1


def get_context(context: frappe._dict[str, object]) -> None:
	# A gateway whose return address is fixed (Paymob's response callback) names the bid as its merchant order.
	form_dict = cast("dict[str, object]", frappe.form_dict)
	bid = form_dict.get("bid") or form_dict.get("merchant_order_id")
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = f"/login?redirect-to=/auction-hold?bid={bid}"
		raise frappe.Redirect
	row: AuctionBid = cast("AuctionBid", frappe.get_doc("Auction Bid", str(bid)))
	if row.bidder != frappe.session.user:
		raise frappe.PermissionError
	auction: Auction = cast("Auction", frappe.get_doc("Auction", row.auction))
	stores.require_visible(auction)
	context.title = _("Authorize your card")
	context.auction = auction
	context.row = row
	context.waiting = row.hold_status == engine.AWAITING
	if not context.waiting:
		return
	adapter = holds.require_provider(auction.payment_gateway_account)
	hold = holds.hold_request(auction, cast("BidRow", row))
	page, reference = adapter.page_context(hold)
	if reference and reference != row.hold_reference:
		row.db_set("hold_reference", reference)
	context.hold = hold
	context.page = page
	context.hold_template = adapter.page_template
