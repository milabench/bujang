"""`bujang migrate`: rewrite code and job scripts written for an older bujang.

The rules are in `bujang.migrate.versions`, one module per version: the automatic ones rewrite the
files (renamed modules and environment variables, ...), the manual ones point at the lines to change by
hand. Without --write it only shows the diff.

    bujang migrate ~/my_project slurm/                 # the diff and the lines to change by hand
    bujang migrate ~/my_project --write                # apply
    bujang migrate . --since 0.1.22 --check            # only the changes after 0.1.22; exit 1 when any (CI)
    bujang migrate --list                              # the rules of each version, the unreleased ones last

Exit code 0, 1 with --check when something is left to migrate.
"""

from __future__ import annotations

from argklass.command import Command, newparser


class Migrate(Command):
    """Rewrite code and job scripts written for an older bujang (a diff without --write)"""

    name: str = "migrate"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Migrate)
        parser.add_argument("paths", nargs="*", default=["."], help="files and folders (the current folder)")
        parser.add_argument("--write", action="store_true", help="rewrite the files (default: show the diff)")
        parser.add_argument(
            "--since", default=None, help="the bujang version the code was written for: only the later changes"
        )
        parser.add_argument("--check", action="store_true", help="exit 1 when something is left to migrate")
        parser.add_argument("--quiet", action="store_true", help="no diff, the summary only")
        parser.add_argument("--list", action="store_true", help="list the rules and exit")

    @staticmethod
    def execute(args):
        from .. import migrate

        if args.list:
            for version in migrate.VERSIONS:
                summary = (version.__doc__ or "").strip().split("\n\n")[0].replace("\n", " ")
                print(f"{version.SINCE}: {summary}")
                for rule in version.RULES:
                    print(f"    {'auto  ' if rule.automatic else 'manual'}  {rule.name}")
                if not version.RULES:
                    print("    (none yet)")
            return 0

        results = migrate.migrate(args.paths, since=args.since, write=args.write)
        changed = [r for r in results if r.changed]
        manual = [r for r in results if r.manual]
        for result in changed:
            if not args.quiet and not args.write:
                print(result.diff(), end="")
            counts: dict = {}
            for finding in result.applied:
                counts[finding.rule] = counts.get(finding.rule, 0) + 1
            for rule, n in counts.items():
                print(f"{result.path}: {rule.name} (since {rule.since}){f' x{n}' if n > 1 else ''}")
        if manual:
            print("\nTo change by hand:")
            for result in manual:
                for finding in result.manual:
                    print(f"{result.path}:{finding.line}: {finding.text}")
                    print(f"    {finding.rule.name} (since {finding.rule.since}): {finding.rule.hint}")
        done = "rewritten" if args.write else "to rewrite (--write)"
        print(f"\n{len(changed)} file(s) {done}, {sum(len(r.manual) for r in manual)} line(s) to change by hand")
        if args.check and (manual or (changed and not args.write)):
            return 1
        return 0


COMMANDS = [Migrate]
