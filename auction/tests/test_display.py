# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the screen review asked for (FDM, 2026-12-10): times in the site's zone with the zone named, the item's
picture and description when the auction has none, the headline figures rendered by the server, the public bid
history, and the desk's live figures for staff only."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, cast
from zoneinfo import ZoneInfo

import frappe
from auction import api, display, engine, rules
from auction.tests.test_engine import HOUR, LOT, AuctionTestCase, user
from auction.tests.test_pages import render_page
from frappe.utils import get_system_timezone

if TYPE_CHECKING:
	from auction.engine import Payload

PICTURE = "/files/auction-lot.png"


def state(**values: object) -> Payload:
	base = {
		"auction_type": rules.ENGLISH,
		"currency": "INR",
		"status": "Open",
		"bid_count": 0,
		"current_price": None,
		"minimum_bid": 10,
		"seconds_to_start": 0,
		"seconds_to_end": 3600,
	}
	return base | values


class TestSiteTime(AuctionTestCase):
	def test_a_time_reads_in_the_sites_zone_with_the_zone_named(self) -> None:
		# The screen review's lot: 18:52:07 on the site's clock. It is stored in the site's zone, so it is named,
		# never converted; the desk's date fields show the user's zone instead.
		# Labels are computed from the tz data at run time, never written here: tz databases disagree (Alberta's
		# move to UTC-6 year-round reads "CST" in the CI image and "MST" on an older host).
		moment = datetime(2026, 12, 13, 18, 52, 7)
		for zone in ("UTC", "Asia/Kolkata", "America/Edmonton", get_system_timezone()):
			with self.subTest(zone):
				label = moment.replace(tzinfo=ZoneInfo(zone)).tzname()
				text = display.site_time(moment, zone)
				self.assertTrue(text.endswith(f" {label}"), text)
				self.assertIn("18:52", text)  # named, never converted
		site_label = moment.replace(tzinfo=ZoneInfo(get_system_timezone())).tzname()
		self.assertTrue(display.site_time(moment).endswith(f" {site_label}"))


class TestLot(AuctionTestCase):
	def item_has(self, **values: object) -> None:
		old = cast("dict[str, object]", frappe.db.get_value("Item", LOT, list(values), as_dict=True))
		frappe.db.set_value("Item", LOT, values)
		self.addCleanup(frappe.db.set_value, "Item", LOT, dict(old))

	def test_an_auction_without_a_picture_or_description_shows_the_items(self) -> None:
		self.item_has(image=PICTURE, description="<p>Sealed booster box</p>")
		auction = self.make(rules.ENGLISH)
		self.assertEqual((auction.image, auction.description), (PICTURE, "<p>Sealed booster box</p>"))
		frappe.db.set_value("Auction", auction.name, {"image": None, "description": None})
		auction = self.reload(auction)
		self.assertEqual(display.lot_image(auction), PICTURE)
		self.assertEqual(display.lot_description(auction), "<p>Sealed booster box</p>")
		frappe.db.commit()
		body = render_page(f"/{auction.route}")[1]
		self.assertIn(PICTURE, body)
		self.assertIn("Sealed booster box", body)
		self.assertIn(PICTURE, render_page("/auctions")[1])

	def test_an_auctions_own_picture_wins_and_none_shows_nothing(self) -> None:
		self.item_has(image=None, description=None)
		auction = self.make(rules.ENGLISH, image="/files/own.png")
		self.assertEqual(display.lot_image(auction), "/files/own.png")
		bare = self.make(rules.ENGLISH)
		self.assertIsNone(display.lot_image(bare))
		self.assertIsNone(display.lot_description(bare))

	def test_the_patch_gives_older_auctions_the_items_picture(self) -> None:
		from auction.patches import fill_lot_images

		auction = self.make(rules.ENGLISH)
		self.item_has(image=PICTURE)
		frappe.db.set_value("Auction", auction.name, "image", None)
		fill_lot_images.execute()  # auction.patches.fill_lot_images
		self.assertEqual(self.reload(auction).image, PICTURE)


class TestHeadline(AuctionTestCase):
	def test_each_format_reads_as_its_page_shows_it(self) -> None:
		cases = [
			(state(), "Starting bid"),
			(state(current_price=31, bid_count=2, reserve_met=False), "2 bids · reserve not met"),
			(state(auction_type=rules.SEALED, bid_count=3), "Lowest bid"),
			(state(auction_type=rules.SEALED, current_price=40, status="Sold"), "Winning price"),
			(state(auction_type=rules.BEST_OFFER, asking_price=100), "Asking price"),
			(state(auction_type=rules.BEST_OFFER, asking_price=100, current_price=90), "Sold"),
			(state(auction_type=rules.DUTCH, current_price=90, units_left=2, floor_price=40), "2 left"),
		]
		for given, note in cases:
			with self.subTest(note):
				self.assertIn(note, display.headline(given)["note"])
		self.assertIn("31", display.headline(cases[1][0])["price"])
		self.assertEqual(display.headline(cases[2][0])["price"], "")

	def test_the_time_line_counts_to_the_start_or_the_end(self) -> None:
		self.assertEqual(display.headline(state(seconds_to_start=65))["time"], "Starts in 1m 5s")
		self.assertEqual(display.headline(state())["time"], "Ends in 1h 0m 0s")
		self.assertEqual(display.headline(state(seconds_to_end=0))["time"], "Closing…")
		self.assertEqual(display.headline(state(status="Unsold"))["time"], "Unsold")


class TestHistory(AuctionTestCase):
	def test_english_shows_each_move_of_the_price_never_a_maximum(self) -> None:
		auction = self.make(rules.ENGLISH)
		self.bid(auction, "ann", "50", self.now - 3 * HOUR / 4)
		self.bid(auction, "bob", "30", self.now - HOUR / 2)
		self.bid(auction, "ann", "60", self.now - HOUR / 4)
		history = engine.public_state(self.reload(auction), user("bob"), self.now)["history"]
		self.assertEqual(
			[(row["bidder"], row["price"], row["yours"]) for row in history],
			[("Bidder 1", 31, False), ("Bidder 1", 10, False)],
		)
		self.assertNotIn("50", str([row["price_text"] for row in history]))
		frappe.db.commit()
		body = render_page(f"/{auction.route}")[1]
		self.assertIn("Bid history", body)
		self.assertIn("Bidder 1", body)

	def test_the_count_the_history_and_the_price_agree(self) -> None:
		# The marketing shots (FDM, 2026-12-10): "0 bids" over a history line, from a bid row a seed inserted
		# without the engine, so the stored count never moved. Each bid here is the minimum, so the price is the
		# top bid; a higher maximum would stay hidden and the price would stop one increment over the runner-up.
		auction = self.make(rules.ENGLISH, start_price=1200, bid_increment=50, title="Cedar canoe")
		self.bid(auction, "ann", "1200", self.now - HOUR / 2)
		self.bid(auction, "bob", "1250", self.now - HOUR / 4)
		state = engine.public_state(self.reload(auction), "Guest", self.now)
		self.assertEqual((state["bid_count"], len(state["history"]), state["current_price"]), (2, 2, 1250))
		self.assertEqual(display.headline(state)["note"], "2 bids")
		frappe.db.commit()
		body = render_page(f"/{auction.route}")[1]
		self.assertIn("2 bids", body)
		# Table cells only: the page's script data repeats each name.
		self.assertEqual(body.count("<td>Bidder "), 2)

	def test_a_bid_row_made_outside_the_engine_is_still_counted(self) -> None:
		auction = self.make(rules.ENGLISH, start_price=1200, bid_increment=50)
		frappe.get_doc(
			{
				"doctype": "Auction Bid",
				"auction": auction.name,
				"bid_type": engine.BID,
				"bidder": user("ann"),
				"customer": engine.customer_for(user("ann")),
				"amount": 1350,
				"qty": 1,
				"placed_at": self.now,
			}
		).insert(ignore_permissions=True)
		auction = self.reload(auction)
		self.assertEqual(auction.bid_count, 1)  # the desk list's Bids, set by Auction Bid's after_insert recount
		state = engine.public_state(auction, "Guest", self.now)
		# One bidder alone leads at the opening price; the 1350 is a maximum and never shows.
		self.assertEqual((state["bid_count"], state["current_price"]), (1, 1200))
		self.assertEqual([row["price"] for row in state["history"]], [1200])

	def test_dutch_shows_each_purchase_with_its_units(self) -> None:
		auction = self.make(rules.DUTCH, quantity=3)
		engine.accept_price(auction.name, "2", user("ann"), self.now)
		history = engine.public_state(self.reload(auction), user("ann"), self.now)["history"]
		self.assertEqual([(row["bidder"], row["qty"], row["yours"]) for row in history], [("Bidder 1", "2", True)])

	def test_blind_and_offer_formats_show_none(self) -> None:
		sealed = self.make(rules.SEALED)
		self.bid(sealed, "ann", "40")
		self.assertEqual(engine.public_state(self.reload(sealed), "Guest", self.now)["history"], [])
		self.assertEqual(engine.public_state(self.make(rules.BEST_OFFER), "Guest", self.now)["history"], [])


class TestDeskState(AuctionTestCase):
	def tearDown(self) -> None:
		frappe.set_user("Administrator")
		super().tearDown()

	def test_staff_get_the_live_figures_and_a_buyer_is_refused(self) -> None:
		auction = self.make(rules.ENGLISH, reserve_price=40)
		self.bid(auction, "ann", "20")
		live = api.desk_state(auction.name)
		self.assertEqual((live["bid_count"], live["reserve_met"]), (1, False))
		self.assertIn("reserve not met", live["headline"]["note"])
		# Staff screens format the stored site time themselves, unlabelled (FDM, 2026-12-10).
		self.assertEqual(live["ends_at"], str(self.reload(auction).ends_at))
		self.assertEqual(live["starts_at"], str(self.reload(auction).starts_at))
		frappe.set_user(user("bob"))
		with self.assertRaises(frappe.PermissionError):
			api.desk_state(auction.name)

	def test_the_list_page_shows_price_bids_and_time_left(self) -> None:
		auction = self.make(rules.ENGLISH, title="Card lot")
		self.bid(auction, "ann", "20")
		self.bid(auction, "bob", "15")
		frappe.db.commit()
		body = render_page("/auctions")[1]
		self.assertIn("Card lot", body)
		self.assertIn("2 bids", body)
		self.assertIn("Ends in", body)
		self.assertIn("Live bidding", body)
		self.assertIn('card-title mt-0">Card lot', body)
		self.assertNotIn(">English<", body)
		ends = display.instant(self.reload(auction).ends_at)
		self.assertIn(f'datetime="{ends}"', body)
		self.assertIn("time.auction-local", body)


class TestBuyerTimes(AuctionTestCase):
	def test_an_instant_carries_the_sites_offset_for_the_buyers_browser(self) -> None:
		moment = datetime(2026, 12, 13, 18, 52, 7)
		parsed = datetime.fromisoformat(display.instant(moment))
		self.assertEqual(parsed.replace(tzinfo=None), moment)
		self.assertEqual(parsed.utcoffset(), moment.replace(tzinfo=ZoneInfo(get_system_timezone())).utcoffset())

	def test_the_lot_page_marks_its_times_for_the_buyers_zone(self) -> None:
		auction = self.make(rules.ENGLISH, title="Local lot")
		self.bid(auction, "ann", "20")
		state = engine.public_state(self.reload(auction), "Guest", self.now)
		placed = frappe.db.get_value("Auction Bid", {"auction": auction.name}, "placed_at")
		self.assertEqual(state["history"][0]["at_iso"], display.instant(cast("datetime", placed)))
		frappe.db.commit()
		body = render_page(f"/{auction.route}")[1]
		self.assertIn(f'datetime="{state["ends_at_iso"]}"', body)
		self.assertIn(f'datetime="{state["starts_at_iso"]}"', body)
		self.assertIn(state["ends_at_text"], body)  # the fallback until the script runs


class TestTitleLinks(AuctionTestCase):
	def test_links_to_an_auction_read_its_title(self) -> None:
		meta = frappe.get_meta("Auction")
		self.assertEqual((meta.title_field, meta.show_title_field_in_link), ("title", 1))


class TestFormatLabel(AuctionTestCase):
	def test_buyers_read_a_plain_label_never_the_doctypes_format_name(self) -> None:
		self.assertEqual(
			{kind: display.format_label(kind) for kind in display.FORMAT_LABELS},
			{
				rules.ENGLISH: "Live bidding",
				rules.DUTCH: "Falling price",
				rules.SEALED: "Sealed bids",
				rules.UNIFORM: "Sealed bids",
				rules.BEST_OFFER: "Make an offer",
			},
		)
		auction = self.make(rules.ENGLISH, title="Label lot")
		frappe.db.commit()
		body = render_page(f"/{auction.route}")[1]
		self.assertIn("Live bidding", body)
		self.assertNotIn("English auction", body)
