"""The ssh setup shared by `bujang ssh` and the settings routes.

The plugins that ship an ssh config, the install plan of several plugins at once, the state of
each plugin block in a config file, and the hosts `bujang ssh test` connects to. The file format
and the edits are in :mod:`bujang.sshconfig`, the connection checks in :mod:`bujang.sshcheck`.
"""

from __future__ import annotations

from collections.abc import Callable

from .. import sshcheck
from .. import sshconfig as sc
from . import slurm as S

DEFAULT_SSH_CONFIG = "~/.ssh/config"


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fp:
        return fp.read()


def ssh_plugins(names: list[str] | None = None, found: list | None = None) -> list:
    """Plugins shipping an ssh config: the installed ones, or `found`; `names` restricts them.

    A name that is not a plugin, or a plugin without an ssh config, raises SshConfigError.
    """
    if found is None:
        from .sources import discover_plugins

        found = discover_plugins(names or None)
    elif names:
        found = [p for p in found if p.name in names]
    if names:
        missing = set(names) - {p.name for p in found}
        if missing:
            raise sc.SshConfigError(f"plugin(s) not installed: {', '.join(sorted(missing))}")
        without = [p.name for p in found if not p.ssh_config]
        if without:
            raise sc.SshConfigError(f"plugin(s) without an ssh config: {', '.join(without)}")
    return [p for p in found if p.ssh_config]


# values_for(plugin, plugin ssh config text, current config text) -> placeholder values
ValuesFor = Callable[[object, str, str], dict]


def plan_install_plugins(old: str, plugins: list, values_for: ValuesFor, dedupe: bool = False) -> sc.Plan:
    """Install / update the blocks of `plugins` in the config text `old`, one after the other"""
    text = old
    aliases, messages, warnings, hosts = [], [], [], []
    for plugin in plugins:
        content = read_text(plugin.ssh_config)
        plan = sc.plan_install(
            text, plugin.name, plugin.version, content, values_for(plugin, content, text), dedupe=dedupe
        )
        messages += plan.messages
        warnings += plan.warnings
        aliases += plan.aliases
        hosts += plan.hosts
        text = plan.new
    return sc.Plan(old=old, new=text, messages=messages, warnings=warnings, aliases=aliases, hosts=hosts)


def host_dict(host: sc.HostMerge) -> dict:
    return {"alias": host.alias, "source": host.source, "yours": host.yours, "plugin": host.plugin}


def plugin_status(old: str, plugin) -> dict:
    """The block of `plugin` in the config text `old`: installed, version, values, how its hosts merge with
    the user's entries"""
    content = read_text(plugin.ssh_config)
    lines = sc.split_lines(old)
    every = sc.find_blocks(lines)
    blocks = [b for b in every if b.name == plugin.name]
    user = sc.outside(lines)
    block = blocks[0] if blocks else None
    values = dict(block.values) if block else {}
    rendered = sc.render(content, sc.values_of(old, plugin.name, content))
    _, hosts = sc.merge(rendered, user)

    up_to_date = None
    if block is not None:
        try:
            expected = sc.make_block(plugin.name, plugin.version, content, values, sc.detect_newline(old), user)
            up_to_date = "".join(lines[block.start : block.end + 1]) == expected and sc._is_last(lines, block, every)
        except sc.SshConfigError:
            up_to_date = False

    return {
        "name": plugin.name,
        "version": plugin.version,
        "ssh_config": plugin.ssh_config,
        "placeholders": sc.placeholders(content),
        "aliases": sc.host_aliases(rendered),
        "installed": block is not None,
        "installed_version": block.version if block else None,
        "up_to_date": up_to_date,
        "values": values,
        # read in the user's entries
        "inferred": sc.infer_values(content, user),
        "line": block.start + 1 if block else None,
        "duplicates": max(0, len(blocks) - 1),
        "hosts": [host_dict(h) for h in hosts],
    }


def ssh_targets(clusters: dict, cluster_sources: dict, names=(), plugins=()) -> list[sshcheck.Target]:
    """The login host of each cluster, then its ssh executor hosts (data movers).

    `clusters`: name -> ClusterContext; `cluster_sources`: name -> [source descriptions] (the
    clusters of the plugins `plugins` only, when given); `names`: clusters or hosts to keep.
    """
    names = list(names or [])
    plugins = list(plugins or [])
    selected = []
    seen = set()
    for name, ctx in clusters.items():
        if plugins and not any(s["kind"] == "plugin" and s["name"] in plugins for s in cluster_sources.get(name, [])):
            continue
        hosts = [(ctx.ssh, True)]
        for profile in S.cluster_profiles(name, ctx):
            if profile["executor"] == "ssh":
                hosts += [(h, False) for h in profile["hosts"]]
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
