# SPDX-License-Identifier: AGPL-3.0-or-later
"""Paymob holds through the Accept API, as the payments app's own Paymob client calls it (an auth token from the
API key, sent raw in the Authorization header; an order, a payment key and the iframe). Paymob authorizes without
capturing only on an integration set up for Auth/Capture, so the hold uses Auction Settings' Paymob Auth/Capture
Integration ID, not Paymob Settings' own. That integration's transaction response callback must be this site's
/auction-hold page: Paymob sends the buyer back there with the transaction's id and the order's merchant_order_id
(the Auction Bid). A win captures the transaction, a loss voids it.
https://docs.paymob.com/docs/void-transaction (capture: POST /api/acceptance/capture, transaction_id and
amount_cents)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from auction.gateways.base import HoldAdapter, HoldRefused, HoldRequest, minor_units

API = "https://accept.paymob.com/api"
# Paymob requires every billing field; a hold knows only the buyer's email.
BILLING_FIELDS = (
	"apartment",
	"building",
	"city",
	"country",
	"first_name",
	"floor",
	"last_name",
	"phone_number",
	"postal_code",
	"shipping_method",
	"state",
	"street",
)
NOT_KNOWN = "NA"


def hold_integration() -> int:
	import frappe

	enabled = cast("int | str | None", frappe.db.get_single_value("Auction Settings", "paymob_hold_integration"))
	return int(enabled or 0)


class PaymobHolds(HoldAdapter):
	# Paymob documents no authorization lifetime; card networks commonly keep one about a week. Check at go-live.
	max_hold_days = 5
	page_template = "templates/includes/auction_hold/paymob.html"

	def token(self) -> str:
		return cast("str", self.call("POST", f"{API}/auth/tokens", json={"api_key": self.secret("api_key")})["token"])

	def order(self, hold: HoldRequest, token: str, cents: str, currency: str) -> str:
		"""One order per bid: a reloaded page gets a new payment key for the order it already has."""
		if hold.reference:
			return hold.reference
		body: dict[str, object] = {
			"auth_token": token,
			"delivery_needed": "false",
			"amount_cents": cents,
			"currency": currency,
			"merchant_order_id": hold.name,
			"items": [],
		}
		order = self.call("POST", f"{API}/ecommerce/orders", headers={"Authorization": token}, json=body)
		return str(order["id"])

	def page_context(self, hold: HoldRequest) -> tuple[dict[str, object], str | None]:
		integration = hold_integration()
		if not integration:
			raise HoldRefused("This shop's Paymob account isn't set up to hold card payments.")
		token = self.token()
		headers = {"Authorization": token}
		cents = str(minor_units(hold.amount, hold.currency))
		currency = hold.currency.upper()
		order_id = self.order(hold, token, cents, currency)
		key = self.call(
			"POST",
			f"{API}/acceptance/payment_keys",
			headers=headers,
			json={
				"auth_token": token,
				"amount_cents": cents,
				"expiration": 3600,
				"order_id": int(order_id),
				"currency": currency,
				"integration_id": integration,
				"billing_data": {**dict.fromkeys(BILLING_FIELDS, NOT_KNOWN), "email": hold.payer_email},
			},
		)
		iframe = f"{API}/acceptance/iframes/{self.controller.iframe}?payment_token={key['token']}"
		return {"iframe_url": iframe}, order_id

	def confirm(self, hold: HoldRequest, payload: Mapping[str, str]) -> str:
		transaction_id = str(payload.get("id") or "")
		if not hold.reference or not transaction_id.isdigit():
			raise HoldRefused("Paymob didn't authorize the amount.")
		headers = {"Authorization": self.token()}
		transaction = self.call("GET", f"{API}/acceptance/transactions/{transaction_id}", headers=headers)
		held = (
			transaction.get("success") is True
			and transaction.get("is_auth") is True
			and not transaction.get("is_capture")
			and not transaction.get("is_voided")
			and str(cast("dict[str, object]", transaction.get("order") or {}).get("id")) == hold.reference
			and transaction.get("amount_cents") == minor_units(hold.amount, hold.currency)
		)
		if not held:
			raise HoldRefused("Paymob didn't authorize the amount.")
		return transaction_id

	def release_hold(self, hold_reference: str) -> None:
		token = self.token()
		self.call(
			"POST",
			f"{API}/acceptance/void_refund/void?token={token}",
			headers={"Authorization": token},
			json={"transaction_id": int(hold_reference)},
		)

	def capture_hold(self, hold_reference: str, amount: float, currency: str) -> str:
		token = self.token()
		cents = minor_units(amount, currency)
		body = {"auth_token": token, "transaction_id": int(hold_reference), "amount_cents": cents}
		captured = self.call("POST", f"{API}/acceptance/capture", headers={"Authorization": token}, json=body)
		return str(captured["id"])
