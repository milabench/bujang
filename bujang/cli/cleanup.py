"""`bujang cleanup`: remove old job folders of the local cache that never produced any data.

The job folders are ``<local cache>/jobs/`` (``--data-dir``); pipeline runs are left alone, and the
organizer links to the removed folders go with them.

A job folder "has data" when one of the ``--marker`` globs (relative to the job folder, default
``output/*``) matches a non-empty file. A YAML marker also needs at least one top level key
besides the ``--ignore-key`` ones (default: ``version``), so a stub written at start does not count.

Job folders with data are kept whatever their age. The age of a folder is the time since its
``cmd.sh`` was written (at submission, never touched again), else the folder's mtime.

Examples::

    bujang cleanup --dry-run                       # preview, default cutoff: 7 days
    bujang cleanup --min-age-days 14               # with a confirmation prompt
    bujang cleanup --yes --marker 'runs/*.yaml'    # non-interactive (cron)
"""

from __future__ import annotations

import glob
import os
import shutil
import time
from dataclasses import dataclass

from argklass.command import Command, newparser


@dataclass
class RunInfo:
    path: str
    name: str
    age_days: float
    has_data: bool
    reason: str


def _submission_time(run_dir: str) -> float:
    """Submission timestamp of a job folder: cmd.sh is written once at sbatch time"""
    try:
        return os.path.getmtime(os.path.join(run_dir, "cmd.sh"))
    except OSError:
        return os.path.getmtime(run_dir)


def _marker_has_data(path: str, ignore_keys=("version",)) -> bool:
    try:
        if os.path.getsize(path) == 0:
            return False
    except OSError:
        return False

    if not path.endswith((".yaml", ".yml")):
        return True

    import yaml

    try:
        with open(path) as fp:
            content = yaml.safe_load(fp)
    except Exception:
        return False

    if not isinstance(content, dict):
        return bool(content)
    return any(key not in ignore_keys for key in content.keys())


def inspect_run(data_dir: str, name: str, markers=("output/*",), ignore_keys=("version",)) -> RunInfo:
    run_dir = os.path.join(data_dir, name)
    age_days = (time.time() - _submission_time(run_dir)) / 86400

    found = []
    for marker in markers:
        found.extend(p for p in glob.glob(os.path.join(run_dir, marker)) if os.path.isfile(p))

    if not found:
        return RunInfo(run_dir, name, age_days, False, f"no {' / '.join(markers)}")

    for path in found:
        if _marker_has_data(path, ignore_keys):
            return RunInfo(run_dir, name, age_days, True, f"{os.path.relpath(path, run_dir)} has data")

    return RunInfo(run_dir, name, age_days, False, "markers are empty stubs")


class Cleanup(Command):
    """Remove old job folders without data from the local cache."""

    name: str = "cleanup"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Cleanup)
        parser.add_argument(
            "--data-dir", type=str, default=None, help="Folder of the job folders (default: <local cache>/jobs)"
        )
        parser.add_argument(
            "--min-age-days", type=float, default=7.0, help="Only remove folders at least this many days old (7)"
        )
        parser.add_argument(
            "--marker",
            action="append",
            default=None,
            help="glob, relative to the job folder, of the files that hold its data (output/*), repeatable",
        )
        parser.add_argument(
            "--ignore-key",
            action="append",
            default=None,
            help="top level key of a YAML marker that does not count as data (version), repeatable",
        )
        parser.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation")
        parser.add_argument("--dry-run", action="store_true", help="Print what would be removed; delete nothing")

    @staticmethod
    def execute(args):
        data_dir = args.data_dir
        if not data_dir:
            from ..server.organize import JOBS
            from ..server.settings import resolve_config

            data_dir = os.path.join(resolve_config().local_cache_path, JOBS)

        markers = tuple(args.marker or ["output/*"])
        ignore_keys = tuple(args.ignore_key or ["version"])

        if not os.path.isdir(data_dir):
            print(f"[cleanup] No such directory: {data_dir}")
            return 1

        names = sorted(
            n
            for n in os.listdir(data_dir)
            if os.path.isdir(os.path.join(data_dir, n)) and not n.startswith(".") and not _is_run(data_dir, n)
        )

        to_remove = []
        kept_data = 0
        kept_young = 0

        for name in names:
            info = inspect_run(data_dir, name, markers, ignore_keys)

            if info.has_data:
                kept_data += 1
                continue

            if info.age_days < args.min_age_days:
                kept_young += 1
                continue

            to_remove.append(info)

        print(f"[cleanup] Scanned {len(names)} job folder(s) in {data_dir}")
        print(f"[cleanup] Kept (has data):              {kept_data}")
        print(f"[cleanup] Kept (younger than {args.min_age_days:g}d):    {kept_young}")
        print(f"[cleanup] Candidates for removal:       {len(to_remove)}")

        if not to_remove:
            return 0

        for info in to_remove:
            print(f"  - {info.name}  ({info.age_days:.1f}d old, {info.reason})")

        if args.dry_run:
            print("[cleanup] Dry run -- nothing deleted.")
            return 0

        if not args.yes:
            answer = input(f"Delete {len(to_remove)} job folder(s)? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("[cleanup] Aborted.")
                return 1

        removed = 0
        for info in to_remove:
            try:
                shutil.rmtree(info.path)
                removed += 1
            except OSError as exc:
                print(f"[cleanup] Failed to remove {info.path}: {exc}")

        print(f"[cleanup] Removed {removed}/{len(to_remove)} job folder(s).")
        if removed and not args.data_dir:
            _drop_links()
        return 0


def _is_run(data_dir: str, name: str) -> bool:
    """A pipeline run (jobs/<run id>/): not a job, it has no output of its own"""
    path = os.path.join(data_dir, name)
    try:
        with open(os.path.join(path, "meta", "kind.txt")) as fp:
            if fp.read().strip() == "pipeline":
                return True
    except OSError:
        pass
    return os.path.exists(os.path.join(path, "pipeline.json"))


def _drop_links():
    """The organizer links of the removed job folders"""
    try:
        from ..server.organize import Organize, load_organizers
        from ..server.settings import resolve_config
        from ..server.sources import discover_plugins

        config = resolve_config()
        base = os.path.expanduser(config.user_config_dir) if config.user_config_dir else None
        organizers = load_organizers(
            config.organizers,
            base_dir=base,
            defaults={"experiments": {"argument": config.experiment_argument}},
            plugins=discover_plugins(config.plugins),
        )
        report = Organize(config.local_cache_path, organizers).sync()
        removed = sum(len(r["removed"]) for r in report.values())
        if removed:
            print(f"[cleanup] Removed {removed} organizer link(s) to them.")
    except Exception as exc:
        print(f"[cleanup] Could not update the organizer folders ({exc}): run `bujang organize`")


COMMANDS = [Cleanup]
