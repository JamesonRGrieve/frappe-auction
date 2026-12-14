# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import frappe
from frappe.model.document import Document


class AuctionBid(Document):
	"""Written only by ``auction.engine``, which validates the bid against the auction's rules."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		amount: DF.Currency
		auction: DF.Link
		auction_type: DF.Data | None
		bid_type: DF.Literal["Bid", "Buy Now", "Offer", "Purchase"]
		bidder: DF.Link
		customer: DF.Link
		hold_amount: DF.Currency
		hold_error: DF.SmallText | None
		hold_reference: DF.Data | None
		hold_status: DF.Literal[
			"Not Required", "Awaiting Authorization", "Authorized", "Released", "Captured", "Failed"
		]
		is_winner: DF.Check
		offer_status: DF.Literal["", "Pending", "Accepted", "Declined", "Replaced", "Expired"]
		payment_defaulted: DF.Check
		placed_at: DF.Datetime
		qty: DF.Float
		sales_invoice: DF.Link | None
		sales_order: DF.Link | None
		units_won: DF.Float
	# end: auto-generated types

	def after_insert(self) -> None:
		from auction import engine

		engine.recount(self.auction)


def on_doctype_update() -> None:
	frappe.db.add_index("Auction Bid", ["auction", "placed_at"])
