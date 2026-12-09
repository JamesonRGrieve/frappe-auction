# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from frappe.model.document import Document


class AuctionSettings(Document):
	"""The Email Templates the auction's own emails use (``auction.notify``)."""
