# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whitelisted methods as a signed-in buyer and as the seller, each with its refusal; the hold page's guest,
stranger and already-answered paths; the hold provider lookup through the payments app; and every refusal the
Auction controller gives on its terms."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import frappe

from auction import api, engine, holds, rules
from auction.gateways import adapter_for
from auction.gateways.stripe import StripeHolds
from auction.tests.gateway_replay import Controller
from auction.tests.test_engine import HOUR, AuctionTestCase, FakeGateway, ensure_gateway_account, user
from auction.tests.test_pages import render_page

FORBIDDEN = 403


class ApiTestCase(AuctionTestCase):
	def tearDown(self) -> None:
		frappe.set_user("Administrator")
		super().tearDown()

	def as_buyer(self, buyer: str) -> None:
		frappe.set_user(user(buyer))

	def rows(self, auction: Any, buyer: str) -> list[str]:
		return frappe.get_all(
			"Auction Bid",
			filters={"auction": auction.name, "bidder": user(buyer)},
			pluck="name",
			order_by="creation desc",
		)


class TestBuyerMethods(ApiTestCase):
	def test_an_unpublished_auction_is_not_found(self) -> None:
		auction = self.make(rules.ENGLISH, published=0)
		with self.assertRaises(frappe.DoesNotExistError):
			api.get_state(auction.name)

	def test_a_buyer_bids_and_a_refused_bid_comes_back_as_its_message(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.as_buyer("ann")
		self.assertEqual(api.place_bid(auction.name, "50")["bid_count"], 1)
		with self.assertRaises(frappe.ValidationError):
			api.place_bid(auction.name, "5")

	def test_a_buyer_takes_dutch_units_and_a_bad_quantity_is_refused(self) -> None:
		auction = self.make(rules.DUTCH)
		self.as_buyer("ann")
		self.assertEqual(api.accept_price(auction.name, "1")["units_left"], 0)
		other = self.make(rules.DUTCH)
		with self.assertRaisesRegex(frappe.ValidationError, "at least one unit"):
			api.accept_price(other.name, "lots")

	def test_only_a_dutch_auction_sells_at_the_clock_price(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.as_buyer("ann")
		with self.assertRaisesRegex(frappe.ValidationError, "Only a Dutch auction"):
			api.accept_price(auction.name, "1")

	def test_a_buyer_buys_at_the_asking_price(self) -> None:
		auction = self.make(rules.BEST_OFFER)
		self.as_buyer("ann")
		api.buy_now(auction.name)
		self.assertEqual(frappe.db.get_value("Auction", auction.name, "status"), engine.SOLD)
		with self.assertRaises(frappe.ValidationError):
			api.buy_now(auction.name)

	def test_only_a_best_offer_listing_takes_offers(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.as_buyer("ann")
		with self.assertRaisesRegex(frappe.ValidationError, "doesn't take offers"):
			api.make_offer(auction.name, "50")

	def test_confirming_someone_elses_hold_is_refused(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.bid(auction, "ann", "50")
		self.as_buyer("bob")
		with self.assertRaises(frappe.PermissionError):
			api.confirm_hold(self.rows(auction, "ann")[0])


class TestSellerMethods(ApiTestCase):
	def offer(self, auction: Any, buyer: str, amount: str = "50") -> str:
		self.as_buyer(buyer)
		api.make_offer(auction.name, amount)
		frappe.set_user("Administrator")
		return self.rows(auction, buyer)[0]

	def test_the_seller_accepts_an_offer_and_cant_answer_it_twice(self) -> None:
		auction = self.make(rules.BEST_OFFER)
		bid = self.offer(auction, "ann")
		made = api.accept_offer(bid)
		self.assertEqual(frappe.get_doc("Auction", auction.name).sales_order, made)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a pending offer"):
			api.accept_offer(bid)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a pending offer"):
			api.decline_offer(bid)

	def test_the_seller_declines_an_offer(self) -> None:
		auction = self.make(rules.BEST_OFFER)
		bid = self.offer(auction, "bob")
		api.decline_offer(bid)
		self.assertEqual(frappe.db.get_value("Auction Bid", bid, "offer_status"), rules.OFFER_DECLINED)

	def test_an_offer_on_a_closed_listing_cant_be_answered(self) -> None:
		auction = self.make(rules.BEST_OFFER)
		bid = self.offer(auction, "ann")
		frappe.db.set_value("Auction", auction.name, "status", engine.UNSOLD)
		with self.assertRaisesRegex(frappe.ValidationError, "has closed"):
			api.accept_offer(bid)

	def test_a_buyer_cant_answer_offers(self) -> None:
		auction = self.make(rules.BEST_OFFER)
		bid = self.offer(auction, "ann")
		self.as_buyer("bob")
		with self.assertRaises(frappe.PermissionError):
			api.accept_offer(bid)
		with self.assertRaises(frappe.PermissionError):
			api.decline_offer(bid)

	def test_an_offer_that_doesnt_exist_is_not_found(self) -> None:
		with self.assertRaises(frappe.DoesNotExistError):
			engine.accept_offer("no-such-offer")


class TestHoldPage(ApiTestCase):
	def held_bid(self) -> str:
		gateway = ensure_gateway_account()
		with patch("auction.holds.provider_for", return_value=FakeGateway()):
			auction = self.make(rules.ENGLISH, payment_timing=engine.AUTHORIZE_AT_BID, payment_gateway_account=gateway)
			self.bid(auction, "ann", "50")
		frappe.db.commit()
		return self.rows(auction, "ann")[0]

	def test_a_guest_is_sent_to_sign_in(self) -> None:
		status, _ = render_page("/auction-hold?bid=anything")
		self.assertIn(status, (301, 302, 303, 307, 308))

	def test_another_buyers_hold_page_is_refused(self) -> None:
		status, _ = render_page(f"/auction-hold?bid={self.held_bid()}", user("bob"))
		self.assertEqual(status, FORBIDDEN)

	def test_an_answered_hold_shows_no_form(self) -> None:
		bid = self.held_bid()
		frappe.db.set_value("Auction Bid", bid, "hold_status", engine.FAILED)
		frappe.db.commit()
		status, body = render_page(f"/auction-hold?bid={bid}", user("ann"))
		self.assertEqual(status, 200)
		self.assertNotIn("pk_", body)

	def test_a_page_with_no_new_reference_keeps_the_stored_one(self) -> None:
		bid = self.held_bid()
		frappe.db.set_value("Auction Bid", bid, "hold_reference", "kept")
		frappe.db.commit()
		with patch("auction.holds.provider_for") as provider:
			provider.return_value.page_context.return_value = ({}, None)
			provider.return_value.page_template = "templates/includes/auction_hold/stripe.html"
			render_page(f"/auction-hold?bid={bid}", user("ann"))
		self.assertEqual(frappe.db.get_value("Auction Bid", bid, "hold_reference"), "kept")


class TestHoldProvider(AuctionTestCase):
	def test_no_account_or_an_unknown_one_holds_nothing(self) -> None:
		self.assertIsNone(holds.provider_for(None))
		self.assertIsNone(holds.provider_for("no-such-account"))

	def test_without_the_payments_app_nothing_holds(self) -> None:
		with patch("frappe.get_installed_apps", return_value=["frappe", "erpnext"]):
			self.assertIsNone(holds.provider_for(ensure_gateway_account()))

	def test_a_controller_with_the_hold_methods_is_the_provider(self) -> None:
		gateway = FakeGateway()
		with patch("payments.utils.get_payment_gateway_controller", return_value=gateway):
			self.assertIs(holds.provider_for(ensure_gateway_account()), gateway)

	def test_a_payments_gateway_gets_its_adapter_or_none(self) -> None:
		stripe = Controller("Stripe Settings", {"secret_key": "sk"})
		with patch("payments.utils.get_payment_gateway_controller", return_value=stripe):
			self.assertIsInstance(holds.provider_for(ensure_gateway_account()), StripeHolds)
		self.assertIsNone(adapter_for(Controller("Mpesa Settings", {})))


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


class TestControllers(AuctionTestCase):
	def test_the_bid_table_gets_its_lookup_index(self) -> None:
		from auction.auction.doctype.auction_bid.auction_bid import on_doctype_update

		on_doctype_update()
		indexes = frappe.db.sql("show index from `tabAuction Bid` where Column_name = 'placed_at'", as_dict=True)
		self.assertTrue(indexes)

	def test_the_settings_load_as_their_own_controller(self) -> None:
		from auction.auction.doctype.auction_settings.auction_settings import AuctionSettings

		self.assertIsInstance(frappe.get_single("Auction Settings"), AuctionSettings)

	def test_an_unknown_settle_as_is_a_bug(self) -> None:
		from auction import settlement

		with self.assertRaisesRegex(ValueError, "Unknown Settle As"):
			settlement.create(frappe._dict(settle_as="Delivery Note"), "_Test Customer", 1, 1)
