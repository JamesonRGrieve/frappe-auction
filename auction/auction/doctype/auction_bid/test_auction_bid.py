# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Auction Bid controller: the lookup index its table gets. Its after_insert recount is covered by every bid
the engine tests place (auction.tests.test_engine)."""

from __future__ import annotations

import frappe

from auction.auction.doctype.auction_bid.auction_bid import on_doctype_update
from auction.tests.test_engine import AuctionTestCase


class TestAuctionBid(AuctionTestCase):
	def test_the_bid_table_gets_its_lookup_index(self) -> None:
		on_doctype_update()
		indexes = frappe.db.sql("show index from `tabAuction Bid` where Column_name = 'placed_at'", as_dict=True)
		self.assertTrue(indexes)
