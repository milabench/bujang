"""``python -m bujang.instrumentation.validation FOLDER``: the issues of a job's JSON lines files.

``--watch SECONDS`` reads the files again every SECONDS (only what was added); ``--exit-on error``
exits 1 at the first issue of that severity or worse (a wake up condition); ``--json`` one issue per
line as JSON. Without --watch: exit 1 when there is an error.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import ERROR, SEVERITIES, Validation


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bujang.instrumentation.validation", description=__doc__)
    parser.add_argument("folder", help="a job's output folder")
    parser.add_argument("--watch", type=float, default=None, metavar="SECONDS", help="read again every SECONDS")
    parser.add_argument("--exit-on", choices=SEVERITIES, default=None, help="stop at the first issue this severe")
    parser.add_argument("--json", action="store_true", help="the issues as JSON lines")
    args = parser.parse_args(argv)

    validation = Validation(args.folder)
    threshold = SEVERITIES.index(args.exit_on or ERROR)
    while True:
        stop = False
        for issue in validation.run():
            print(json.dumps(issue.to_dict(), default=str) if args.json else str(issue), flush=True)
            stop |= SEVERITIES.index(issue.severity) >= threshold if issue.severity in SEVERITIES else False
        if args.watch is None:
            return 1 if stop else 0
        if stop and args.exit_on:
            return 1
        time.sleep(args.watch)


if __name__ == "__main__":
    sys.exit(main())
