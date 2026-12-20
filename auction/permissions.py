# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sealed and Uniform Price bids stay secret until the close, from staff as well as bidders: before it, their
Auction Bid rows are hidden in the desk, list views and reports (which read through ``frappe.get_list``) from
everyone but System Managers. The engine reads with ``frappe.get_all`` and isn't affected."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import frappe
from auction.engine import CLOSED_STATUSES
from auction.rules import BLIND_FORMATS

if TYPE_CHECKING:
	from auction.auction.doctype.auction_bid.auction_bid import AuctionBid

SEES_SEALED_BIDS = "System Manager"


def _sees_everything(user: str | None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or SEES_SEALED_BIDS in frappe.get_roles(user)


def auction_bid_query(user: str | None = None) -> str:
	"""Rows of auctions that aren't blind, or have closed."""
	if _sees_everything(user):
		return ""
	formats = ", ".join(frappe.db.escape(f) for f in BLIND_FORMATS)
	closed = ", ".join(frappe.db.escape(s) for s in CLOSED_STATUSES)
	return (
		"`tabAuction Bid`.`auction` in (select `name` from `tabAuction` "
		f"where `auction_type` not in ({formats}) or `status` in ({closed}))"
	)


def auction_bid_has_permission(doc: AuctionBid, ptype: str | None = None, user: str | None = None) -> bool:
	"""False for a blind auction's row before its close. True otherwise: a has_permission hook can only deny,
	so True leaves the decision to the roles (and any falsy value, None included, would deny)."""
	del ptype
	if _sees_everything(user):
		return True
	raw = cast(
		"tuple[str | None, str | None] | None",
		frappe.db.get_value("Auction", doc.auction, ["auction_type", "status"]),
	)
	auction_type, status = raw or (None, None)
	return not (auction_type in BLIND_FORMATS and status not in CLOSED_STATUSES)
