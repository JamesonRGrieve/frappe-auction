# SPDX-License-Identifier: AGPL-3.0-or-later
"""The methods an auction's web page calls, and the seller's answers to offers. Bidding, buying and offering
need a signed-in user; reading the state does not. A refusal from the rules reaches the caller as its message,
and the request's transaction rolls back."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

import frappe
from auction import display, engine, holds, stores
from auction.gateways.base import HoldRefused
from auction.rules import BidRejected
from frappe import _
from frappe.utils import get_datetime

if TYPE_CHECKING:
	from auction.auction.doctype.auction.auction import Auction
	from auction.auction.doctype.auction_bid.auction_bid import AuctionBid
	from auction.engine import BidRow, Payload

SELLER_ROLES = ("Sales Manager", "System Manager")

if TYPE_CHECKING:

	class HoldResult(TypedDict):
		"""What `confirm_hold` answers the gateway form with."""

		ok: bool
		return_url: str
		error: NotRequired[str]


def _published(name: str) -> Auction:
	auction: Auction = cast("Auction", frappe.get_doc("Auction", name))
	if not auction.published:
		raise frappe.DoesNotExistError
	stores.require_visible(auction)
	return auction


@contextmanager
def _refusals(title: str) -> Generator[None]:
	try:
		yield
	except BidRejected as rejected:
		frappe.throw(str(rejected), title=title)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_state(auction: str) -> Payload:
	return engine.public_state(_published(auction), frappe.session.user)


@frappe.whitelist(methods=["GET"])
def desk_state(auction: str) -> Payload:
	"""The live figures for the Auction form's head: what a visitor sees (so sealed bids stay hidden until the
	close), with the headline text, for anyone who may read the auction. Staff screens show site time unlabelled
	(FDM, 2026-12-10), so the start and end also come as the stored values for the form to format."""
	doc: Auction = cast("Auction", frappe.get_doc("Auction", auction))
	doc.check_permission("read")
	state = engine.public_state(doc, "Guest")
	return state | {
		"headline": display.headline(state),
		"starts_at": str(get_datetime(doc.starts_at)),
		"ends_at": str(get_datetime(doc.ends_at)),
	}


@frappe.whitelist(methods=["POST"])
def place_bid(auction: str, amount: str, qty: str | None = None) -> Payload:
	_published(auction)
	with _refusals(_("Bid not accepted")):
		return engine.place_bid(auction, amount, frappe.session.user, qty=qty)


@frappe.whitelist(methods=["POST"])
def accept_price(auction: str, qty: str = "1") -> Payload:
	_published(auction)
	with _refusals(_("Purchase not accepted")):
		return engine.accept_price(auction, qty, frappe.session.user)


@frappe.whitelist(methods=["POST"])
def buy_now(auction: str) -> Payload:
	_published(auction)
	with _refusals(_("Purchase not accepted")):
		return engine.buy_now(auction, frappe.session.user)


@frappe.whitelist(methods=["POST"])
def make_offer(auction: str, amount: str) -> Payload:
	_published(auction)
	with _refusals(_("Offer not accepted")):
		return engine.make_offer(auction, amount, frappe.session.user)


@frappe.whitelist(methods=["POST"])
def accept_offer(bid: str) -> str:
	frappe.only_for(SELLER_ROLES)
	with _refusals(_("Offer not accepted")):
		return engine.accept_offer(bid)


@frappe.whitelist(methods=["POST"])
def decline_offer(bid: str) -> None:
	frappe.only_for(SELLER_ROLES)
	with _refusals(_("Offer not declined")):
		engine.decline_offer(bid)


@frappe.whitelist(methods=["POST"])
def confirm_hold(bid: str, **payload: Any) -> HoldResult:
	"""The buyer's gateway form finished: check with the gateway that the amount is held, then let the row
	count (or fail it, with the gateway's reason)."""
	payload.pop("cmd", None)
	row: AuctionBid = cast("AuctionBid", frappe.get_doc("Auction Bid", bid))
	if row.bidder != frappe.session.user:
		raise frappe.PermissionError
	auction: Auction = cast("Auction", frappe.get_doc("Auction", row.auction))
	stores.require_visible(auction)
	adapter = holds.require_provider(auction.payment_gateway_account)
	hold = holds.hold_request(auction, cast("BidRow", row))
	try:
		reference = adapter.confirm(hold, payload)
	except HoldRefused as refused:
		engine.hold_failed(bid, str(refused))
		return {"ok": False, "error": str(refused), "return_url": hold.return_url}
	engine.hold_authorized(bid, reference)
	return {"ok": True, "return_url": hold.return_url}
