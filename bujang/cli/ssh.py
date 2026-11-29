"""`bujang ssh`: the ssh entries of the plugins in ~/.ssh/config, and a connectivity check.

    bujang ssh show    [--plugin mila] [--set NAME=value]
    bujang ssh install [--plugin mila ...] [--set MILA_USER=me ...] [--file ~/.ssh/config]
                       [--dedupe] [--no-backup] [--dry-run]
    bujang ssh remove  [--plugin mila ...] [--file ...] [--no-backup] [--dry-run]
    bujang ssh test    [CLUSTER ...] [--plugin mila] [--timeout 15] [--json] [--file ssh_config]

install appends the plugin's block between anchors (or replaces it in place when it is there),
remove deletes it. Both back the file up first (<file>.bujang-<date>.bak) and print the diff.
See bujang.sshconfig for the format.
"""

from __future__ import annotations

import json
import os
import sys

from argklass.command import Command, newparser

from .. import sshcheck
from .. import sshconfig as sc


def _plugins(names: list[str] | None):
    """Installed plugins shipping an ssh config (all of them, or `names`)"""
    from ..server.sources import discover_plugins

    found = discover_plugins(names or None)
    if names:
        missing = set(names) - {p.name for p in found}
        if missing:
            raise sc.SshConfigError(f"plugin(s) not installed: {', '.join(sorted(missing))}")
    with_ssh = [p for p in found if p.ssh_config]
    if names:
        without = [p.name for p in found if not p.ssh_config]
        if without:
            raise sc.SshConfigError(f"plugin(s) without an ssh config: {', '.join(without)}")
    return with_ssh


def _values(items: list[str]) -> dict[str, str]:
    values = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise sc.SshConfigError(f"--set {item}: expected NAME=value")
        values[key] = value
    return values


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fp:
        return fp.read()


def _ask(name: str, plugin: str, text: str, values: dict, old: str, interactive: bool) -> dict:
    """Values of every placeholder: --set, then the ones remembered in the file, then a prompt"""
    remembered = next((b.values for b in sc.installed(old) if b.name == name), {})
    merged = {**remembered, **values}
    missing = [p for p in sc.placeholders(text) if p not in merged]
    if missing and not interactive:
        raise sc.SshConfigError(
            f"{plugin}: no value for {', '.join(missing)}: pass --set " + " --set ".join(f"{m}=..." for m in missing)
        )
    for name_ in missing:
        while True:
            value = input(f"{plugin}: {name_} = ").strip()
            if value and " " not in value:
                merged[name_] = value
                break
            print("  one word, not empty", file=sys.stderr)
    return merged


class Ssh(Command):
    """The ssh entries of the plugins in ~/.ssh/config (show, install, remove) and a connectivity test."""

    name: str = "ssh"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Ssh)
        sub = parser.add_subparsers(dest="ssh_command")

        def common(p, file=True):
            p.add_argument("--plugin", action="append", default=[], help="plugin name, repeatable (all of them)")
            if file:
                p.add_argument("--file", default="~/.ssh/config", help="ssh config to edit (~/.ssh/config)")

        show = sub.add_parser("show", help="print the rendered block of each plugin")
        common(show)
        show.add_argument("--set", action="append", default=[], metavar="NAME=value", help="placeholder value")

        install = sub.add_parser("install", help="add or update the plugin blocks in the ssh config")
        common(install)
        install.add_argument("--set", action="append", default=[], metavar="NAME=value", help="placeholder value")
        install.add_argument("--dedupe", action="store_true", help="remove the Host entries the blocks redefine")
        install.add_argument("--no-backup", action="store_true", help="do not copy the file first")
        install.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")

        remove = sub.add_parser("remove", help="remove the plugin blocks from the ssh config")
        common(remove)
        remove.add_argument("--no-backup", action="store_true", help="do not copy the file first")
        remove.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")

        test = sub.add_parser("test", help="connect to every cluster (read only, never prompts)")
        test.add_argument("clusters", nargs="*", help="clusters or hosts to test (all)")
        test.add_argument("--plugin", action="append", default=[], help="only the clusters of these plugins")
        test.add_argument("--config", action="append", default=[], help="YAML file or config directory")
        test.add_argument("--timeout", type=float, default=15, help="ssh connect timeout in seconds (15)")
        test.add_argument("--json", action="store_true", help="machine readable output")
        test.add_argument("--file", default=None, help="ssh config to use (ssh's default: ~/.ssh/config)")

    @staticmethod
    def execute(args):
        command = getattr(args, "ssh_command", None)
        try:
            if command == "show":
                return show(args)
            if command == "install":
                return install(args)
            if command == "remove":
                return remove(args)
            if command == "test":
                return test(args)
        except sc.SshConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print("usage: bujang ssh {show,install,remove,test} ...", file=sys.stderr)
        return 1


def show(args, out=None) -> int:
    out = out or sys.stdout
    path = sc.resolve_path(args.file)
    old = sc.read_config(path)
    values = _values(args.set)
    for plugin in _plugins(args.plugin):
        text = _read_text(plugin.ssh_config)
        remembered = next((b.values for b in sc.installed(old) if b.name == plugin.name), {})
        merged = {**remembered, **values}
        missing = [p for p in sc.placeholders(text) if p not in merged]
        if missing:
            print(f"# {plugin.name}: placeholders without a value: {', '.join(missing)}", file=sys.stderr)
            out.write(sc.render(text, merged))
        else:
            out.write(sc.make_block(plugin.name, plugin.version, text, merged))
    return 0


def _write(path: str, plan: sc.Plan, no_backup: bool, dry_run: bool, out) -> int:
    for message in plan.messages:
        print(message, file=out)
    for warning in plan.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if not plan.changed:
        print(f"{path}: up to date", file=out)
        return 0
    out.write(plan.diff(path))
    if dry_run:
        print("(dry run, nothing written)", file=out)
        return 0
    if not no_backup and (copy := sc.backup(path)):
        print(f"backup: {copy}", file=out)
    sc.write_config(path, plan.new)
    print(f"wrote {path}", file=out)
    return 0


def install(args, out=None, interactive: bool | None = None) -> int:
    out = out or sys.stdout
    path = sc.resolve_path(args.file)
    plugins = _plugins(args.plugin)
    if not plugins:
        raise sc.SshConfigError("no installed plugin ships an ssh config")
    if interactive is None:
        interactive = sys.stdin.isatty()

    values = _values(args.set)
    text = old = sc.read_config(path)
    aliases = []
    plan = None
    messages, warnings = [], []
    for plugin in plugins:
        content = _read_text(plugin.ssh_config)
        merged = _ask(plugin.name, plugin.name, content, values, text, interactive)
        plan = sc.plan_install(text, plugin.name, plugin.version, content, merged, dedupe=args.dedupe)
        messages += plan.messages
        warnings += plan.warnings
        aliases += plan.aliases
        text = plan.new

    final = sc.Plan(old=old, new=text, messages=messages, warnings=warnings, aliases=aliases)
    rc = _write(path, final, args.no_backup, args.dry_run, out)
    if rc == 0 and final.changed and not args.dry_run:
        failures = sc.check_aliases(path, aliases)
        for failure in failures:
            print(f"warning: ssh -G {failure}", file=sys.stderr)
        if not failures and aliases:
            print(f"ssh -G parses every alias: {' '.join(aliases)}", file=out)
    return rc


def remove(args, out=None) -> int:
    out = out or sys.stdout
    path = sc.resolve_path(args.file)
    old = sc.read_config(path)
    plan = sc.plan_remove(old, args.plugin or None)
    if not plan.messages:
        print(f"{path}: no bujang block to remove", file=out)
        return 0
    return _write(path, plan, args.no_backup, args.dry_run, out)


#
# test
#
def targets(names: list[str], plugins: list[str], config_paths: list[str]) -> list[sshcheck.Target]:
    """The login host of each configured cluster, then the ssh executor hosts"""
    from ..config import BujangConfig
    from ..server.slurm import clusters_from_dict
    from ..server.sources import MergedConfig, collect_sources

    config = BujangConfig.from_env(extra_config_paths=config_paths)
    if plugins:
        config.plugins = plugins
    sources, found = collect_sources(config.plugins, config.config_paths, config.user_config_dir)
    for source in sources:
        config.apply_settings(source.settings)
    merged = MergedConfig.merge(sources, found)
    clusters = clusters_from_dict(merged.clusters, None, config.workdir)

    selected = []
    seen = set()
    for name, ctx in clusters.items():
        if plugins and not any(
            s["kind"] == "plugin" and s["name"] in plugins for s in merged.cluster_sources.get(name, [])
        ):
            continue
        hosts = [(ctx.ssh, True)]
        for node in (ctx.config or {}).get("nodes", []):
            for chunk in node.get("chunks", []):
                if chunk.get("executor") == "ssh":
                    hosts += [(h, False) for h in chunk.get("hosts", [])]
        for host, needs_slurm in hosts:
            if names and name not in names and host not in names:
                continue
            if host in seen:
                continue
            seen.add(host)
            selected.append(sshcheck.Target(host, name, ctx.remote_folder, needs_slurm))

    unknown = set(names) - {t.cluster for t in selected} - {t.host for t in selected}
    if unknown:
        raise sc.SshConfigError(f"unknown cluster or host: {', '.join(sorted(unknown))}")
    return selected


def test(args, out=None, run=None) -> int:
    out = out or sys.stdout
    selected = targets(args.clusters, args.plugin, args.config)
    if not selected:
        raise sc.SshConfigError("no cluster configured")
    ssh_config = sc.resolve_path(args.file) if args.file else None
    results = sshcheck.check_all(selected, args.timeout, run or sshcheck._run, ssh_config)
    if args.json:
        json.dump([r.as_dict() for r in results], out, indent=2)
        out.write(os.linesep)
    else:
        print(sshcheck.table(results), file=out)
    return 0 if all(r.ok for r in results) else 1


COMMANDS = [Ssh]
