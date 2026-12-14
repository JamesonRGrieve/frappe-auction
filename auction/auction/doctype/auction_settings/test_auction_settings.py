# SPDX-License-Identifier: AGPL-3.0-or-later
"""Auction Settings: the single loads as its own controller. The templates it names are exercised by the emails
(auction.tests.test_engine)."""

from __future__ import annotations

import frappe

from auction.auction.doctype.auction_settings.auction_settings import AuctionSettings
from auction.tests.test_engine import AuctionTestCase


class TestAuctionSettings(AuctionTestCase):
	def test_the_settings_load_as_their_own_controller(self) -> None:
		self.assertIsInstance(frappe.get_single("Auction Settings"), AuctionSettings)
