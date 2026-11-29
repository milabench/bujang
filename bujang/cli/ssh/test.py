"""`bujang ssh test`: connect to every cluster (read only, never prompts)."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass

from argklass.arguments import add_arguments, argument
from argklass.command import Command, newparser

from ... import sshcheck
from ... import sshconfig as sc
from . import common


def targets(names: list[str], plugins: list[str], config_paths: list[str]) -> list[sshcheck.Target]:
    """The login host of each configured cluster, then the ssh executor hosts"""
    from ...config import BujangConfig
    from ...server.slurm import clusters_from_dict
    from ...server.sources import MergedConfig, collect_sources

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


class Test(Command):
    """Connect to every cluster (read only, never prompts)"""

    name: str = "test"

    @dataclass
    class Arguments:
        plugin: list[str] = argument(action="append", default=[])  # only the clusters of these plugins
        config: list[str] = argument(action="append", default=[])  # YAML file or config directory, repeatable
        timeout: float = 15  # ssh connect timeout in seconds
        json: bool = False  # machine readable output
        file: str = None  # ssh config to use (ssh's default: ~/.ssh/config)

    @classmethod
    def arguments(cls, subparsers):
        # argklass makes a positional list required; CLUSTER is optional (all of them)
        parser = newparser(subparsers, cls)
        parser.add_argument("clusters", nargs="*", help="clusters or hosts to test (all)")
        add_arguments(parser, cls.Arguments)
        cls.set_parser_description(parser)

    @staticmethod
    @common.reports_errors
    def execute(args, out=None, run=None) -> int:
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


COMMANDS = Test
