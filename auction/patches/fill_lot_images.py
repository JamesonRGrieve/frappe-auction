# SPDX-License-Identifier: AGPL-3.0-or-later
"""Auctions made before the Image field fetched the item's picture take it now, where they have none."""

from __future__ import annotations

from typing import cast

import frappe


def execute() -> None:
	for name, item in frappe.get_all(
		"Auction", filters={"image": ["is", "not set"]}, fields=["name", "item"], as_list=True
	):
		image = frappe.db.get_value("Item", cast("str", item), "image")
		if image:
			frappe.db.set_value("Auction", cast("str", name), "image", image, update_modified=False)
