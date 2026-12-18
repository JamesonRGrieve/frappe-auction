# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from datetime import datetime
from typing import Any, cast

import frappe
from auction import display, engine, holds, rules, settlement, stores
from frappe import _
from frappe.utils import get_datetime
from frappe.website.website_generator import WebsiteGenerator

# Once anyone has bid, these are part of the deal the bidders took and can't change.
TERMS_FIELDS = (
	"item",
	"company",
	"quantity",
	"auction_type",
	"sealed_pricing",
	"start_price",
	"reserve_price",
	"buy_now_price",
	"bid_increment",
	"floor_price",
	"price_step",
	"step_interval_seconds",
	"starts_at",
	"settle_as",
	"payment_timing",
	"payment_gateway_account",
	"pay_within_hours",
	stores.FIELD,
)
SECONDS_PER_DAY = 86400
ROUTE_SUFFIX_LENGTH = 6
# The DocType has no `route` of its own: Frappe would then add a route rule sending /auctions to its generic
# list renderer instead of www/auctions.html. Pages are routed here instead.
ROUTE_PREFIX = "auctions"


class Auction(WebsiteGenerator):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		auction_type: DF.Literal["English", "Dutch", "Sealed", "Uniform Price", "Best Offer"]
		auto_accept_offer: DF.Currency
		auto_decline_offer: DF.Currency
		bid_count: DF.Int
		bid_increment: DF.Currency
		buy_now_price: DF.Currency
		closed_at: DF.Datetime | None
		company: DF.Link
		currency: DF.Link | None
		current_price: DF.Currency
		description: DF.TextEditor | None
		ends_at: DF.Datetime
		extend_window_minutes: DF.Int
		floor_price: DF.Currency
		image: DF.AttachImage | None
		item: DF.Link
		item_name: DF.Data | None
		pay_within_hours: DF.Int
		payment_due_at: DF.Datetime | None
		payment_gateway_account: DF.Link | None
		payment_timing: DF.Literal["After Close", "Authorize at Bid"]
		price_step: DF.Currency
		published: DF.Check
		quantity: DF.Float
		reserve_price: DF.Currency
		route: DF.Data | None
		sales_invoice: DF.Link | None
		sales_order: DF.Link | None
		sealed_pricing: DF.Literal["First Price", "Second Price"]
		settle_as: DF.Literal["Sales Order", "Sales Invoice"]
		settlement_error: DF.SmallText | None
		start_price: DF.Currency
		starts_at: DF.Datetime
		status: DF.Literal["Scheduled", "Open", "Sold", "Unsold"]
		step_interval_seconds: DF.Int
		taxes_and_charges: DF.Link | None
		title: DF.Data
		units_sold: DF.Float
		warehouse: DF.Link | None
		winning_bidder: DF.Link | None
		winning_customer: DF.Link | None
	# end: auto-generated types

	website = frappe._dict(condition_field="published", page_title_field="title")

	def validate(self) -> None:
		self.validate_terms()
		stores.validate(self)
		self.validate_locked_terms()
		super().validate()

	def validate_terms(self) -> None:
		if self.auction_type not in rules.FORMATS:
			frappe.throw(_("Unknown auction type {0}.").format(self.auction_type))
		if cast("datetime", get_datetime(self.ends_at)) <= cast("datetime", get_datetime(self.starts_at)):
			frappe.throw(_("Ends At must be after Starts At."))
		if self.quantity <= 0:
			frappe.throw(_("Quantity must be more than 0."))
		if self.settle_as not in settlement.SETTLE_AS:
			frappe.throw(_("Settle As must be Sales Order or Sales Invoice."))
		if self.payment_timing not in engine.PAYMENT_TIMINGS:
			frappe.throw(_("Unknown payment timing {0}.").format(self.payment_timing))
		if self.payment_timing == engine.AUTHORIZE_AT_BID:
			self.validate_holds()
		if self.auction_type == rules.BEST_OFFER:
			self.validate_best_offer()
		elif (self.start_price or 0) <= 0:
			frappe.throw(_("Start Price must be more than 0."))
		if self.buy_now_price and self.auction_type not in (rules.ENGLISH, rules.SEALED, rules.BEST_OFFER):
			self.buy_now_price = 0
		if self.buy_now_price and self.auction_type != rules.BEST_OFFER:
			if self.buy_now_price <= self.start_price or self.buy_now_price < (self.reserve_price or 0):
				frappe.throw(_("Buy It Now Price must be above the Start Price and at least the Reserve Price."))
		if self.auction_type == rules.UNIFORM and self.quantity != int(self.quantity):
			frappe.throw(_("A Uniform Price auction offers a whole number of units."))
		if self.auction_type == rules.ENGLISH and (self.bid_increment or 0) <= 0:
			frappe.throw(_("Bid Increment must be more than 0."))
		if self.auction_type == rules.SEALED and self.sealed_pricing not in rules.SEALED_PRICING:
			frappe.throw(_("Choose the sealed pricing."))
		if self.auction_type == rules.DUTCH:
			if self.floor_price is None or self.floor_price < 0 or self.floor_price >= self.start_price:
				frappe.throw(_("Floor Price must be at least 0 and below the Start Price."))
			if (self.price_step or 0) <= 0:
				frappe.throw(_("Price Drop per Step must be more than 0."))
			if (self.step_interval_seconds or 0) <= 0:
				frappe.throw(_("Step Interval must be more than 0 seconds."))
			self.reserve_price = 0

	def validate_holds(self) -> None:
		provider = holds.require_provider(self.payment_gateway_account)
		days = (
			cast("datetime", get_datetime(self.ends_at)) - cast("datetime", get_datetime(self.starts_at))
		).total_seconds() / SECONDS_PER_DAY
		if days > provider.max_hold_days:
			frappe.throw(
				_("This gateway keeps a hold for {0} days; an Authorize at Bid auction can't run longer.").format(
					provider.max_hold_days
				)
			)

	def validate_best_offer(self) -> None:
		if (self.buy_now_price or 0) <= 0:
			frappe.throw(_("A Best Offer listing needs its asking price in Buy It Now Price."))
		accept, decline = self.auto_accept_offer or 0, self.auto_decline_offer or 0
		if accept and accept >= self.buy_now_price:
			frappe.throw(_("Auto-Accept Offers From must be below the asking price."))
		if accept and decline and decline > accept:
			frappe.throw(_("Auto-Decline Offers Below can't be above Auto-Accept Offers From."))
		self.start_price = 0
		self.reserve_price = 0

	def validate_locked_terms(self) -> None:
		if self.is_new() or not self.bid_count:
			return
		changed = [field for field in TERMS_FIELDS if self.has_value_changed(field)]
		if changed:
			labels = ", ".join(self.meta.get_label(field) for field in changed)
			frappe.throw(_("{0} can't change once bidding has started.").format(labels))

	def make_route(self) -> str:
		# Titles repeat ("Pokemon booster box"), so the route carries part of the random name.
		return f"{ROUTE_PREFIX}/{self.scrubbed_title()}-{str(self.name)[:ROUTE_SUFFIX_LENGTH]}"

	def get_context(self, context: Any) -> None:
		if not stores.visible(self):
			raise frappe.PageDoesNotExistError
		context.no_cache = 1
		context.state = engine.public_state(self, frappe.session.user)
		context.headline = display.headline(context.state)
		context.format_label = display.format_label(self.auction_type)
		context.lot_image = display.lot_image(self)
		context.lot_description = display.lot_description(self)
		context.parents = [{"route": "auctions", "title": _("Auctions")}]
