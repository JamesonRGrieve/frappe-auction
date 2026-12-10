# frappe-auction — Agent Operating Guide

AGPL-3.0-or-later Frappe v16 app (Python 3.14): English, Dutch and sealed-bid auctions for ERPNext items, each
with its own web page, settled into submitted Sales Orders. It lives on Forgejo as Zephyrex/frappe-auction
(`origin`); the `github` remote is a no-push mirror. Standards live in the SOP collectives (Zephyrex SOP
→ *Agent Operating Standards*); this file holds only what is specific to this repo. Card: Zephyrex Software #423.

Deployed on erp.zephyrex.ca (Partout Paradise); the pinned commit is NetBox app extension 316 on SI 188, and card
423 records what's live. Where it goes next is the operator's call.

## Model

- `rules.py`: pure rules, no frappe import. Every format decision lives here and is unit-tested
  (`tests/test_rules.py`). Money is `Decimal`.
- `engine.py`: the only writer of `Auction` status fields and `Auction Bid`. Every write locks the auction row
  first (`_locked`), then re-reads the bids. Status fields are written with `frappe.db.set_value` (`_update`),
  never `save()`, so `Auction.validate`'s locked-terms check doesn't run on engine writes.
- `settle()` runs as Administrator (`_as_administrator`): a Dutch buyer's request and the scheduler both create
  accounting documents the buyer may not.
- `public_state()` is the only thing the web page sees. Never add another bidder's identity or maximum, or a
  sealed amount before the close. Its `history` numbers bidders ("Bidder 2") and shows English prices as they
  were shown, never a maximum. The desk's live head (`api.desk_state`) is the same state seen as a guest. Its
  `bid_count` is counted from the rows the history is drawn from, and Auction Bid's `after_insert` runs
  `engine.recount`, so the stored `Auction.bid_count` (the desk list's) follows the same rule, even for a row a
  seed inserts. Buyers read `display.format_label` ("Live bidding"), never the doctype's format name.
- `display.py` renders what pages and the desk show: headline text (so pages read right before any script
  runs), the item's picture and description when the auction has none, `site_time` and `instant`. Datetimes are
  stored in the site's zone. Times (FDM, 2026-12-10):
  - Staff screens show site time unlabelled, without seconds, in the user's formats (`auction.js` formats
    `desk_state`'s raw `starts_at`/`ends_at`).
  - Buyer pages render `<time datetime=…>` from `instant` (ISO with the site's offset), with the labelled
    `site_time` as its text. Their script swaps in the buyer's own local time, named; the labelled site time
    stays when it can't.
  - The desk's own Datetime fields show the user's zone, so desk JS counts down from the server's seconds, and a
    "now" compared with stored values is `frappe.datetime.system_datetime()`, never `now_datetime()`.
- Every bid, purchase or offer is an `Auction Bid` row made by `_make_row` (checked) and `_submit_row`. After
  Close: `_apply` gives it effect at once. Authorize at Bid: it waits uncounted (`hold_status` Awaiting
  Authorization) until `hold_authorized`, which runs `_check` again **before** counting the row, then `_apply`.
  Rows awaiting or failing a hold never count (`_bid_rows` filters them).
- `settlement.py` makes the documents; `holds.py` is the gateway contract (duck-typed on the payments controller;
  tests patch `auction.holds.provider_for`). Prices are unit prices everywhere.
- `api.py` turns `BidRejected` into `frappe.throw`, so its message reaches the bidder and the transaction rolls
  back.

## Testing

- **The gate is `tools/ci.sh`** (Zephyrex SOP → *Frappe App Testing Standard*): lint, a fresh site at prod's pins with
  webshop (DEPS), migrate twice, every test with 100% line and branch coverage, a clean uninstall. Copied from the
  reference (frappe-new-home-warranty); a copy changes only the knob block. On a runner it runs through
  `tools/runner-ci.sh <sha> <result dir>` against the committed HEAD of this checkout, under a Chief of Staff GO
  (PORT_BASE 48450); nobody touches the tree until DONE. Ruff is 0.17.4, the reference's.
- `tools/test-bench.sh up|test [--no-migrate]|serve|down`: rootless podman with the root on local `/tmp`, host
  network, three ports from `BENCH_PORT_BASE`. On the runners load the shared sets
  (`BENCH_IMAGES=/var/cache/runner/images/mariadb-11.8-redis-7:/var/cache/runner/images/erpnext-v16.50.0-frappe-v16.51.1-payments-cca07d9`,
  `BENCH_ERPNEXT_IMAGE=localhost/erpnext-prod:v16.50.0-f2871914-pcca07d9`: prod's frappe, erpnext and payments
  pins); this card owns both sets. Runner jobs follow
  the Build Runner Budget (BUILD START with an expected duration and BUILD DONE to Chief of Staff). Another app's
  working tree installs first with `BENCH_EXTRA_APPS=name=path` (the store tests need `webshop`).
- `tools/check.sh` is the pre-commit hook (`git config core.hooksPath .githooks`) and CI: ruff plus the pure tests.
- `settle()` runs as Administrator, so anything ERPNext addresses to a document's owner (a Payment Request's
  email) must name the buyer explicitly. Never pass `order_type="Shopping Cart"` to `make_payment_request`: that
  is the webshop checkout's mode, which mutes the email, commits and turns the current response into a redirect.
  ERPNext's own Payment Request email renders a PDF inside the submit, so it is muted and
  `notify.payment_request` queues the app's template instead.
- Emails come from Email Templates (fixtures in `auction/fixtures`, swappable in Auction Settings) through
  `auction.notify`, the house convention (Frappe Development Manager, 2026-12-09); no inline message bodies.
- A has_permission hook can only deny, and any falsy return (None included) denies: return True to leave it to
  the roles. Row-hiding hooks only cover `frappe.get_list`, so reports must not use raw SQL.
- Runner jobs run in a `systemd-run --user --scope -p MemoryMax=…` with `BENCH_CGROUPS=disabled`, so the
  containers stay in the scope and count against the cap; the job checks mariadbd's cgroup after `up`. On a loaded
  runner MariaDB's first start can outlast the default wait: raise `BENCH_DB_READY_ATTEMPTS`.
- Never write a time-zone abbreviation into a test: compute it from `ZoneInfo` at run time (FDM, 2026-12-10).
  tz databases differ: Alberta's move to UTC-6 year-round reads "CST" in the CI image and "MST" on an older host.
- `tests/test_engine.py` runs on the real ERPNext test DB. `open_and_close_due` commits, so tests use their own
  lot item and clear its auctions in `setUp`. Engine calls take `now` so tests set the clock.
