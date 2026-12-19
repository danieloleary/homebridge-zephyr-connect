"""A distribution inventory or secret-pattern regression fails closed."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "package_check", Path(__file__).resolve().parents[1] / "scripts" / "check-packages.py"
)
package_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_check)


def test_extra_members_and_secret_patterns_are_refused():
    with pytest.raises(SystemExit, match="inventory differs"):
        package_check.check_members(
            {"README.md": b"Public", "docs/private-notes.md": b"fixture"}, {"README.md"}
        )
    with pytest.raises(SystemExit, match="Private-data pattern"):
        package_check.check_members(
            {"README.md": b'{"refresh_token":"synthetic-private-fixture"}'}, {"README.md"}
        )
    package_check.check_members({"README.md": b"Ordinary public documentation"}, {"README.md"})
