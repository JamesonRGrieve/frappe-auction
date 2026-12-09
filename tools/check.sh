#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The checks that need no bench: ruff's formatter and linter, and the pure tests (rules and gateway adapters,
# which import neither frappe nor erpnext). The pre-commit hook and CI run this; the rest of the suite needs
# ERPNext and runs on a build runner through tools/test-bench.sh.
main() {
	set -uo pipefail
	local root status=0
	root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
	cd "$root" || exit 1
	# pyproject pins the version (required-version); an installed ruff of another version fails loudly.
	local ruff=(ruff)
	command -v ruff >/dev/null || ruff=(uvx ruff@0.17.6)
	"${ruff[@]}" format --check auction || status=1
	"${ruff[@]}" check auction || status=1
	python3 -m unittest auction.tests.test_rules auction.tests.test_gateways || status=1
	exit "$status"
}
main "$@"
