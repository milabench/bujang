"""The rules of each version that broke code or scripts, oldest first: one module per version
(``v0_1_22.py``: ``SINCE = "0.1.22"`` and its ``RULES``), and `unreleased` for the version in development."""

from __future__ import annotations

from . import unreleased, v0_1_22, v0_1_25

# oldest first: a rule of a version applies after those of the versions before it
VERSIONS = [v0_1_22, v0_1_25, unreleased]


def all_rules() -> list:
    return [rule for version in VERSIONS for rule in version.RULES]


__all__ = ["VERSIONS", "all_rules"]
