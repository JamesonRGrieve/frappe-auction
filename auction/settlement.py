# SPDX-License-Identifier: AGPL-3.0-or-later
"""The accounting documents a sale makes: a submitted Sales Order or Sales Invoice (the auction's "Settle As")
for the buyer at the auction price, a Payment Entry for a captured card hold, and a Payment Request for what is
still owed when the auction names a gateway."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from importlib import import_module
from typing import TYPE_CHECKING, Protocol, cast

import frappe
from auction import notify
from frappe.utils import flt, nowdate

if TYPE_CHECKING:
	from auction.auction.doctype.auction.auction import Auction
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
	from erpnext.selling.doctype.sales_order.sales_order import SalesOrder

	class Lot(Protocol):
		"""What `create` reads of an auction (read-only, so a test's stand-in fits by a cast)."""

		@property
		def settle_as(self) -> str | None: ...

		@property
		def item(self) -> str | None: ...

		@property
		def warehouse(self) -> str | None: ...

		@property
		def company(self) -> str | None: ...

		@property
		def currency(self) -> str | None: ...

		@property
		def taxes_and_charges(self) -> str | None: ...

	class Gettable(Protocol):
		"""A document or a query row: `get` reads either."""

		def get(self, key: str, /) -> object: ...


SALES_ORDER = "Sales Order"
SALES_INVOICE = "Sales Invoice"
SETTLE_AS = (SALES_ORDER, SALES_INVOICE)


@dataclass(frozen=True)
class Settlement:
	doctype: str
	name: str

	@property
	def field(self) -> str:
		"""The Link field on Auction and Auction Bid that holds this document."""
		return "sales_invoice" if self.doctype == SALES_INVOICE else "sales_order"


def create(
	auction: Lot, customer: str, qty: Decimal | float, rate: Decimal | float
) -> tuple[Settlement, SalesOrder | SalesInvoice]:
	"""The buyer's submitted order or invoice for `qty` of the auction's item at `rate`."""
	doctype = auction.settle_as or SALES_ORDER
	if doctype not in SETTLE_AS:
		raise ValueError(f"Unknown Settle As {doctype!r}")
	today = nowdate()
	item: dict[str, object] = {
		"item_code": auction.item,
		"qty": flt(qty),
		"rate": flt(rate),
		"price_list_rate": flt(rate),
		"warehouse": auction.warehouse,
	}
	# Another app carries its own data onto the line (consignment: the listed row), `fn(auction, line)`; auction
	# imports none of them.
	get_attr = cast("Callable[[str], Callable[[Lot, dict[str, object]], object]]", frappe.get_attr)
	for path in cast("list[str]", frappe.get_hooks("auction_order_line")):
		get_attr(path)(auction, item)
	doc: dict[str, object] = {
		"doctype": doctype,
		"company": auction.company,
		"customer": customer,
		"currency": auction.currency,
		"ignore_pricing_rule": 1,
		"items": [item],
	}
	if doctype == SALES_ORDER:
		item["delivery_date"] = today
		doc |= {"order_type": "Shopping Cart", "transaction_date": today, "delivery_date": today}
	else:
		# Stock leaves with a Delivery Note, as it does after a Sales Order.
		doc |= {"posting_date": today, "due_date": today, "update_stock": 0}
	document = cast("SalesOrder | SalesInvoice", frappe.get_doc(doc))
	if auction.taxes_and_charges:
		get_taxes_and_charges = cast(
			"Callable[[str, str], object]",
			import_module("erpnext.controllers.accounts_controller").get_taxes_and_charges,
		)
		document.taxes_and_charges = auction.taxes_and_charges
		document.set("taxes", get_taxes_and_charges("Sales Taxes and Charges Template", auction.taxes_and_charges))
	document.insert()
	document.submit()
	return Settlement(doctype, str(document.name)), document


def book_payment(auction: Auction, settlement: Settlement, amount: Decimal | float, transaction_id: str) -> str:
	"""A submitted Payment Entry for a captured hold, into the gateway account's payment account."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	payment_account = frappe.db.get_value("Payment Gateway Account", auction.payment_gateway_account, "payment_account")
	entry = get_payment_entry(
		settlement.doctype,
		settlement.name,
		party_amount=flt(amount),
		bank_account=cast("str | None", payment_account),
	)
	entry.reference_no = transaction_id
	entry.reference_date = nowdate()
	entry.insert()
	entry.submit()
	return str(entry.name)


def payable(document: Gettable) -> float:
	"""What the buyer owes for a sale document: its rounded total when rounding is on, as ERPNext bills it."""
	return flt(cast("float", document.get("rounded_total"))) or flt(cast("float", document.get("grand_total")))


def outstanding(settlement: Settlement) -> float:
	if settlement.doctype == SALES_INVOICE:
		return flt(frappe.db.get_value(SALES_INVOICE, settlement.name, "outstanding_amount"))
	order = cast(
		"dict[str, object]",
		frappe.db.get_value(
			SALES_ORDER, settlement.name, ["rounded_total", "grand_total", "advance_paid"], as_dict=True
		),
	)
	return payable(order) - flt(cast("float", order["advance_paid"]))


def request_payment(auction: Auction, settlement: Settlement, buyer_email: str) -> str | None:
	"""A Payment Request for what is still owed, emailed to the buyer, when the auction names a gateway."""
	if not auction.payment_gateway_account or outstanding(settlement) <= 0:
		return None
	from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

	# Not order_type="Shopping Cart": that is the webshop checkout's mode, which also commits and turns the
	# current HTTP response into a redirect to the gateway. ERPNext's own email is muted because it renders the
	# order as a PDF attachment inside the submit, so a print failure would fail the settlement; notify sends
	# the app's own template instead.
	request = make_payment_request(
		dt=settlement.doctype,
		dn=settlement.name,
		payment_gateway_account=auction.payment_gateway_account,
		submit_doc=1,
		mute_email=1,
		recipient_id=buyer_email,
		# A paid order is invoiced, as the webshop's are; an invoice is already one.
		make_sales_invoice=int(settlement.doctype == SALES_ORDER),
		return_doc=1,
	)
	notify.payment_request(request)
	return str(request.name)


def cancel(settlement: Settlement) -> None:
	"""Cancels an unpaid sale: its submitted Payment Requests first (they link to it), then the order or invoice."""
	names = frappe.get_all(
		"Payment Request",
		filters={"reference_doctype": settlement.doctype, "reference_name": settlement.name, "docstatus": 1},
		pluck="name",
	)
	for name in names:
		frappe.get_doc("Payment Request", name).cancel()
	frappe.get_doc(settlement.doctype, settlement.name).cancel()
