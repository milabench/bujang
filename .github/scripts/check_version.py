"""Fail when the versions of the packages differ (or differ from the release tag).

python .github/scripts/check_version.py            # every package has the same version
python .github/scripts/check_version.py v0.1.0     # ... and it is the tag's
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def versions() -> dict[str, str]:
    init = (ROOT / "bujang" / "__init__.py").read_text()
    return {
        "pyproject.toml": tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"],
        "bujang/__init__.py": re.search(r'__version__ = "([^"]+)"', init).group(1),
        "contrib/bujang-mila/pyproject.toml": tomllib.loads(
            (ROOT / "contrib" / "bujang-mila" / "pyproject.toml").read_text()
        )["project"]["version"],
        "ui/package.json": json.loads((ROOT / "ui" / "package.json").read_text())["version"],
        "ui/package-lock.json": json.loads((ROOT / "ui" / "package-lock.json").read_text())["version"],
    }


def main(argv):
    found = versions()
    wanted = argv[1].removeprefix("refs/tags/").removeprefix("v") if len(argv) > 1 else None
    expected = wanted or found["pyproject.toml"]
    wrong = {path: v for path, v in found.items() if v != expected}
    for path, version in found.items():
        print(f"{'ok ' if path not in wrong else 'BAD'} {path}: {version}")
    if wrong:
        print(f"error: versions differ, expected {expected}" + (f" (tag {argv[1]})" if wanted else ""))
        return 1
    print(f"all versions are {expected}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
