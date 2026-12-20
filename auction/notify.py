# SPDX-License-Identifier: AGPL-3.0-or-later
"""The emails auctions send, each from an Email Template that staff can swap in Auction Settings. A failure to
send never undoes the sale or answer that sent it: it is an Error Log for staff to act on."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

import frappe
from frappe import _

if TYPE_CHECKING:
	from auction.auction.doctype.auction.auction import Auction
	from auction.auction.doctype.auction_bid.auction_bid import AuctionBid
	from erpnext.accounts.doctype.payment_request.payment_request import PaymentRequest

SETTINGS = "Auction Settings"
# Auction Settings field -> the template the app ships (auction/fixtures/email_template.json).
PAYMENT_REQUEST = ("payment_request_template", "Auction Payment Request")
OFFER_DECLINED = ("offer_declined_template", "Auction Offer Declined")


def template_for(which: tuple[str, str]) -> str:
	field, shipped = which
	return str(frappe.db.get_single_value(SETTINGS, field) or shipped)


def send(
	which: tuple[str, str], recipient: str, context: dict[str, object], reference_doctype: str, reference_name: str
) -> None:
	"""Renders the template with `context` and queues it to `recipient`, referenced to the document."""
	render_template = cast("Callable[..., str]", frappe.render_template)
	try:
		template: Any = frappe.get_doc("Email Template", template_for(which))
		body = template.response_html if template.use_html else template.response
		frappe.sendmail(
			recipients=[recipient],
			subject=render_template(template.subject, context),
			message=render_template(body or "", context),
			reference_doctype=reference_doctype,
			reference_name=reference_name,
		)
	except frappe.OutgoingEmailError, frappe.DoesNotExistError:
		frappe.log_error(
			title=_("Auction email not sent"),
			message=frappe.get_traceback(),
			reference_doctype=reference_doctype,
			reference_name=reference_name,
		)


def payment_request(request: PaymentRequest) -> None:
	"""The link to pay, to the Payment Request's recipient. Settlement runs as Administrator, so ERPNext's
	default recipient (the order's owner) would be Administrator; the request names the buyer."""
	context: dict[str, object] = {
		"doc": frappe.get_doc(cast("str", request.reference_doctype), cast("str", request.reference_name)),
		"payment_request": request,
		"payment_url": request.payment_url or "",
	}
	send(PAYMENT_REQUEST, cast("str", request.email_to), context, request.doctype, cast("str", request.name))


def offer_declined(auction: Auction, bid_name: str) -> None:
	"""Tells a bidder their pending offer was declined, by staff or because the lot sold."""
	from frappe.utils import get_url

	bid = cast("AuctionBid", frappe.get_doc("Auction Bid", bid_name))
	context: dict[str, object] = {"doc": bid, "auction": auction, "auction_url": get_url(f"/{auction.route}")}
	send(OFFER_DECLINED, str(bid.bidder), context, str(bid.doctype), str(bid.name))
