# frappe-auction

Sell ERPNext items by auction from a Frappe v16 site. Each **Auction** sells one lot (or, for Dutch and Uniform
Price, a number of units) in one of five formats and has its own public web page. Every published auction that is open or coming up
is listed at `/auctions`.

| Format | How it works | Who wins, at what price |
|---|---|---|
| **English** (open, ascending) | Bidders enter the most they will pay. The page shows the price, not the maximums. A bid in the last few minutes moves the end back ("Extend on Late Bid"). | The highest maximum wins and pays one increment over the runner-up's maximum, never more than their own maximum. |
| **Dutch** (descending) | The price starts at the start price and drops by "Price Drop per Step" every "Step Interval" down to the floor. Buyers take units at the price of that moment. | Each buyer pays the clock price at the moment they buy, until the units run out or the auction ends. |
| **Sealed** (blind) | Each bidder submits a bid nobody else can see. A bidder may raise their own bid. | The highest bid wins. **First Price**: the winner pays their own bid. **Second Price** (Vickrey): the winner pays the runner-up's bid, or the start price or reserve if higher. |
| **Uniform Price** (blind, several units) | Each bidder bids a price a unit and how many whole units they want. Nobody sees another's bid. | The highest bids take units until they run out (the last may get fewer than asked). Every winner pays the same price: the lowest winning bid. |
| **Best Offer** | A fixed asking price (the Buy It Now price). Buyers can pay it at once, or offer less. A new offer replaces the buyer's pending one. | Offers at or above "Auto-Accept" sell at once and offers below "Auto-Decline" are declined at once. Staff answer the rest with Accept or Decline on the Auction Bid. Offers still pending at the end expire. |

**Buy It Now** (English, Sealed and Best Offer) ends the auction at a fixed price. On English it lasts until the
first bid, or, with a reserve, until the reserve is met. On Sealed it lasts until the close.

Equal bids go to whoever bid first. A **reserve** (English and Sealed) is never shown. When an English leader's
maximum reaches it, the price rises to the reserve. If no bid reaches it, the lot goes unsold.

Every price is a unit price: a lot of 3 sells at 3 × the price.

## Settlement

When an English, Sealed or Uniform Price auction ends (checked every minute), or a buyer buys (Dutch, Buy It
Now) or has an offer accepted, the app:

1. creates and submits a **Sales Order**, or a **Sales Invoice** when the auction's **Settle As** says so, for
   each buyer's Customer, at the auction price, with the auction's Sales Taxes and Charges Template (an invoice
   doesn't update stock; a Delivery Note does, as after an order);
2. with **Authorize at Bid**, captures the buyer's card hold (up to what it holds) and books it as a submitted
   Payment Entry against that order or invoice;
3. creates a **Payment Request** for whatever is still owed and emails it to the buyer, if the auction names a
   Payment Gateway Account. With no gateway, staff collect payment.

Another app can put its own data on the order or invoice line through the `auction_order_line` hook: each
registered function is called as `fn(auction, line)` with the line's values before the document is made. Consignment
uses it to carry the consigned row a lot was listed from, so the sale pays its consignor. Auction imports none of
them.

### When the winner doesn't pay

An English or Sealed auction can set **Winner Pays Within (Hours)**. If the winner hasn't paid in full that long
after the close, their order or invoice and its Payment Request are cancelled, and the lot is sold to the next
highest bidder at that bidder's own highest bid (if it meets the start price and the reserve). That bidder gets
the same time to pay, and so on. When no bidder is left, the auction ends Unsold. A winner who paid part is left
for staff, with an Error Log entry. 0 (the default) keeps every sale.

### Emails

The emails come from Email Templates the app ships: **Auction Payment Request** (the link to pay) and **Auction
Offer Declined** (a pending offer declined by staff, or because the lot sold; an offer declined the moment it is
made is shown on the page instead). To use your own, point **Auction Settings** at another template. A site
with no outgoing Email Account still settles; the unsent email goes to the Error Log.

### Payment timing

- **After Close** (the default): the buyer pays once they have won, through the Payment Request. Works with any
  gateway.
- **Authorize at Bid**: each bid, purchase or offer first holds its amount (price × units; an English bid holds
  its maximum) on the buyer's card. It doesn't count until the gateway reports the hold, and it is judged again
  then: a bid overtaken while the buyer was authorizing fails and is released. Holds are released when a bidder is
  outbid (English), loses at the close, or their offer is declined, replaced or expires. The winner's hold is
  captured at the price. The auction can't run longer than the gateway keeps a hold.

Holds go through the `payments` app's gateways and name none of them. A gateway can hold when its controller (the
document `payments.utils.get_payment_gateway_controller` returns) has `max_hold_days`, `get_hold_url(...)`,
`release_hold(reference)` and `capture_hold(reference, amount)`. When it holds or refuses, it calls back
`auction.engine.hold_authorized(bid, reference)` or `auction.engine.hold_failed(bid, reason)`. The full contract is
in `auction/holds.py`. A gateway without those members offers After Close only.

A buyer must be signed in. Their Customer is the one their account is a portal user of. With the webshop
installed, a buyer with no Customer gets one the way the webshop's checkout does it. Otherwise the bid is refused
with "Your account can't buy yet".

If settlement fails (a disabled item, a missing account), the auction stays Open, the error goes in
**Settlement Error** and the Error Log, and the scheduler stops retrying it. Fix the cause and clear the field;
the next minute settles it.

## Rules that hold

- Bids are judged one at a time: each write to an auction locks its row (`SELECT … FOR UPDATE`).
- Once anyone has bid, the auction's terms (item, quantity, format, prices, start) can't change.
- The web page and `auction.api.get_state` never reveal another bidder's identity, maximum or offer, or any
  Sealed or Uniform Price bid before the close. `Auction Bid` records are readable only by System Manager and Sales
  Manager, and a Sealed or Uniform Price auction's are hidden from everyone but System Managers until it closes
  (desk, list views and reports: anything that reads through `frappe.get_list`).

## Model

| File | What |
|---|---|
| `auction/rules.py` | The five formats as pure functions over bids: standings, minimum bids, anti-sniping, the Dutch clock, sealed pricing, uniform-price allocation, Buy It Now availability, offer thresholds. |
| `auction/settlement.py` | The documents a sale makes: order or invoice, Payment Entry for a captured hold, Payment Request for the rest. |
| `auction/holds.py` | The gateway hold contract and its calls. |
| `auction/notify.py` | The emails, from the Email Templates named in Auction Settings. |
| `auction/permissions.py` | Hides blind auctions' bids from staff until the close. |
| `auction/engine.py` | Applies the rules to the database: `place_bid`, `accept_price`, `buy_now`, `make_offer`, `accept_offer`, `decline_offer`, `close`, `fall_back` (the runner-up), `settle`, the per-minute `open_and_close_due` and `public_state`. |
| `auction/api.py` | The whitelisted methods the web page calls, and the seller's offer answers (Sales Manager, System Manager). |
| `Auction` | A WebsiteGenerator: the lot, its format and terms, schedule, settlement settings, and status. Route `auctions/<title>-<id>`. |
| `Auction Bid` | One bid, purchase (Dutch, Buy It Now) or offer, written only by the engine. |

## Testing

```sh
tools/check.sh                                     # ruff and the pure tests (rules, gateway adapters), no bench
BENCH_IMAGES=<dir> tools/test-bench.sh up          # a throwaway ERPNext v16 bench in rootless podman
tools/test-bench.sh test                           # the whole suite, on the working tree as it is now
tools/test-bench.sh down
```

`git config core.hooksPath .githooks` makes `tools/check.sh` the pre-commit hook; CI runs it on every push.

The bench installs the `payments` app (version-16) when the image lacks it. Run the bench on a build runner,
never a desktop. `BENCH_PORT_BASE` picks the three ports it uses (MariaDB, Redis,
desk). `BENCH_IMAGES` names a directory of saved images (`erpnext_v16.36.1.tar`, `mariadb_11.8.tar`,
`redis_7-alpine.tar`, or single archive paths); on the build runners prod parity is
`/var/cache/runner/images/mariadb-11.8-redis-7` plus `/var/cache/runner/images/erpnext-v16.50.0-frappe-v16.51.1-payments-cca07d9`
with `BENCH_ERPNEXT_IMAGE=localhost/erpnext-prod:v16.50.0-f2871914-pcca07d9`. Without it
podman pulls the images itself.

## Not done yet

- Holds by gateway: Stripe, Braintree, PayPal, Razorpay and Paymob through this app's adapters
  (`auction/gateways/`); Square and Helcim through their own apps (frappe-payment-square, frappe-payment-helcim).
  M-Pesa and GoCardless can't hold. Paymob holds on the Auth/Capture integration named in Auction Settings (Paymob
  enables it per integration), whose transaction response callback must be this site's `/auction-hold` page.
  Paytm has no adapter: its pre-auth is enterprise-only, and its public docs give neither the production hosts nor
  how a buyer enters a card for a pre-auth without the card reaching this server. None has run against a live
  gateway account yet; each gateway's go-live gate lists the hold round trips.
- The runner-up fallback covers English and Sealed auctions only (not Uniform Price, Dutch or Best Offer).

## License

AGPL-3.0-or-later.
