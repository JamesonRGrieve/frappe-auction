# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each controller's generated field block against its doctype's meta (the DocType JSON), both ways: every field
frappe's TypeExporter (frappe/types/exporter.py, v16.62.2) would declare is declared with that exact annotation,
and nothing else is. A doctype edit that skipped the block's regeneration fails here. Pure: it parses the modules
and reads the JSON, so it needs no site."""

from __future__ import annotations

import ast
import json
import unittest
from keyword import iskeyword
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
# frappe.model.no_value_fields and table_fields; the DF names in frappe.types; the exporter's non-nullable types.
NO_VALUE = {
	"Section Break", "Column Break", "Tab Break", "Attachment Gallery", "HTML", "Table", "Table MultiSelect",
	"Button", "Image", "Fold", "Heading", "Vue Component",
}  # fmt: skip
TABLES = {"Table", "Table MultiSelect"}
DF_NAMES = {
	"Data", "Text", "Autocomplete", "Attach", "AttachImage", "Barcode", "Check", "Code", "Color", "Currency", "Date",
	"Datetime", "Duration", "DynamicLink", "Float", "Geolocation", "HTMLEditor", "Icon", "Int", "JSON", "Link",
	"LongInt", "LongText", "MarkdownEditor", "Password", "Percent", "Phone", "ReadOnly", "Rating", "Select",
	"Signature", "SmallText", "TextEditor", "Time", "Table", "TableMultiSelect",
}  # fmt: skip
NON_NULLABLE = {
	"Check", "Currency", "Float", "Int", "Long Int", "Percent", "Rating", "Select", "Table", "Table MultiSelect",
}  # fmt: skip

type Block = dict[str, str]
"""fieldname → its annotation, as `ast.unparse` writes it."""


def scrub(name: str) -> str:
	return name.replace(" ", "_").replace("-", "_").lower()


def normal(annotation: str) -> str:
	return ast.unparse(ast.parse(annotation, mode="eval").body)


def field_type(field: dict[str, object]) -> str | None:
	"""The exporter's annotation for one DocField, or None for a field it leaves out."""
	kind = str(field["fieldtype"])
	if kind in NO_VALUE and kind not in TABLES:
		return None
	name = kind.replace(" ", "")
	if name == "Select":
		typed = "DF.Literal"
	elif name in DF_NAMES:
		typed = f"DF.{name}"
	else:
		return None
	options = str(field.get("options") or "")
	if kind in TABLES:
		if options:
			typed += f"[{options.replace(' ', '')}]"
	elif kind == "Select":
		typed += json.dumps([option.strip() for option in options.split("\n")]) if options else "[None]"
	if kind not in NON_NULLABLE and not field.get("not_nullable") and not field.get("reqd"):
		typed += " | None"
	return normal(typed)


def expected(doc: dict[str, object]) -> Block:
	block: Block = {}
	fields = doc.get("fields")
	assert isinstance(fields, list)
	for field in fields:
		assert isinstance(field, dict)
		fieldname = str(field["fieldname"])
		if iskeyword(fieldname) or (field.get("is_virtual") and not field.get("options")):
			continue
		if (typed := field_type(field)) is not None:
			block[fieldname] = typed
	if doc.get("istable"):
		block |= dict.fromkeys(("parent", "parentfield", "parenttype"), "DF.Data")
	if doc.get("autoname") == "autoincrement":
		block["name"] = normal("DF.Int | None")
	return block


def declared(controller: Path, cls: str) -> Block | None:
	"""The annotations in the class's `if TYPE_CHECKING:` block, or None when the class has no block."""
	for node in ast.walk(ast.parse(controller.read_text())):
		if isinstance(node, ast.ClassDef) and node.name == cls:
			for item in node.body:
				if isinstance(item, ast.If) and isinstance(item.test, ast.Name) and item.test.id == "TYPE_CHECKING":
					return {
						entry.target.id: ast.unparse(entry.annotation)
						for entry in item.body
						if isinstance(entry, ast.AnnAssign) and isinstance(entry.target, ast.Name)
					}
	return None


def doctypes() -> list[tuple[dict[str, object], Path]]:
	found = []
	for path in sorted(APP.glob("*/doctype/*/*.json")):
		doc = json.loads(path.read_text())
		if doc.get("doctype") == "DocType" and path.stem == scrub(doc["name"]):
			found.append((doc, path.with_suffix(".py")))
	return found


class TestFieldBlocks(unittest.TestCase):
	def test_every_controller_block_matches_its_meta(self) -> None:
		found = doctypes()
		self.assertTrue(found)
		for doc, controller in found:
			with self.subTest(doctype=doc["name"]):
				self.assertTrue(controller.exists())
				self.assertEqual(declared(controller, str(doc["name"]).replace(" ", "")), expected(doc))

	def test_annotation_forms(self) -> None:
		self.assertEqual(field_type({"fieldtype": "Link"}), "DF.Link | None")
		self.assertEqual(field_type({"fieldtype": "Link", "reqd": 1}), "DF.Link")
		self.assertEqual(field_type({"fieldtype": "Small Text", "not_nullable": 1}), "DF.SmallText")
		self.assertEqual(field_type({"fieldtype": "Select", "options": "\nA\nB"}), normal('DF.Literal["", "A", "B"]'))
		self.assertEqual(field_type({"fieldtype": "Select"}), "DF.Literal[None]")
		self.assertEqual(field_type({"fieldtype": "Table", "options": "Child Row"}), "DF.Table[ChildRow]")
		self.assertEqual(field_type({"fieldtype": "Table"}), "DF.Table")
		self.assertEqual(field_type({"fieldtype": "Currency"}), "DF.Currency")
		self.assertIsNone(field_type({"fieldtype": "Section Break"}))
		self.assertIsNone(field_type({"fieldtype": "Not A Type"}))

	def test_standard_and_skipped_fields(self) -> None:
		fields = [
			{"fieldname": "from", "fieldtype": "Data"},
			{"fieldname": "shown", "fieldtype": "Data", "is_virtual": 1},
			{"fieldname": "kept", "fieldtype": "Data", "is_virtual": 1, "options": "computed"},
		]
		child: dict[str, object] = {"istable": 1, "autoname": "autoincrement", "fields": fields}
		self.assertEqual(
			expected(child),
			{
				"kept": "DF.Data | None",
				"parent": "DF.Data",
				"parentfield": "DF.Data",
				"parenttype": "DF.Data",
				"name": "DF.Int | None",
			},
		)

	def test_a_class_without_a_block(self) -> None:
		controller = APP / "hooks.py"
		self.assertIsNone(declared(controller, "NoSuchClass"))
