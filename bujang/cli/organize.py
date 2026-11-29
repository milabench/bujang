"""`bujang organize`: rebuild the organizer folders of the local cache (clusters/, experiments/, ...).

``jobs/<job id>/`` holds every job; an organizer folder is a view of it made of symlinks. bujang
keeps them up to date on its own (after a submission, after each book keeping); this command
rebuilds them all, e.g. after adding an organizer or removing job folders by hand.

Examples::

    bujang organize --dry-run        # what would be linked / removed
    bujang organize
"""

from __future__ import annotations

from argklass.command import Command, newparser


class Organize(Command):
    """Rebuild the organizer folders (symlinks into jobs/) of the local cache"""

    name: str = "organize"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Organize)
        parser.add_argument("--config", action="append", default=[], help="YAML file or config directory, repeatable")
        parser.add_argument("--dry-run", action="store_true", help="print what would change, change nothing")
        parser.add_argument("--verbose", "-v", action="store_true", help="list every link added or removed")

    @staticmethod
    def execute(args):
        from ..server.service import Bujang
        from ..server.settings import resolve_config

        config = resolve_config(args.config)
        config.book_keeping_interval = 0
        config.scheduled_jobs = False
        bujang = Bujang(config)

        if not bujang.organizers:
            print("[organize] No organizer (the `organizers` setting is empty)")
            return 0

        report = bujang.organize_jobs(dry_run=args.dry_run)
        verb = "would add" if args.dry_run else "added"
        gone = "would remove" if args.dry_run else "removed"
        for name, changes in report.items():
            print(f"[organize] {name}/: {verb} {len(changes['added'])}, {gone} {len(changes['removed'])}")
            if args.verbose:
                for path in changes["added"]:
                    print(f"  + {path}")
                for path in changes["removed"]:
                    print(f"  - {path}")
        return 0


COMMANDS = [Organize]
