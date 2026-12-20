# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hold adapters against recorded gateway exchanges. Runs without a bench:
``python3 -m unittest auction.tests.test_gateways`` (needs ``requests``)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import unittest
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

from auction.gateways import braintree, paymob, paypal, razorpay
from auction.gateways.base import GatewayError, HoldAdapter, HoldRefused, HoldRequest, decimal_text, minor_units
from auction.gateways.stripe import API as STRIPE
from auction.gateways.stripe import StripeHolds
from auction.tests.gateway_replay import Controller, Replay, exchange

STRIPE_SECRET = "sk_test_auction"
STRIPE_AUTH = {"Authorization": f"Bearer {STRIPE_SECRET}"}


def hold(reference: str | None = None, amount: str = "50.00", currency: str = "CAD") -> HoldRequest:
	return HoldRequest(
		name="bid-1",
		amount=Decimal(amount),
		currency=currency,
		description="Held for your bid on Booster box",
		payer_email="ann@example.com",
		reference=reference,
		return_url="https://shop.example/auctions/booster-box-abc123",
		hold_url="https://shop.example/auction-hold?bid=bid-1",
	)


class AmountsTest(unittest.TestCase):
	def test_minor_units_follow_the_currency(self) -> None:
		self.assertEqual(minor_units(Decimal("50.00"), "CAD"), 5000)
		self.assertEqual(minor_units(Decimal("12.345"), "usd"), 1235)
		self.assertEqual(minor_units(Decimal("5000"), "JPY"), 5000)

	def test_decimal_text_keeps_the_currency_places(self) -> None:
		self.assertEqual(decimal_text(Decimal("50"), "CAD"), "50.00")
		self.assertEqual(decimal_text(Decimal("5000"), "JPY"), "5000")


def intent(status: str, amount: int = 5000, bid: str = "bid-1", **extra: object) -> dict[str, object]:
	return {
		"id": "pi_3Auction",
		"object": "payment_intent",
		"amount": amount,
		"currency": "cad",
		"capture_method": "manual",
		"client_secret": "pi_3Auction_secret_x",
		"status": status,
		"metadata": {"auction_bid": bid},
		**extra,
	}


class StripeTest(unittest.TestCase):
	def adapter(self, *exchanges: dict[str, object]) -> tuple[StripeHolds, Replay]:
		replay = Replay(*exchanges)
		controller = Controller("Stripe Settings", {"secret_key": STRIPE_SECRET}, publishable_key="pk_test_auction")
		return StripeHolds(controller, transport=replay), replay

	def test_the_page_starts_a_manual_capture_intent_for_the_held_amount(self) -> None:
		adapter, replay = self.adapter(
			exchange(
				"POST",
				f"{STRIPE}/payment_intents",
				intent("requires_payment_method"),
				headers=STRIPE_AUTH,
				data={
					"amount": 5000,
					"currency": "cad",
					"capture_method": "manual",
					"payment_method_types[]": "card",
					"description": "Held for your bid on Booster box",
					"receipt_email": "ann@example.com",
					"metadata[auction_bid]": "bid-1",
				},
			)
		)
		page, reference = adapter.page_context(hold())
		self.assertEqual(page, {"publishable_key": "pk_test_auction", "client_secret": "pi_3Auction_secret_x"})
		self.assertEqual(reference, "pi_3Auction")
		replay.assert_done()

	def test_a_reloaded_page_reuses_an_unfinished_intent_and_replaces_a_dead_one(self) -> None:
		adapter, replay = self.adapter(
			exchange("GET", f"{STRIPE}/payment_intents/pi_3Auction", intent("requires_action"), headers=STRIPE_AUTH)
		)
		self.assertEqual(adapter.page_context(hold("pi_3Auction"))[1], "pi_3Auction")
		replay.assert_done()
		adapter, replay = self.adapter(
			exchange(
				"GET", f"{STRIPE}/payment_intents/pi_old", intent("canceled") | {"id": "pi_old"}, headers=STRIPE_AUTH
			),
			exchange("POST", f"{STRIPE}/payment_intents", intent("requires_payment_method"), headers=STRIPE_AUTH),
		)
		self.assertEqual(adapter.page_context(hold("pi_old"))[1], "pi_3Auction")
		replay.assert_done()

	def test_confirm_accepts_only_this_bids_authorized_amount(self) -> None:
		get = f"{STRIPE}/payment_intents/pi_3Auction"
		adapter, _ = self.adapter(exchange("GET", get, intent("requires_capture"), headers=STRIPE_AUTH))
		self.assertEqual(adapter.confirm(hold("pi_3Auction"), {}), "pi_3Auction")
		for wrong in (
			intent("requires_payment_method"),
			intent("requires_capture", amount=4000),
			intent("requires_capture", bid="bid-2"),
		):
			adapter, _ = self.adapter(exchange("GET", get, wrong, headers=STRIPE_AUTH))
			with self.assertRaises(HoldRefused):
				adapter.confirm(hold("pi_3Auction"), {})
		with self.assertRaises(HoldRefused):
			self.adapter()[0].confirm(hold(None), {})

	def test_capture_takes_the_price_and_release_cancels(self) -> None:
		adapter, replay = self.adapter(
			exchange(
				"POST",
				f"{STRIPE}/payment_intents/pi_3Auction/capture",
				intent("succeeded", amount_received=4100, latest_charge="ch_3Auction"),
				headers=STRIPE_AUTH,
				data={"amount_to_capture": 4100},
			),
			exchange("POST", f"{STRIPE}/payment_intents/pi_other/cancel", intent("canceled"), headers=STRIPE_AUTH),
		)
		self.assertEqual(adapter.capture_hold("pi_3Auction", 41.0, "CAD"), "ch_3Auction")
		adapter.release_hold("pi_other")
		replay.assert_done()

	def test_a_gateway_error_names_the_call_but_not_the_key(self) -> None:
		adapter, _ = self.adapter(
			exchange(
				"POST",
				f"{STRIPE}/payment_intents/pi_3Auction/cancel",
				{"error": {"type": "invalid_request_error"}},
				status=400,
				headers=STRIPE_AUTH,
			)
		)
		with self.assertRaises(GatewayError) as raised:
			adapter.release_hold("pi_3Auction")
		self.assertIn("400", str(raised.exception))
		self.assertNotIn(STRIPE_SECRET, str(raised.exception))


BRAINTREE_AUTH = {
	"Authorization": "Basic " + base64.b64encode(b"bt_public:bt_private").decode(),
	"Braintree-Version": braintree.API_VERSION,
}


def graphql(query: str, variables: dict[str, object], data: dict[str, object]) -> dict[str, object]:
	return exchange(
		"POST",
		braintree.SANDBOX,
		{"data": data, "extensions": {"requestId": "req-1"}},
		headers=BRAINTREE_AUTH,
		json={"query": query, "variables": variables},
	)


def braintree_adapter(*exchanges: dict[str, object]) -> tuple[braintree.BraintreeHolds, Replay]:
	replay = Replay(*exchanges)
	controller = Controller("Braintree Settings", {"private_key": "bt_private"}, public_key="bt_public", use_sandbox=1)
	return braintree.BraintreeHolds(controller, transport=replay), replay


class BraintreeTest(unittest.TestCase):
	def adapter(self, *exchanges: dict[str, object]) -> tuple[braintree.BraintreeHolds, Replay]:
		return braintree_adapter(*exchanges)

	def test_the_page_gets_a_client_token(self) -> None:
		adapter, replay = self.adapter(
			graphql(braintree.CLIENT_TOKEN, {}, {"createClientToken": {"clientToken": "ct-abc"}})
		)
		self.assertEqual(adapter.page_context(hold()), ({"client_token": "ct-abc"}, None))
		replay.assert_done()

	def test_confirm_authorizes_the_nonce_for_the_held_amount(self) -> None:
		variables: dict[str, object] = {
			"input": {"paymentMethodId": "nonce-1", "transaction": {"amount": "50.00", "orderId": "bid-1"}},
		}
		authorized: dict[str, object] = {
			"authorizePaymentMethod": {
				"transaction": {
					"id": "dHJhbnNhY3Rpb25fYWJj",
					"status": "AUTHORIZED",
					"orderId": "bid-1",
					"amount": {"value": "50.00", "currencyCode": "CAD"},
				}
			}
		}
		adapter, replay = self.adapter(graphql(braintree.AUTHORIZE, variables, authorized))
		self.assertEqual(adapter.confirm(hold(), {"nonce": "nonce-1"}), "dHJhbnNhY3Rpb25fYWJj")
		replay.assert_done()
		declined = {"data": None, "errors": [{"message": "Do Not Honor"}]}
		adapter, _ = self.adapter(
			exchange(
				"POST",
				braintree.SANDBOX,
				declined,
				headers=BRAINTREE_AUTH,
				json={"query": braintree.AUTHORIZE, "variables": variables},
			)
		)
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold(), {"nonce": "nonce-1"})
		with self.assertRaises(HoldRefused):
			self.adapter()[0].confirm(hold(), {})

	def test_capture_and_release(self) -> None:
		adapter, replay = self.adapter(
			graphql(
				braintree.CAPTURE,
				{"input": {"transactionId": "txn-1", "transaction": {"amount": "41.00"}}},
				{"captureTransaction": {"transaction": {"id": "txn-1", "status": "SUBMITTED_FOR_SETTLEMENT"}}},
			),
			graphql(
				braintree.REVERSE,
				{"input": {"referenceId": "txn-2"}},
				{"reverseTransaction": {"reversal": {"id": "txn-2", "status": "VOIDED"}}},
			),
		)
		self.assertEqual(adapter.capture_hold("txn-1", 41.0, "CAD"), "txn-1")
		adapter.release_hold("txn-2")
		replay.assert_done()


PAYPAL_CREDENTIALS = {"VERSION": paypal.VERSION, "USER": "api_user", "PWD": "api_pass", "SIGNATURE": "sig"}


def nvp(method: str, reply: dict[str, str], **fields: str) -> dict[str, object]:
	return exchange(
		"POST",
		paypal.SANDBOX[0],
		urlencode({"ACK": "Success", **reply}),
		data={"METHOD": method, **PAYPAL_CREDENTIALS, **fields},
	)


def paypal_adapter(*exchanges: dict[str, object]) -> tuple[paypal.PayPalHolds, Replay]:
	replay = Replay(*exchanges)
	controller = Controller(
		"PayPal Settings", {"api_password": "api_pass"}, api_username="api_user", signature="sig", paypal_sandbox=1
	)
	return paypal.PayPalHolds(controller, transport=replay), replay


class PayPalTest(unittest.TestCase):
	def adapter(self, *exchanges: dict[str, object]) -> tuple[paypal.PayPalHolds, Replay]:
		return paypal_adapter(*exchanges)

	def test_the_page_sends_the_buyer_to_approve_an_authorization(self) -> None:
		adapter, replay = self.adapter(
			nvp(
				"SetExpressCheckout",
				{"TOKEN": "EC-1AB"},
				PAYMENTREQUEST_0_PAYMENTACTION="Authorization",
				PAYMENTREQUEST_0_AMT="50.00",
				PAYMENTREQUEST_0_CURRENCYCODE="CAD",
				PAYMENTREQUEST_0_DESC="Held for your bid on Booster box",
				PAYMENTREQUEST_0_INVNUM="bid-1",
				RETURNURL="https://shop.example/auction-hold?bid=bid-1&paypal=return",
				CANCELURL="https://shop.example/auctions/booster-box-abc123",
				NOSHIPPING="1",
			)
		)
		page, reference = adapter.page_context(hold())
		self.assertEqual(reference, "EC-1AB")
		self.assertEqual(page["approve_url"], f"{paypal.SANDBOX[1]}?cmd=_express-checkout&token=EC-1AB")
		replay.assert_done()

	def test_confirm_completes_the_authorization_for_the_approved_token(self) -> None:
		adapter, replay = self.adapter(
			nvp(
				"DoExpressCheckoutPayment",
				{"PAYMENTINFO_0_TRANSACTIONID": "AUTH-9", "PAYMENTINFO_0_PENDINGREASON": "authorization"},
				TOKEN="EC-1AB",
				PAYERID="PAYER1",
				PAYMENTREQUEST_0_PAYMENTACTION="Authorization",
				PAYMENTREQUEST_0_AMT="50.00",
				PAYMENTREQUEST_0_CURRENCYCODE="CAD",
				PAYMENTREQUEST_0_INVNUM="bid-1",
			)
		)
		self.assertEqual(adapter.confirm(hold("EC-1AB"), {"token": "EC-1AB", "PayerID": "PAYER1"}), "AUTH-9")
		replay.assert_done()
		with self.assertRaises(HoldRefused):
			self.adapter()[0].confirm(hold("EC-1AB"), {"token": "EC-OTHER", "PayerID": "PAYER1"})

	def test_capture_and_void(self) -> None:
		adapter, replay = self.adapter(
			nvp(
				"DoCapture",
				{"TRANSACTIONID": "CAP-7"},
				AUTHORIZATIONID="AUTH-9",
				AMT="41.00",
				CURRENCYCODE="CAD",
				COMPLETETYPE="Complete",
			),
			nvp("DoVoid", {"AUTHORIZATIONID": "AUTH-8"}, AUTHORIZATIONID="AUTH-8"),
		)
		self.assertEqual(adapter.capture_hold("AUTH-9", 41.0, "CAD"), "CAP-7")
		adapter.release_hold("AUTH-8")
		replay.assert_done()

	def test_a_failed_ack_is_an_error(self) -> None:
		adapter, _ = self.adapter(
			exchange(
				"POST",
				paypal.SANDBOX[0],
				urlencode({"ACK": "Failure", "L_ERRORCODE0": "10600"}),
				data={"METHOD": "DoVoid", **PAYPAL_CREDENTIALS, "AUTHORIZATIONID": "AUTH-8"},
			)
		)
		with self.assertRaisesRegex(GatewayError, "10600"):
			adapter.release_hold("AUTH-8")


RAZORPAY_AUTH = ("rzp_test_key", "rzp_secret")


def razorpay_adapter(*exchanges: dict[str, object]) -> tuple[razorpay.RazorpayHolds, Replay]:
	replay = Replay(*exchanges)
	controller = Controller("Razorpay Settings", {"api_secret": "rzp_secret"}, api_key="rzp_test_key")
	return razorpay.RazorpayHolds(controller, transport=replay), replay


class RazorpayTest(unittest.TestCase):
	def adapter(self, *exchanges: dict[str, object]) -> tuple[razorpay.RazorpayHolds, Replay]:
		return razorpay_adapter(*exchanges)

	def test_the_page_creates_an_uncaptured_order(self) -> None:
		order = {"id": "order_A1", "entity": "order", "amount": 5000, "currency": "INR", "status": "created"}
		adapter, replay = self.adapter(
			exchange(
				"POST",
				f"{razorpay.API}/orders",
				order,
				auth=RAZORPAY_AUTH,
				json={
					"amount": 5000,
					"currency": "INR",
					"receipt": "bid-1",
					"payment_capture": 0,
					"notes": {"auction_bid": "bid-1"},
				},
			)
		)
		page, reference = adapter.page_context(hold(currency="INR"))
		self.assertEqual((reference, page["order_id"], page["amount"]), ("order_A1", "order_A1", 5000))
		replay.assert_done()

	def test_confirm_checks_the_signature_and_the_authorized_payment(self) -> None:
		signature = hmac.new(b"rzp_secret", b"order_A1|pay_B2", hashlib.sha256).hexdigest()
		payment = {"id": "pay_B2", "entity": "payment", "status": "authorized", "order_id": "order_A1", "amount": 5000}
		adapter, replay = self.adapter(exchange("GET", f"{razorpay.API}/payments/pay_B2", payment, auth=RAZORPAY_AUTH))
		payload = {"razorpay_payment_id": "pay_B2", "razorpay_order_id": "order_A1", "razorpay_signature": signature}
		self.assertEqual(adapter.confirm(hold("order_A1", currency="INR"), payload), "pay_B2")
		replay.assert_done()
		with self.assertRaisesRegex(HoldRefused, "match"):
			self.adapter()[0].confirm(hold("order_A1", currency="INR"), payload | {"razorpay_signature": "0" * 64})
		adapter, _ = self.adapter(
			exchange("GET", f"{razorpay.API}/payments/pay_B2", payment | {"status": "failed"}, auth=RAZORPAY_AUTH)
		)
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold("order_A1", currency="INR"), payload)

	def test_capture_and_a_release_that_lets_it_lapse(self) -> None:
		adapter, replay = self.adapter(
			exchange(
				"POST",
				f"{razorpay.API}/payments/pay_B2/capture",
				{"id": "pay_B2", "status": "captured", "amount": 4100},
				auth=RAZORPAY_AUTH,
				json={"amount": 4100, "currency": "INR"},
			)
		)
		self.assertEqual(adapter.capture_hold("pay_B2", 41.0, "INR"), "pay_B2")
		adapter.release_hold("pay_C3")
		replay.assert_done()


class RefusalsTest(unittest.TestCase):
	"""Each adapter's refusal paths, and the base adapter's calls every gateway must implement."""

	def test_the_base_adapter_has_no_gateway_calls(self) -> None:
		adapter = HoldAdapter(Controller("Any Settings", {}), transport=Replay())
		for call in (
			lambda: adapter.page_context(hold()),
			lambda: adapter.confirm(hold(), {}),
			lambda: adapter.release_hold("ref"),
			lambda: adapter.capture_hold("ref", 1.0, "CAD"),
		):
			with self.assertRaises(NotImplementedError):
				call()

	def test_braintree_refuses_a_transaction_that_isnt_authorized(self) -> None:
		variables: dict[str, object] = {
			"input": {"paymentMethodId": "nonce-1", "transaction": {"amount": "50.00", "orderId": "bid-1"}},
		}
		rejected: dict[str, object] = {
			"authorizePaymentMethod": {"transaction": {"id": "txn-x", "status": "GATEWAY_REJECTED"}},
		}
		adapter, _ = braintree_adapter(graphql(braintree.AUTHORIZE, variables, rejected))
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold(), {"nonce": "nonce-1"})

	def test_paypal_refuses_an_http_error_a_failed_payment_and_an_unheld_one(self) -> None:
		adapter, _ = paypal_adapter(
			exchange(
				"POST",
				paypal.SANDBOX[0],
				"",
				status=500,
				data={"METHOD": "DoVoid", **PAYPAL_CREDENTIALS, "AUTHORIZATIONID": "AUTH-8"},
			),
		)
		with self.assertRaisesRegex(GatewayError, "500"):
			adapter.release_hold("AUTH-8")
		payment = {
			"TOKEN": "EC-1AB",
			"PAYERID": "PAYER1",
			"PAYMENTREQUEST_0_PAYMENTACTION": "Authorization",
			"PAYMENTREQUEST_0_AMT": "50.00",
			"PAYMENTREQUEST_0_CURRENCYCODE": "CAD",
			"PAYMENTREQUEST_0_INVNUM": "bid-1",
		}
		failed = exchange(
			"POST",
			paypal.SANDBOX[0],
			urlencode({"ACK": "Failure", "L_ERRORCODE0": "10417"}),
			data={"METHOD": "DoExpressCheckoutPayment", **PAYPAL_CREDENTIALS, **payment},
		)
		adapter, _ = paypal_adapter(failed)
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold("EC-1AB"), {"token": "EC-1AB", "PayerID": "PAYER1"})
		unheld = nvp(
			"DoExpressCheckoutPayment",
			{"PAYMENTINFO_0_TRANSACTIONID": "SALE-1", "PAYMENTINFO_0_PENDINGREASON": "none"},
			**payment,
		)
		adapter, _ = paypal_adapter(unheld)
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold("EC-1AB"), {"token": "EC-1AB", "PayerID": "PAYER1"})

	def test_razorpay_refuses_a_confirm_without_an_order_or_a_payment(self) -> None:
		adapter, _ = razorpay_adapter()
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold(None, currency="INR"), {"razorpay_payment_id": "pay_B2"})
		with self.assertRaises(HoldRefused):
			adapter.confirm(hold("order_A1", currency="INR"), {})


PAYMOB_TOKEN = {"Authorization": "tok-1"}
PAYMOB_TRANSACTION = {
	"id": 777,
	"success": True,
	"is_auth": True,
	"is_capture": False,
	"is_voided": False,
	"order": {"id": 901},
	"amount_cents": 5000,
}


def paymob_token() -> dict[str, object]:
	return exchange("POST", f"{paymob.API}/auth/tokens", {"token": "tok-1"}, json={"api_key": "pm_key"})


def paymob_key(order_id: int) -> dict[str, object]:
	billing = {**dict.fromkeys(paymob.BILLING_FIELDS, "NA"), "email": "ann@example.com"}
	body = {
		"auth_token": "tok-1",
		"amount_cents": "5000",
		"expiration": 3600,
		"order_id": order_id,
		"currency": "EGP",
		"integration_id": 7,
		"billing_data": billing,
	}
	return exchange("POST", f"{paymob.API}/acceptance/payment_keys", {"token": "pay-key"}, json=body)


class PaymobTest(unittest.TestCase):
	def adapter(self, *exchanges: dict[str, object]) -> tuple[paymob.PaymobHolds, Replay]:
		replay = Replay(*exchanges)
		controller = Controller("Paymob Settings", {"api_key": "pm_key"}, iframe="321")
		return paymob.PaymobHolds(controller, transport=replay), replay

	def setUp(self) -> None:
		patcher = patch("auction.gateways.paymob.hold_integration", return_value=7)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_the_page_registers_one_order_and_a_payment_key_on_the_auth_integration(self) -> None:
		order: dict[str, object] = {
			"auth_token": "tok-1",
			"delivery_needed": "false",
			"amount_cents": "5000",
			"currency": "EGP",
			"merchant_order_id": "bid-1",
			"items": [],
		}
		adapter, replay = self.adapter(
			paymob_token(),
			exchange("POST", f"{paymob.API}/ecommerce/orders", {"id": 901}, headers=PAYMOB_TOKEN, json=order),
			paymob_key(901),
		)
		page, reference = adapter.page_context(hold(currency="EGP"))
		self.assertEqual(reference, "901")
		self.assertEqual(page["iframe_url"], f"{paymob.API}/acceptance/iframes/321?payment_token=pay-key")
		replay.assert_done()
		adapter, replay = self.adapter(paymob_token(), paymob_key(901))
		self.assertEqual(adapter.page_context(hold("901", currency="EGP"))[1], "901")
		replay.assert_done()

	def test_without_an_auth_integration_paymob_cant_hold(self) -> None:
		with patch("auction.gateways.paymob.hold_integration", return_value=0), self.assertRaises(HoldRefused):
			self.adapter()[0].page_context(hold(currency="EGP"))

	def test_confirm_accepts_only_this_orders_authorized_amount(self) -> None:
		url = f"{paymob.API}/acceptance/transactions/777"
		adapter, replay = self.adapter(paymob_token(), exchange("GET", url, PAYMOB_TRANSACTION, headers=PAYMOB_TOKEN))
		self.assertEqual(adapter.confirm(hold("901", currency="EGP"), {"id": "777"}), "777")
		replay.assert_done()
		refusals = (
			{"is_capture": True},
			{"is_voided": True},
			{"success": False},
			{"order": {"id": 902}},
			{"amount_cents": 4000},
		)
		for change in refusals:
			adapter, _ = self.adapter(
				paymob_token(), exchange("GET", url, PAYMOB_TRANSACTION | change, headers=PAYMOB_TOKEN)
			)
			with self.subTest(change=change), self.assertRaises(HoldRefused):
				adapter.confirm(hold("901", currency="EGP"), {"id": "777"})
		for reference, payload in ((None, {"id": "777"}), ("901", {}), ("901", {"id": "x"})):
			with self.subTest(payload=payload), self.assertRaises(HoldRefused):
				self.adapter()[0].confirm(hold(reference, currency="EGP"), payload)

	def test_capture_takes_the_price_and_release_voids(self) -> None:
		adapter, replay = self.adapter(
			paymob_token(),
			exchange(
				"POST",
				f"{paymob.API}/acceptance/capture",
				{"id": 778, "success": True},
				headers=PAYMOB_TOKEN,
				json={"auth_token": "tok-1", "transaction_id": 777, "amount_cents": 4100},
			),
			paymob_token(),
			exchange(
				"POST",
				f"{paymob.API}/acceptance/void_refund/void?token=tok-1",
				{"id": 777, "is_voided": True},
				headers=PAYMOB_TOKEN,
				json={"transaction_id": 777},
			),
		)
		self.assertEqual(adapter.capture_hold("777", 41.0, "EGP"), "778")
		adapter.release_hold("777")
		replay.assert_done()


if __name__ == "__main__":
	unittest.main()
