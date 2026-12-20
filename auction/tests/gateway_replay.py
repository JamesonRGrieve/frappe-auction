# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fake gateway API for the adapter tests: it serves recorded exchanges (the request a call must make and the
response the gateway documents for it), each at most once, in any order, and fails on any call none expects.
Response bodies follow each gateway's published API reference; ids and amounts are made up."""

from __future__ import annotations

import json
from typing import TypedDict


class Response:
	def __init__(self, status: int, body: object) -> None:
		self.status_code = status
		self._body = body
		# NVP gateways answer with a form-encoded string, the rest with JSON.
		self.text: str = body if isinstance(body, str) else json.dumps(body)
		self.content: bytes = self.text.encode() if body is not None else b""

	def json(self) -> object:
		return self._body


class Exchange(TypedDict):
	"""A call the gateway expects and the answer it gives."""

	method: str
	url: str
	status: int
	response: object
	expected: dict[str, object]


def exchange(method: str, url: str, response: object, status: int = 200, **expected: object) -> Exchange:
	"""`expected` holds the request parts the call must carry (data, json, params, headers, auth)."""
	return {"method": method, "url": url, "status": status, "response": response, "expected": expected}


class Replay:
	def __init__(self, *exchanges: Exchange) -> None:
		self.pending: list[Exchange] = list(exchanges)
		self.sent: list[dict[str, object]] = []

	def __call__(self, method: str, url: str, timeout: float | None = None, **request: object) -> Response:
		assert timeout, "every gateway call is bounded by a timeout"
		self.sent.append({"method": method, "url": url, **request})
		for index, candidate in enumerate(self.pending):
			if candidate["method"] != method or candidate["url"] != url:
				continue
			if all(request.get(key) == value for key, value in candidate["expected"].items()):
				del self.pending[index]
				return Response(candidate["status"], candidate["response"])
		raise AssertionError(f"Unexpected gateway call: {method} {url} {request}")

	def assert_done(self) -> None:
		assert not self.pending, f"Gateway calls expected but never made: {self.pending}"


class Controller:
	"""A gateway settings document as an adapter reads it: plain fields, and passwords through get_password."""

	def __init__(self, doctype: str, passwords: dict[str, str], **fields: object) -> None:
		self.doctype = doctype
		self._passwords = passwords
		self.__dict__.update(fields)

	def __getattr__(self, name: str) -> object:
		raise AttributeError(name)

	def get_password(self, fieldname: str, raise_exception: bool = True) -> str | None:
		del raise_exception
		return self._passwords.get(fieldname)
