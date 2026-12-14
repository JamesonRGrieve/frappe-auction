# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Auction controller: every refusal it gives on its terms, and the terms it locks once bidding starts."""

from __future__ import annotations

from typing import Any

import frappe

from auction import rules
from auction.tests.test_engine import HOUR, AuctionTestCase


class TestTerms(AuctionTestCase):
	def test_each_bad_term_is_refused_with_its_reason(self) -> None:
		cases: list[tuple[str, dict[str, Any], str]] = [
			(rules.ENGLISH, {"ends_at": self.now - 2 * HOUR}, "Ends At must be after"),
			(rules.ENGLISH, {"quantity": 0}, "Quantity must be more"),
			(rules.ENGLISH, {"settle_as": "Delivery Note"}, "Settle As must be"),
			(rules.ENGLISH, {"payment_timing": "Later"}, "Unknown payment timing"),
			(rules.ENGLISH, {"start_price": 0}, "Start Price must be more"),
			(rules.UNIFORM, {"quantity": 2.5}, "whole number of units"),
			(rules.ENGLISH, {"bid_increment": 0}, "Bid Increment"),
			(rules.SEALED, {"sealed_pricing": "Third Price"}, "sealed pricing"),
			(rules.DUTCH, {"floor_price": 100}, "Floor Price"),
			(rules.DUTCH, {"price_step": 0}, "Price Drop"),
			(rules.DUTCH, {"step_interval_seconds": 0}, "Step Interval"),
			(rules.BEST_OFFER, {"auto_accept_offer": 150}, "Auto-Accept"),
			(rules.BEST_OFFER, {"auto_accept_offer": 80, "auto_decline_offer": 90}, "Auto-Decline"),
		]
		for auction_type, values, reason in cases:
			with self.subTest(reason), self.assertRaisesRegex(frappe.ValidationError, reason):
				self.make(auction_type, **values)

	def test_an_unknown_auction_type_is_refused(self) -> None:
		auction = self.make(rules.ENGLISH)
		auction.auction_type = "Raffle"
		with self.assertRaisesRegex(frappe.ValidationError, "Unknown auction type"):
			auction.validate_terms()

	def test_a_dutch_auction_drops_a_buy_now_price(self) -> None:
		self.assertEqual(self.make(rules.DUTCH, buy_now_price=150).buy_now_price, 0)

	def test_an_auction_with_bids_saves_when_its_terms_stay(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.bid(auction, "ann", "20")
		auction = self.reload(auction)
		auction.description = "Same terms, new words"
		auction.save(ignore_permissions=True)
		self.assertEqual(self.reload(auction).description, "Same terms, new words")
