"""`bujang wait`: wait until jobs finish, through the API of a bujang server.

Meant for agents: run it as a background shell task, end the turn, and be called back when it
exits (the MCP `wait_for_jobs` tool is capped at a few minutes per call and gives this command line).

    bujang wait 20261201-1203-ab12cd 20261201-1204-ef34gh      # exits when one of them finishes
    bujang wait <ids> --all --timeout 7200 --url http://127.0.0.1:8765

It prints one JSON line when it exits: {"states": {id: state}, "done": [...], "timed_out", "waited_s"}.
Exit code 0 when the jobs finished, 1 on --timeout, 2 when bujang cannot be reached or a job is unknown.
"""

from __future__ import annotations

import json
import sys

from argklass.command import Command, newparser


class Wait(Command):
    """Wait until one (or all, --all) of the jobs reaches a terminal state"""

    name: str = "wait"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Wait)
        parser.add_argument("jr_job_ids", nargs="+", help="jr_job_id of the jobs")
        parser.add_argument("--all", action="store_true", help="wait for all of them (default: the first one)")
        parser.add_argument("--timeout", type=float, default=None, help="give up after this many seconds (never)")
        parser.add_argument("--poll", type=float, default=60, help="seconds between two checks (60, at least 10)")
        parser.add_argument("--url", default=None, help="bujang server ($BUJANG_URL, http://127.0.0.1:8765)")
        parser.add_argument("--agent", default=None, help="name shown on the Agent Activity page")
        parser.add_argument("--verbose", action="store_true", help="print the states after each check (stderr)")

    @staticmethod
    def execute(args):
        from .. import mcp_server

        mcp_server.configure(url=args.url, agent_name=args.agent)

        def show(states):
            if args.verbose:
                print(json.dumps(states), file=sys.stderr, flush=True)

        try:
            result = mcp_server.wait_jobs(
                args.jr_job_ids,
                until="all" if args.all else "any",
                timeout_s=args.timeout,
                poll_s=args.poll,
                on_poll=show,
            )
        except mcp_server.AgentToolError as exc:
            print(json.dumps({"error": str(exc)}), flush=True)
            return 2
        print(json.dumps(result), flush=True)
        return 1 if result["timed_out"] else 0


COMMANDS = [Wait]
