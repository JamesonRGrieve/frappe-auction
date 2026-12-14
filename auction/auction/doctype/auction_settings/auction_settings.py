# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from frappe.model.document import Document


class AuctionSettings(Document):
	"""The Email Templates the auction's own emails use (``auction.notify``), and the Paymob integration card holds
	use (``auction.gateways.paymob``)."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		offer_declined_template: DF.Link | None
		payment_request_template: DF.Link | None
		paymob_hold_integration: DF.Int
	# end: auto-generated types
