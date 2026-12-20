# SPDX-License-Identifier: AGPL-3.0-or-later
from . import __version__ as _version

app_name = "auction"
app_title = "Auction"
app_publisher = "Zephyrex Technologies Limited"
app_description = "English, Dutch and sealed-bid auctions for ERPNext items, sold through the website"
app_email = "info@zephyrex.ca"
app_license = "AGPL-3.0-or-later"
app_version: str = _version

# bench reads the assignment as text and needs `required_apps = [`, so the type is declared on its own line.
required_apps: list[str]
required_apps = ["frappe", "erpnext"]

# Doctype controllers carry their fields' types (the TYPE_CHECKING blocks), kept current when a doctype is saved.
export_python_type_annotations = True

# Auction.webshop_store, once the webshop's stores exist (auction.stores).
after_install = "auction.stores.ensure_field"
after_migrate = "auction.stores.ensure_field"

# Opens auctions whose start has come and settles those whose end has passed.
scheduler_events: dict[str, dict[str, list[str]]] = {"cron": {"* * * * *": ["auction.engine.open_and_close_due"]}}

# Sealed and Uniform Price bids are hidden from staff until the close (auction.permissions).
permission_query_conditions: dict[str, str] = {"Auction Bid": "auction.permissions.auction_bid_query"}
has_permission: dict[str, str] = {"Auction Bid": "auction.permissions.auction_bid_has_permission"}

# The emails' templates; staff can point Auction Settings at their own (auction.notify).
fixtures: list[dict[str, object]] = [
	{"dt": "Email Template", "filters": [["name", "in", ["Auction Payment Request", "Auction Offer Declined"]]]}
]
