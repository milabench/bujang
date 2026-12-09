"""The version in development: the rules of its changes, added as they are made.

A change that breaks job scripts or code using bujang (a renamed environment variable, module, function,
...) adds its rules here, made with `bujang.migrate.python` / `bujang.migrate.bash` and `SINCE`, and a test
in tests/unit/test_migrate.py. At the release this module becomes ``v<version>.py`` (SINCE = the version)
and an empty one takes its place (docs/Contributing/development.rst, "Release").
"""

from __future__ import annotations

from ..base import UNRELEASED

SINCE = UNRELEASED

RULES: list = []
