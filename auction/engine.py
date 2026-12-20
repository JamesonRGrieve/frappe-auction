# SPDX-License-Identifier: AGPL-3.0-or-later
"""Applies ``auction.rules`` to auctions in the database: bids, Dutch and Buy It Now purchases, Best Offer
offers, card holds, the scheduled open and close, and settlement (``auction.settlement``).

Every write to an auction first locks its row (``SELECT … FOR UPDATE``), so two bids arriving together are
judged one after the other, each against the bids before it. The lock is held until the request's
transaction commits.

Each bid, purchase or offer is an Auction Bid row. On an auction that settles "After Close" a row takes
effect as soon as it is made. On one that holds payment ("Authorize at Bid") it waits, uncounted, until the
buyer's gateway reports the hold (``hold_authorized``), and is judged again then: the auction may have moved
while the buyer authorized.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

import frappe
from auction import display, holds, notify, rules, settlement
from auction.rules import Bid, BidRejected
from frappe import _
from frappe.utils import cint, flt, fmt_money, get_datetime, now_datetime

if TYPE_CHECKING:
	from collections.abc import Mapping
	from typing import Protocol, TypedDict

	from auction.auction.doctype.auction.auction import Auction
	from auction.auction.doctype.auction_bid.auction_bid import AuctionBid

	class BidRow(Protocol):
		"""An Auction Bid as the engine reads it: a new row (a `frappe._dict`), a query row (also a `_dict`) or the
		document. `amount` and `qty` are Any because they are Decimal in a new row and float in a stored one."""

		name: str
		bid_type: str
		bidder: str
		customer: str | None
		amount: Any
		qty: Any
		hold_status: str | None
		hold_reference: str | None
		hold_amount: float | None
		offer_status: str | None

		get: Callable[[str], object]

		db_set: Callable[..., None]

	class BidQueryRow(TypedDict):
		"""The columns of `ROW_FIELDS`, as `frappe.get_all` returns them."""

		name: str
		bid_type: str
		bidder: str
		customer: str | None
		amount: float
		qty: float
		placed_at: datetime
		offer_status: str | None
		is_winner: int
		units_won: float
		hold_status: str | None
		hold_reference: str | None
		hold_amount: float

	class HoldQueryRow(TypedDict):
		"""The columns `_release_holds` and `_set_pending_offers` select."""

		name: str
		hold_status: str | None
		hold_reference: str | None

	class HoldState(TypedDict):
		status: str | None
		error: str | None

	class LatestHold(TypedDict):
		"""The columns `_latest_hold` selects."""

		hold_status: str | None
		hold_error: str | None

	class Party(Protocol):
		"""What `customer_for` reads of the webshop's party."""

		doctype: str
		name: str

	class Terms(TypedDict):
		start: Decimal
		increment: Decimal
		reserve: Decimal | None


# A page payload, read by key: the keys a format doesn't have are left out, so one shape can't name them all.
type Payload = dict[str, Any]

SCHEDULED = "Scheduled"
OPEN = "Open"
SOLD = "Sold"
UNSOLD = "Unsold"
CLOSED_STATUSES = (SOLD, UNSOLD)
DEFAULT_CURRENCY_PRECISION = 2

# Auction Bid types.
BID = "Bid"
BUY_NOW = "Buy Now"
OFFER = "Offer"
PURCHASE = "Purchase"
# The Auction Bid rows a format's page reads; the rest read bids.
ROW_TYPE = {rules.DUTCH: PURCHASE, rules.BEST_OFFER: OFFER}

# Payment timing.
AFTER_CLOSE = "After Close"
AUTHORIZE_AT_BID = "Authorize at Bid"
PAYMENT_TIMINGS = (AFTER_CLOSE, AUTHORIZE_AT_BID)

# Auction Bid hold statuses. A row awaiting authorization, or whose hold failed, doesn't count.
NOT_REQUIRED = "Not Required"
AWAITING = "Awaiting Authorization"
AUTHORIZED = "Authorized"
RELEASED = "Released"
CAPTURED = "Captured"
FAILED = "Failed"
UNCOUNTED_HOLDS = (AWAITING, FAILED)

# Formats whose unpaid winner can lose the lot to the next bidder (Winner Pays Within).
FALLBACK_FORMATS = (rules.ENGLISH, rules.SEALED)


def _precision() -> int:
	return cint(frappe.db.get_default("currency_precision")) or DEFAULT_CURRENCY_PRECISION


def money(value: object) -> Decimal:
	"""A currency amount from the database or a request, rounded to the site's currency precision."""
	try:
		amount = Decimal(str(value).strip())
	except (InvalidOperation, AttributeError) as error:
		raise BidRejected(_("Enter an amount.")) from error
	if not amount.is_finite():
		raise BidRejected(_("Enter an amount."))
	return Decimal(str(flt(amount, _precision())))


def _optional_money(value: object) -> Decimal | None:
	return money(value) if value else None


def _qty(value: object) -> Decimal:
	return Decimal(str(flt(cast("float", value))))


def _units(value: object) -> Decimal:
	try:
		return Decimal(str(value).strip())
	except (InvalidOperation, AttributeError) as error:
		raise BidRejected(_("Choose at least one unit.")) from error


def _dt(value: object) -> datetime:
	return get_datetime(cast("str | datetime | None", value))


def _locked(name: str) -> Auction:
	if not frappe.db.sql("select name from `tabAuction` where name = %s for update", name):
		raise frappe.DoesNotExistError(_("Auction {0} not found").format(name))
	return cast("Auction", frappe.get_doc("Auction", name))


ROW_FIELDS = [
	"name",
	"bid_type",
	"bidder",
	"customer",
	"amount",
	"qty",
	"placed_at",
	"offer_status",
	"is_winner",
	"units_won",
	"hold_status",
	"hold_reference",
	"hold_amount",
]


def _bid_rows(name: str, bid_type: str = BID) -> list[BidQueryRow]:
	"""The rows of one type that count: every one but those awaiting or failing a hold."""
	return cast(
		"list[BidQueryRow]",
		frappe.get_all(
			"Auction Bid",
			filters={"auction": name, "bid_type": bid_type, "hold_status": ["not in", UNCOUNTED_HOLDS]},
			fields=ROW_FIELDS,
			order_by="placed_at asc, creation asc",
		),
	)


def _as_bid(row: BidQueryRow | BidRow) -> Bid:
	"""``row`` is a query row or an Auction Bid document; ``get`` reads both."""
	return Bid(
		bidder=str(row.get("bidder")),
		amount=money(row.get("amount")),
		placed=_dt(row.get("placed_at")),
		qty=_qty(row.get("qty")),
	)


def _bids(name: str) -> list[Bid]:
	return [_as_bid(row) for row in _bid_rows(name)]


def recount(auction_name: str) -> None:
	"""Sets the stored `bid_count` (the desk list's Bids) from the rows that count, as `public_state` counts them.
	Auction Bid runs it after every insert, so a row made outside the engine (a seed) is counted too."""
	auction_type = str(frappe.db.get_value("Auction", auction_name, "auction_type") or "")
	count = len(_bid_rows(auction_name, ROW_TYPE.get(auction_type, BID)))
	frappe.db.set_value("Auction", auction_name, "bid_count", count, update_modified=False)


def _update(auction: Auction, **values: object) -> None:
	frappe.db.set_value("Auction", str(auction.name), values)
	auction.update(values)


def is_open(auction: Auction, now: datetime) -> bool:
	return (
		bool(auction.published)
		and auction.status not in CLOSED_STATUSES
		and _dt(auction.starts_at) <= now < _dt(auction.ends_at)
	)


def _require_open(auction: Auction, now: datetime) -> None:
	if not is_open(auction, now):
		raise BidRejected(_("This auction isn't open."))


def holds_payment(auction: Auction) -> bool:
	return auction.payment_timing == AUTHORIZE_AT_BID


def customer_for(user: str) -> str:
	"""The Customer a signed-in buyer buys as: the one their account is a portal user of, or, with the webshop
	installed, the one the webshop finds or makes for them (as its checkout does)."""
	if not user or user == "Guest":
		raise BidRejected(_("Sign in to bid."))
	customers = cast(
		"list[str]",
		frappe.get_all("Portal User", filters={"user": user, "parenttype": "Customer"}, pluck="parent"),
	)
	if customers:
		return customers[0]
	if "webshop" in frappe.get_installed_apps():
		get_party = cast(
			"Callable[[str], Party | None]",
			import_module("webshop.webshop.shopping_cart.cart").get_party,
		)
		party = get_party(user)
		if party and party.doctype == "Customer":
			return str(party.name)
	raise BidRejected(_("Your account can't buy yet. Please contact us."))


def _terms(auction: Auction) -> Terms:
	return {
		"start": money(auction.start_price or 0),
		"increment": money(auction.bid_increment or 0),
		"reserve": _optional_money(auction.reserve_price),
	}


def english_standing(auction: Auction, bids: list[Bid]) -> rules.Standing:
	terms = _terms(auction)
	return rules.english_standing(bids, terms["start"], terms["increment"], terms["reserve"])


def sealed_standing(auction: Auction, bids: list[Bid]) -> rules.Standing:
	return rules.sealed_standing(
		bids, money(auction.start_price), _optional_money(auction.reserve_price), auction.sealed_pricing
	)


def dutch_price(auction: Auction, at: datetime) -> Decimal:
	return rules.dutch_price_at(
		money(auction.start_price),
		money(auction.floor_price),
		money(auction.price_step),
		timedelta(seconds=cint(auction.step_interval_seconds)),
		_dt(auction.starts_at),
		at,
	)


def units_left(auction: Auction) -> Decimal:
	return _qty(auction.quantity) - _qty(auction.units_sold)


# Checks. Each runs when a row is made, and again when its hold is authorized.


def _check(auction: Auction, row: BidRow) -> None:
	"""Refuses a row the auction can't take now, judged against the rows that count."""
	if row.bid_type == BID:
		bids = _bids(str(auction.name))
		bid = _as_bid(row)
		if auction.auction_type == rules.ENGLISH:
			terms = _terms(auction)
			rules.check_english_bid(bids, bid, terms["start"], terms["increment"], terms["reserve"])
		elif auction.auction_type == rules.UNIFORM:
			rules.check_uniform_bid(bids, bid, money(auction.start_price), _qty(auction.quantity))
		else:
			rules.check_sealed_bid(bids, bid, money(auction.start_price))
	elif row.bid_type == PURCHASE:
		rules.check_dutch_accept(units_left(auction), _qty(row.qty))
	elif row.bid_type == BUY_NOW:
		standing = (
			english_standing(auction, _bids(str(auction.name)))
			if auction.auction_type == rules.ENGLISH
			else rules.NO_BIDS
		)
		price = _optional_money(auction.buy_now_price)
		if price is None or not rules.buy_now_available(
			auction.auction_type, price, standing, _optional_money(auction.reserve_price)
		):
			raise BidRejected(_("Buy It Now isn't available on this auction now."))
	elif row.bid_type == OFFER:
		_offer_decision(auction, money(row.amount))
	else:
		raise ValueError(f"Unknown Auction Bid type {row.bid_type!r}")


def _offer_decision(auction: Auction, amount: Decimal) -> str:
	return rules.offer_decision(
		amount,
		money(auction.buy_now_price),
		_optional_money(auction.auto_accept_offer),
		_optional_money(auction.auto_decline_offer),
	)


# Making rows.


def _make_row(auction: Auction, user: str, amount: Decimal, qty: Decimal, now: datetime, bid_type: str) -> BidRow:
	"""A row as it will be stored, checked before anything is written."""
	row = cast(
		"BidRow",
		frappe._dict(
			bid_type=bid_type,
			bidder=user,
			customer=customer_for(user),
			amount=amount,
			qty=qty,
			placed_at=now,
		),
	)
	_check(auction, row)
	return row


def _submit_row(auction: Auction, row: BidRow, now: datetime) -> Payload:
	"""Stores a checked row. After Close: it takes effect now. Authorize at Bid: it waits for its hold, and the
	result carries the page where the buyer authorizes it."""
	held = holds_payment(auction)
	doc = frappe.get_doc(
		{
			"doctype": "Auction Bid",
			"auction": auction.name,
			**cast("Mapping[str, object]", row),
			"hold_status": AWAITING if held else NOT_REQUIRED,
			"hold_amount": row.amount * row.qty if held else 0,
		}
	).insert(ignore_permissions=True)
	if held:
		return public_state(auction, row.bidder, now) | {"authorize_url": holds.request(auction, cast("BidRow", doc))}
	result = _apply(auction, cast("BidRow", doc), now)
	return public_state(auction, row.bidder, now) | result


def place_bid(name: str, amount: object, user: str, now: datetime | None = None, qty: object = None) -> Payload:
	"""An English bid (the bidder's maximum), a Sealed bid, or a Uniform Price bid for `qty` units."""
	now = now or now_datetime()
	auction = _locked(name)
	_require_open(auction, now)
	if auction.auction_type == rules.DUTCH:
		raise BidRejected(_("This is a Dutch auction: accept the price instead of bidding."))
	if auction.auction_type == rules.BEST_OFFER:
		raise BidRejected(_("This listing takes offers, not bids."))
	units = _units(qty) if auction.auction_type == rules.UNIFORM else _qty(auction.quantity)
	return _submit_row(auction, _make_row(auction, user, money(amount), units, now, BID), now)


def accept_price(name: str, qty: object, user: str, now: datetime | None = None) -> Payload:
	"""A Dutch purchase: `qty` units at the clock price of this moment."""
	now = now or now_datetime()
	auction = _locked(name)
	_require_open(auction, now)
	if auction.auction_type != rules.DUTCH:
		raise BidRejected(_("Only a Dutch auction can be bought at the current price."))
	row = _make_row(auction, user, dutch_price(auction, now), _units(qty), now, PURCHASE)
	return _submit_row(auction, row, now)


def buy_now(name: str, user: str, now: datetime | None = None) -> Payload:
	"""Ends an English, Sealed or Best Offer auction by buying the lot at its Buy It Now price."""
	now = now or now_datetime()
	auction = _locked(name)
	_require_open(auction, now)
	price = _optional_money(auction.buy_now_price) or Decimal(0)
	return _submit_row(auction, _make_row(auction, user, price, _qty(auction.quantity), now, BUY_NOW), now)


def make_offer(name: str, amount: object, user: str, now: datetime | None = None) -> Payload:
	"""An offer below a Best Offer listing's asking price. It replaces the buyer's own pending offer, and is
	accepted or declined at once when it crosses the seller's thresholds."""
	now = now or now_datetime()
	auction = _locked(name)
	_require_open(auction, now)
	if auction.auction_type != rules.BEST_OFFER:
		raise BidRejected(_("This auction doesn't take offers."))
	return _submit_row(auction, _make_row(auction, user, money(amount), _qty(auction.quantity), now, OFFER), now)


# Holds.


def hold_authorized(bid_name: str, hold_reference: str, now: datetime | None = None) -> None:
	"""Called by the gateway once it holds a row's amount. The row is judged again against the auction as it
	is now: refused, its hold is released and the row fails; accepted, it takes effect."""
	now = now or now_datetime()
	auction, row = _awaiting(bid_name)
	if row is None:
		return
	# Judged while still uncounted, so the row isn't measured against itself.
	try:
		_require_open(auction, now)
		_check(auction, cast("BidRow", row))
	except BidRejected as refused:
		row.db_set({"hold_status": AUTHORIZED, "hold_reference": hold_reference})
		_release(auction, cast("BidRow", row))
		row.db_set({"hold_status": FAILED, "hold_error": str(refused)})
		return
	row.db_set({"hold_status": AUTHORIZED, "hold_reference": hold_reference})
	_apply(auction, cast("BidRow", row), now)


def hold_failed(bid_name: str, reason: str) -> None:
	"""Called by the gateway when the buyer's card won't hold the amount."""
	_auction, row = _awaiting(bid_name)
	if row is not None:
		row.db_set({"hold_status": FAILED, "hold_error": reason})


def _awaiting(bid_name: str) -> tuple[Auction, AuctionBid | None]:
	auction_name = cast("str | None", frappe.db.get_value("Auction Bid", bid_name, "auction"))
	if not auction_name:
		raise frappe.DoesNotExistError(_("Auction Bid {0} not found").format(bid_name))
	auction = _locked(auction_name)
	row: AuctionBid = cast("AuctionBid", frappe.get_doc("Auction Bid", bid_name))
	# A gateway may report twice; only the first report of a waiting row counts.
	return auction, row if row.hold_status == AWAITING else None


def _release(auction: Auction, row: BidRow) -> None:
	"""Lets a row's hold go. A gateway that fails to release leaves the hold Authorized and an Error Log entry,
	and doesn't undo the sale or close that released it. ``row`` is a query row or an Auction Bid document."""
	if row.get("hold_status") != AUTHORIZED:
		return
	name = cast("str", row.get("name"))
	try:
		holds.release(auction, cast("str", row.get("hold_reference")))
	except Exception:
		frappe.log_error(
			title=f"Auction Bid {name}: releasing the hold failed",
			reference_doctype="Auction Bid",
			reference_name=name,
		)
		return
	frappe.db.set_value("Auction Bid", name, "hold_status", RELEASED)


def _release_holds(auction: Auction, keep: tuple[str, ...] = (), bidder: str | None = None) -> None:
	filters: dict[str, object] = {"auction": auction.name, "hold_status": AUTHORIZED}
	if bidder:
		filters["bidder"] = bidder
	rows = cast(
		"list[HoldQueryRow]",
		frappe.get_all("Auction Bid", filters=filters, fields=["name", "hold_status", "hold_reference"]),
	)
	for row in rows:
		if str(row["name"]) not in keep:
			_release(auction, cast("BidRow", row))


# Effects.


def _apply(auction: Auction, row: BidRow, now: datetime) -> dict[str, str]:
	"""Gives a checked row its effect. Returns what the buyer should be told beyond the page state (the
	document a purchase made)."""
	if row.bid_type == BID:
		_apply_bid(auction, row, now)
		return {}
	if row.bid_type == PURCHASE:
		return _apply_purchase(auction, row, now)
	if row.bid_type == BUY_NOW:
		made = _sell_lot(auction, row, money(row.amount), now)
		return {made.field: made.name}
	return _apply_offer(auction, row, now)


def _apply_bid(auction: Auction, row: BidRow, now: datetime) -> None:
	bids = _bids(str(auction.name))
	values: dict[str, object] = {"bid_count": len(bids), "status": OPEN}
	if auction.auction_type == rules.ENGLISH:
		before = english_standing(auction, [bid for bid in bids if bid != _as_bid(row)])
		standing = english_standing(auction, bids)
		values["current_price"] = standing.price
		window = timedelta(minutes=cint(auction.extend_window_minutes))
		values["ends_at"] = rules.extended_end(_dt(auction.ends_at), now, window)
		if before.leader and before.leader != standing.leader:
			_release_holds(auction, bidder=before.leader)
	_update(auction, **values)


def _apply_purchase(auction: Auction, row: BidRow, now: datetime) -> dict[str, str]:
	units = _qty(row.qty)
	made = settle(auction, row, units, money(row.amount))
	frappe.db.set_value("Auction Bid", row.name, {"is_winner": 1, "units_won": units, made.field: made.name})
	sold = _qty(auction.units_sold) + units
	values: dict[str, object] = {
		"units_sold": sold,
		"current_price": money(row.amount),
		"bid_count": cint(auction.bid_count) + 1,
		"status": OPEN,
	}
	if sold >= _qty(auction.quantity):
		values.update(status=SOLD, closed_at=now)
	_update(auction, **values)
	return {made.field: made.name}


def _apply_offer(auction: Auction, row: BidRow, now: datetime) -> dict[str, str]:
	decision = _offer_decision(auction, money(row.amount))
	_set_pending_offers(auction, rules.OFFER_REPLACED, bidder=row.bidder)
	frappe.db.set_value("Auction Bid", row.name, "offer_status", decision)
	row.offer_status = decision
	_update(auction, bid_count=cint(auction.bid_count) + 1, status=OPEN)
	if decision == rules.OFFER_DECLINED:
		_release(auction, row)
	if decision == rules.OFFER_ACCEPTED:
		made = _sell_lot(auction, row, money(row.amount), now)
		return {made.field: made.name}
	return {}


def _sell_lot(auction: Auction, row: BidRow, price: Decimal, now: datetime) -> settlement.Settlement:
	"""Sells an English, Sealed or Best Offer lot to one buyer at `price`. Pending offers are declined, and
	every other hold is released."""
	made = settle(auction, row, _qty(auction.quantity), price)
	frappe.db.set_value("Auction Bid", row.name, {"is_winner": 1, made.field: made.name})
	_set_pending_offers(auction, rules.OFFER_DECLINED)
	_release_holds(auction, keep=(row.name,))
	_update(
		auction,
		status=SOLD,
		closed_at=now,
		current_price=price,
		winning_bidder=row.bidder,
		winning_customer=row.customer,
		**{made.field: made.name},
	)
	return made


def _set_pending_offers(auction: Auction, status: str, bidder: str | None = None) -> None:
	filters: dict[str, object] = {"auction": auction.name, "bid_type": OFFER, "offer_status": rules.OFFER_PENDING}
	if bidder:
		filters["bidder"] = bidder
	rows = cast(
		"list[HoldQueryRow]",
		frappe.get_all("Auction Bid", filters=filters, fields=["name", "hold_status", "hold_reference"]),
	)
	for pending in rows:
		pending_name = str(pending["name"])
		frappe.db.set_value("Auction Bid", pending_name, "offer_status", status)
		_release(auction, cast("BidRow", pending))
		if status == rules.OFFER_DECLINED:
			notify.offer_declined(auction, pending_name)


def _pending_offer(bid_name: str) -> tuple[Auction, AuctionBid]:
	auction_name = cast("str | None", frappe.db.get_value("Auction Bid", bid_name, "auction"))
	if not auction_name:
		raise frappe.DoesNotExistError(_("Offer {0} not found").format(bid_name))
	auction = _locked(auction_name)
	row: AuctionBid = cast("AuctionBid", frappe.get_doc("Auction Bid", bid_name))
	if row.bid_type != OFFER or row.offer_status != rules.OFFER_PENDING:
		raise BidRejected(_("Only a pending offer can be answered."))
	if auction.status in CLOSED_STATUSES:
		raise BidRejected(_("This listing has closed."))
	return auction, row


def accept_offer(bid_name: str, now: datetime | None = None) -> str:
	"""The seller accepts a pending offer: the lot is sold to that buyer at the offer. Returns the order or
	invoice made."""
	now = now or now_datetime()
	auction, row = _pending_offer(bid_name)
	row.db_set("offer_status", rules.OFFER_ACCEPTED)
	return _sell_lot(auction, cast("BidRow", row), money(row.amount), now).name


def decline_offer(bid_name: str) -> None:
	auction, row = _pending_offer(bid_name)
	row.db_set("offer_status", rules.OFFER_DECLINED)
	_release(auction, cast("BidRow", row))
	notify.offer_declined(auction, cast("str", row.name))


# Closing.


def close(name: str, now: datetime | None = None) -> str:
	"""Settles an auction whose end has passed. Returns its final status."""
	now = now or now_datetime()
	auction = _locked(name)
	if auction.status in CLOSED_STATUSES:
		return auction.status
	if now < _dt(auction.ends_at):
		raise ValueError(f"Auction {name} hasn't ended")
	if auction.auction_type == rules.DUTCH:
		status = SOLD if flt(auction.units_sold) > 0 else UNSOLD
		_update(auction, status=status, closed_at=now)
		return status
	if auction.auction_type == rules.BEST_OFFER:
		_set_pending_offers(auction, rules.OFFER_EXPIRED)
		return _unsold(auction, now)
	if auction.auction_type == rules.UNIFORM:
		return _close_uniform(auction, now)
	rows = _bid_rows(str(auction.name))
	bids = [_as_bid(row) for row in rows]
	if auction.auction_type == rules.ENGLISH:
		standing = english_standing(auction, bids)
	else:
		standing = sealed_standing(auction, bids)
	if not standing.sells or standing.leader is None or standing.price is None:
		return _unsold(auction, now, standing.price)
	winning = next(
		row for row in rows if row["bidder"] == standing.leader and money(row["amount"]) == standing.leader_amount
	)
	_sell_lot(auction, cast("BidRow", winning), standing.price, now)
	_start_payment_clock(auction, now)
	return SOLD


def _unsold(auction: Auction, now: datetime, price: Decimal | None = None) -> str:
	_release_holds(auction)
	values: dict[str, object] = {"status": UNSOLD, "closed_at": now}
	if price is not None:
		# Currency columns are NOT NULL: an auction with no bids keeps its price as it was.
		values["current_price"] = price
	_update(auction, **values)
	return UNSOLD


def _close_uniform(auction: Auction, now: datetime) -> str:
	rows = _bid_rows(str(auction.name))
	price, won = rules.uniform_result(
		[_as_bid(row) for row in rows],
		_qty(auction.quantity),
		money(auction.start_price),
		_optional_money(auction.reserve_price),
	)
	if price is None:
		return _unsold(auction, now)
	winners: list[str] = []
	for allocation in won:
		row = next(r for r in rows if _as_bid(r) == allocation.bid)
		made = settle(auction, cast("BidRow", row), allocation.units, price)
		frappe.db.set_value(
			"Auction Bid", row["name"], {"is_winner": 1, "units_won": allocation.units, made.field: made.name}
		)
		winners.append(str(row["name"]))
	_release_holds(auction, keep=tuple(winners))
	_update(
		auction,
		status=SOLD,
		closed_at=now,
		current_price=price,
		units_sold=sum((a.units for a in won), Decimal(0)),
	)
	return SOLD


# Runner-up fallback: an English or Sealed winner who doesn't pay in time loses the lot to the next bidder.


def _start_payment_clock(auction: Auction, now: datetime) -> None:
	hours = cint(auction.pay_within_hours)
	if hours > 0 and auction.auction_type in FALLBACK_FORMATS:
		_update(auction, payment_due_at=now + timedelta(hours=hours))


def _current_settlement(auction: Auction) -> settlement.Settlement:
	if auction.settle_as == settlement.SALES_INVOICE:
		return settlement.Settlement(settlement.SALES_INVOICE, str(auction.sales_invoice))
	return settlement.Settlement(settlement.SALES_ORDER, str(auction.sales_order))


def _runner_up(auction: Auction) -> tuple[BidQueryRow, Decimal] | None:
	"""The next bidder to offer the lot to, at their own highest bid: the highest bid from anyone who hasn't
	already won and failed to pay, if it meets the start price and the reserve. Ties go to the earlier bid."""
	defaulted = set(
		cast(
			"list[str]",
			frappe.get_all("Auction Bid", filters={"auction": auction.name, "payment_defaulted": 1}, pluck="bidder"),
		)
	)
	rows = [row for row in _bid_rows(str(auction.name)) if row["bidder"] not in defaulted]
	if not rows:
		return None
	best = max(rows, key=lambda row: (money(row["amount"]), -_dt(row["placed_at"]).timestamp()))
	price = money(best["amount"])
	reserve = _optional_money(auction.reserve_price)
	if price < money(auction.start_price) or (reserve is not None and price < reserve):
		return None
	return best, price


def fall_back(name: str, now: datetime | None = None) -> str:
	"""Once a winner's payment is due: paid in full, the sale stands. Unpaid, the winner's order or invoice and
	its Payment Request are cancelled, any hold of theirs released, and the lot is sold to the runner-up, who
	gets the same time to pay; with no runner-up left the auction ends Unsold. A part-paid sale is left for
	staff, with an Error Log. Returns what happened."""
	now = now or now_datetime()
	auction = _locked(name)
	if auction.status != SOLD or not auction.payment_due_at or now < _dt(auction.payment_due_at):
		return "Not Due"
	made = _current_settlement(auction)
	owed = settlement.outstanding(made)
	if owed <= 0:
		_update(auction, payment_due_at=None)
		return "Paid"
	total = settlement.payable(frappe.get_doc(made.doctype, made.name))
	if owed < total:
		_update(auction, payment_due_at=None)
		frappe.log_error(
			title=f"Auction {name}: the winner paid part, so the lot wasn't offered to the next bidder",
			reference_doctype="Auction",
			reference_name=name,
		)
		return "Part Paid"
	winner = cast(
		"list[HoldQueryRow]",
		frappe.get_all(
			"Auction Bid", filters={"auction": name, "is_winner": 1}, fields=["name", "hold_status", "hold_reference"]
		),
	)
	_as_administrator(lambda: settlement.cancel(made))
	for row in winner:
		frappe.db.set_value("Auction Bid", row["name"], {"is_winner": 0, "payment_defaulted": 1})
		_release(auction, cast("BidRow", row))
	next_bid = _runner_up(auction)
	if next_bid is None:
		_update(
			auction,
			status=UNSOLD,
			winning_bidder=None,
			winning_customer=None,
			payment_due_at=None,
			**{made.field: None},
		)
		return UNSOLD
	row, price = next_bid
	sold = settle(auction, cast("BidRow", row), _qty(auction.quantity), price)
	frappe.db.set_value("Auction Bid", row["name"], {"is_winner": 1, sold.field: sold.name})
	_update(
		auction,
		current_price=price,
		winning_bidder=row["bidder"],
		winning_customer=row["customer"],
		payment_due_at=now + timedelta(hours=cint(auction.pay_within_hours)),
		**{sold.field: sold.name},
	)
	return "Runner-Up"


# Settlement.


def _as_administrator[T](action: Callable[[], T]) -> T:
	"""Settlement creates accounting documents the buyer may not create, whoever triggered it (a buyer's
	request, a gateway's callback, or the scheduler)."""
	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		return action()
	finally:
		frappe.set_user(user)


def settle(auction: Auction, row: BidRow, qty: Decimal, rate: Decimal) -> settlement.Settlement:
	"""The buyer's submitted order or invoice. A held row's hold is captured (up to what it holds) and booked as
	a Payment Entry; whatever is still owed gets a Payment Request when the auction names a gateway."""

	def make() -> settlement.Settlement:
		made, document = settlement.create(auction, cast("str", row.customer), qty, rate)
		if row.hold_status == AUTHORIZED:
			amount = min(money(row.hold_amount), money(settlement.payable(document)))
			transaction_id = holds.capture(auction, cast("str", row.hold_reference), amount)
			settlement.book_payment(auction, made, amount, transaction_id)
			frappe.db.set_value("Auction Bid", row.name, "hold_status", CAPTURED)
		settlement.request_payment(auction, made, row.bidder)
		return made

	return _as_administrator(make)


def open_and_close_due(now: datetime | None = None) -> None:
	"""Scheduled every minute: opens auctions whose start has come, settles those whose end has passed, and
	passes an unpaid lot to the next bidder once its payment is due (``fall_back``). Each auction commits on
	its own; one that fails keeps its error and is skipped until someone clears it."""
	now = now or now_datetime()
	frappe.db.set_value(
		"Auction",
		{"status": SCHEDULED, "starts_at": ["<=", now], "ends_at": [">", now]},
		"status",
		OPEN,
	)
	frappe.db.commit()
	due = frappe.get_all(
		"Auction",
		filters={
			"status": ["in", (SCHEDULED, OPEN)],
			"ends_at": ["<=", now],
			"settlement_error": ["is", "not set"],
		},
		pluck="name",
	)
	for name in due:
		_each(name, lambda name=name: close(name, now), "settlement failed")
	unpaid = frappe.get_all(
		"Auction",
		filters={"status": SOLD, "payment_due_at": ["<=", now], "settlement_error": ["is", "not set"]},
		pluck="name",
	)
	for name in unpaid:
		_each(name, lambda name=name: fall_back(name, now), "fallback to the next bidder failed")


def _each(name: str, action: Callable[[], object], failure: str) -> None:
	"""Runs one auction's scheduled step in its own transaction. A failure is rolled back and kept on the
	auction as its settlement error, which stops the scheduler retrying it until someone clears it."""
	try:
		action()
		frappe.db.commit()
	except Exception as error:
		frappe.db.rollback()
		frappe.db.set_value("Auction", name, "settlement_error", str(error) or type(error).__name__)
		frappe.log_error(title=f"Auction {name}: {failure}", reference_doctype="Auction", reference_name=name)
		frappe.db.commit()


# What visitors see.


def public_state(auction: Auction, user: str, now: datetime | None = None) -> Payload:
	"""What a visitor may see of an auction now. Sealed and Uniform Price bids stay hidden until the close;
	nobody's identity, maximum or offer is shown except the visitor's own."""
	now = now or now_datetime()
	starts = _dt(auction.starts_at)
	ends = _dt(auction.ends_at)
	closed = auction.status in CLOSED_STATUSES
	if closed:
		status = auction.status
	elif now < starts:
		status = SCHEDULED
	elif now < ends:
		status = OPEN
	else:
		status = "Closing"
	signed_in = bool(user and user != "Guest")
	state: Payload = {
		"name": auction.name,
		"auction_type": auction.auction_type,
		"status": status,
		"open": is_open(auction, now),
		"currency": auction.currency,
		"quantity": flt(auction.quantity),
		"seconds_to_start": max(0, int((starts - now).total_seconds())),
		"seconds_to_end": max(0, int((ends - now).total_seconds())),
		"starts_at_text": display.site_time(starts),
		"ends_at_text": display.site_time(ends),
		"starts_at_iso": display.instant(starts),
		"ends_at_iso": display.instant(ends),
		"signed_in": signed_in,
		"payment_timing": auction.payment_timing or AFTER_CLOSE,
	}
	rows = _bid_rows(str(auction.name), ROW_TYPE.get(auction.auction_type, BID))
	# Counted from the rows the history is drawn from, never the stored `bid_count`, so the page can't say
	# "0 bids" over a history line (a row made outside the engine, as a seed does, never updates the field).
	state["bid_count"] = len(rows)
	own = [row for row in rows if row["bidder"] == user] if signed_in else []
	your_best = flt(max(row["amount"] for row in own)) if own else None
	standing = rules.NO_BIDS
	if auction.auction_type == rules.ENGLISH:
		standing = english_standing(auction, [_as_bid(row) for row in rows])
		terms = _terms(auction)
		state |= {
			"current_price": flt(standing.price) if standing.price is not None else None,
			"minimum_bid": flt(rules.english_minimum_bid(standing, terms["start"], terms["increment"])),
			"you_lead": signed_in and standing.leader == user,
			"your_max": your_best,
			"reserve_met": standing.reserve_met if terms["reserve"] else None,
		}
	elif auction.auction_type in rules.BLIND_FORMATS:
		state |= {
			"minimum_bid": flt(auction.start_price),
			"your_bid": your_best,
			"current_price": flt(auction.current_price) if closed and auction.current_price else None,
		}
		if auction.auction_type == rules.SEALED:
			state["sealed_pricing"] = auction.sealed_pricing
		else:
			best_own = max(own, key=lambda row: (flt(row["amount"]), _dt(row["placed_at"]))) if own else None
			state |= {
				"your_qty": flt(best_own["qty"]) if best_own else None,
				"you_won_units": sum(flt(row["units_won"]) for row in own if row["is_winner"]),
			}
	elif auction.auction_type == rules.BEST_OFFER:
		latest = own[-1] if own else None
		state |= {
			"asking_price": flt(auction.buy_now_price),
			"current_price": flt(auction.current_price) if closed and auction.current_price else None,
			"your_offer": flt(latest["amount"]) if latest else None,
			"your_offer_status": latest["offer_status"] if latest else None,
		}
	else:
		state |= {
			"current_price": flt(dutch_price(auction, min(max(now, starts), ends))),
			"floor_price": flt(auction.floor_price),
			"price_step": flt(auction.price_step),
			"step_interval_seconds": cint(auction.step_interval_seconds),
			"seconds_to_next_step": _seconds_to_next_step(auction, now),
			"units_left": flt(units_left(auction)),
			"you_bought": sum(flt(row["qty"]) for row in own),
		}
	price = _optional_money(auction.buy_now_price)
	if state["open"] and price and auction.auction_type != rules.BEST_OFFER:
		available = rules.buy_now_available(
			auction.auction_type, price, standing, _optional_money(auction.reserve_price)
		)
		state["buy_now_price"] = flt(price) if available else None
	if closed and auction.auction_type in (rules.ENGLISH, rules.SEALED, rules.BEST_OFFER):
		state["you_won"] = signed_in and auction.winning_bidder == user
	if signed_in and holds_payment(auction):
		state["your_hold"] = _latest_hold(auction, user)
	state["history"] = bid_history(auction, rows, user if signed_in else None)
	return state


HISTORY_LIMIT = 20


def bid_history(auction: Auction, rows: list[BidQueryRow], user: str | None) -> list[Payload]:
	"""The lot's public history, newest first: on English each bid that moved the shown price or the lead, with
	the price it showed and who led at it; on Dutch each purchase. Bidders are numbered in the order they first
	took part, and the visitor's own entries are marked. Sealed, Uniform Price and Best Offer show none: their
	bids are blind or private."""
	labels: dict[str, int] = {}
	for row in rows:
		labels.setdefault(str(row["bidder"]), len(labels) + 1)

	def entry(bidder: str, placed: datetime | str, price: object, qty: float | None = None) -> Payload:
		return {
			"at": display.site_time(placed),
			"at_iso": display.instant(placed),
			"bidder": _("Bidder {0}").format(labels[bidder]),
			"yours": bidder == user,
			"price": flt(cast("float", price)),
			"price_text": fmt_money(cast("float", price), currency=auction.currency),
			"qty": rules.units_text(_qty(qty)) if qty is not None else None,
		}

	if auction.auction_type == rules.ENGLISH:
		terms = _terms(auction)
		moves = rules.english_price_history(
			[_as_bid(row) for row in rows], terms["start"], terms["increment"], terms["reserve"]
		)
		# Each line names who led at that price, not who bid: a runner-up's bid lifts the leader's price.
		history = [entry(str(standing.leader), bid.placed, standing.price) for bid, standing in moves]
	elif auction.auction_type == rules.DUTCH:
		history = [entry(str(row["bidder"]), row["placed_at"], row["amount"], row["qty"]) for row in rows]
	else:
		history = []
	return history[::-1][:HISTORY_LIMIT]


def _latest_hold(auction: Auction, user: str) -> HoldState | None:
	"""The visitor's newest row's hold, counted or not, so they see one that is waiting or failed."""
	latest = cast(
		"list[LatestHold]",
		frappe.get_all(
			"Auction Bid",
			filters={"auction": auction.name, "bidder": user},
			fields=["hold_status", "hold_error"],
			order_by="placed_at desc, creation desc",
			limit=1,
		),
	)
	return {"status": latest[0]["hold_status"], "error": latest[0]["hold_error"]} if latest else None


def _seconds_to_next_step(auction: Auction, now: datetime) -> int | None:
	starts = _dt(auction.starts_at)
	interval = cint(auction.step_interval_seconds)
	if not interval or now < starts:
		return None
	return interval - int((now - starts).total_seconds()) % interval
