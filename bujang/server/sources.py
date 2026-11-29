"""Cluster configuration: discovery and merge of the YAML files of plugins, users and the host.

A config directory (a plugin, a user dir) has the layout::

    clusters.yaml           {name: {ssh, remote_folder, local_folder, login, login_host, proxy, nodes}}
    profiles.yaml           {name: [sbatch args] | {cluster: name, args: [sbatch args]}}
    scripts/<cluster>/*.sh  script templates, scripts/<cluster>/pipeline/*.json pipelines
    *.yaml                  any other file is read as a user file

A user file is one YAML document::

    clusters: {...}         same as clusters.yaml
    profiles: {...}         same as profiles.yaml
    scripts: dir | [dirs]   script folders (relative to the file)
    <field>: value          any other BujangConfig field (local_cache, default_cluster, ...)

`nodes` of a cluster is a dict, or a YAML file relative to the file that names it.

Merge order (later wins, merged per cluster / profile key):
built-in defaults < plugins (sorted by name) < user files < explicit config.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path

import yaml

log = logging.getLogger("bujang")

ENTRY_POINT_GROUP = "bujang.plugins"

# layout files of a config directory, the other *.yaml are user files
_LAYOUT = ("clusters.yaml", "clusters.yml", "profiles.yaml", "profiles.yml")

# keys of a user file that are not BujangConfig fields
_CONFIG_KEYS = ("clusters", "profiles", "scripts")


@dataclass
class BujangPlugin:
    """A distribution shipping cluster configuration: `config_dir` has the config directory layout.

    `ssh_config`: optional ~/.ssh/config entries for the ssh aliases of its clusters, installed by
    `bujang ssh install` (ALL_CAPS_WITH_UNDERSCORE tokens are placeholders filled at install).
    """

    name: str
    config_dir: str
    version: str | None = None
    ssh_config: str | None = None


@dataclass
class ConfigSource:
    """One file or directory that contributes clusters, profiles, scripts or settings"""

    kind: str  # defaults | plugin | user | explicit
    name: str
    path: str | None = None
    clusters: dict = field(default_factory=dict)
    # profiles file read on every use (it can be edited while running) and inline profiles
    profiles_file: str | None = None
    profiles: dict = field(default_factory=dict)
    scripts: list[str] = field(default_factory=list)
    settings: dict = field(default_factory=dict)

    def describe(self) -> dict:
        return {"kind": self.kind, "name": self.name, "path": self.path}

    def load_profiles(self) -> dict:
        profiles = {}
        if self.profiles_file:
            try:
                with open(self.profiles_file) as fp:
                    profiles.update(yaml.safe_load(fp) or {})
            except FileNotFoundError:
                pass
        profiles.update(self.profiles)
        return profiles


#
# Plugins
#
def _as_plugin(name: str, obj, version=None) -> BujangPlugin:
    """Entry point object -> BujangPlugin: a plugin, a dict, a path, a module, or a callable returning one"""
    if isinstance(obj, BujangPlugin):
        return obj
    if isinstance(obj, dict):
        ssh = obj.get("ssh_config")
        return BujangPlugin(
            name=obj.get("name", name),
            config_dir=str(obj["config_dir"]),
            version=version,
            ssh_config=str(ssh) if ssh else None,
        )
    if isinstance(obj, str | os.PathLike):
        return BujangPlugin(name=name, config_dir=str(obj), version=version)
    if hasattr(obj, "config_dir"):
        ssh = getattr(obj, "ssh_config", None)
        return BujangPlugin(
            name=getattr(obj, "name", name),
            config_dir=str(obj.config_dir),
            version=version,
            ssh_config=str(ssh) if ssh else None,
        )
    if callable(obj):
        return _as_plugin(name, obj(), version)
    raise TypeError(f"Plugin {name}: cannot read {obj!r}")


def discover_plugins(names: list[str] | None = None) -> list[BujangPlugin]:
    """Installed plugins (entry point group `bujang.plugins`), sorted by name.

    names: only these plugins; None: all of them; []: none
    """
    if names is not None and len(names) == 0:
        return []

    plugins = []
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        if names is not None and ep.name not in names:
            continue
        try:
            version = ep.dist.version if ep.dist is not None else None
        except Exception:
            version = None
        try:
            plugins.append(_as_plugin(ep.name, ep.load(), version))
        except Exception as exc:
            log.warning("bujang plugin %s failed to load: %s", ep.name, exc)

    return sorted(plugins, key=lambda p: p.name)


#
# Files
#
def _read_yaml(path) -> dict:
    with open(path) as fp:
        data = yaml.safe_load(fp)
    return data if isinstance(data, dict) else {}


def resolve_clusters(definitions: dict, base_dir: str | None) -> dict:
    """Copy of the cluster specs with `nodes` files loaded (relative to base_dir)"""
    clusters = {}
    for name, spec in (definitions or {}).items():
        spec = dict(spec or {})
        nodes = spec.get("nodes")
        if isinstance(nodes, str):
            path = nodes if os.path.isabs(nodes) or base_dir is None else os.path.join(base_dir, nodes)
            with open(os.path.expanduser(path)) as fp:
                spec["nodes"] = yaml.safe_load(fp) or {}
        clusters[name] = spec
    return clusters


def _relative(base_dir, value) -> list[str]:
    if not value:
        return []
    values = value if isinstance(value, list) else [value]
    return [os.path.join(base_dir, os.path.expanduser(str(v))) for v in values]


def load_file(path, kind="user", name=None) -> ConfigSource:
    """A user file (clusters / profiles / scripts / settings keys)"""
    path = os.path.abspath(os.path.expanduser(str(path)))
    base = os.path.dirname(path)
    data = _read_yaml(path)

    return ConfigSource(
        kind=kind,
        name=name or os.path.basename(path),
        path=path,
        clusters=resolve_clusters(data.get("clusters") or {}, base),
        profiles=dict(data.get("profiles") or {}),
        scripts=_relative(base, data.get("scripts")),
        settings={k: v for k, v in data.items() if k not in _CONFIG_KEYS},
    )


def load_dir(path, kind="user", name=None) -> list[ConfigSource]:
    """A config directory: its layout files, then its other YAML files (sorted)"""
    path = os.path.abspath(os.path.expanduser(str(path)))
    source = ConfigSource(kind=kind, name=name or os.path.basename(path), path=path)

    for filename in ("clusters.yaml", "clusters.yml"):
        if os.path.isfile(file := os.path.join(path, filename)):
            source.clusters.update(resolve_clusters(_read_yaml(file), path))

    for filename in ("profiles.yaml", "profiles.yml"):
        if os.path.isfile(file := os.path.join(path, filename)):
            source.profiles_file = file

    if os.path.isdir(scripts := os.path.join(path, "scripts")):
        source.scripts.append(scripts)

    sources = [source]
    for filename in sorted(os.listdir(path)):
        if filename in _LAYOUT or not filename.endswith((".yaml", ".yml")):
            continue
        sources.append(load_file(os.path.join(path, filename), kind=kind, name=f"{source.name}/{filename}"))
    return sources


def load_path(path, kind="user", name=None) -> list[ConfigSource]:
    path = os.path.expanduser(str(path))
    if os.path.isdir(path):
        return load_dir(path, kind, name)
    if os.path.isfile(path):
        return [load_file(path, kind, name)]
    log.warning("bujang config %s does not exist", path)
    return []


DEFAULTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "defaults")


def collect_sources(plugins: list[str] | None, config_paths: list[str], user_config_dir: str | None):
    """Sources in merge order, up to the user files (the explicit config comes on top)"""
    sources = []
    if os.path.isdir(DEFAULTS_DIR):
        sources.extend(load_dir(DEFAULTS_DIR, kind="defaults", name="defaults"))

    found = discover_plugins(plugins)
    for plugin in found:
        sources.extend(load_path(plugin.config_dir, kind="plugin", name=plugin.name))

    if user_config_dir:
        folder = os.path.expanduser(user_config_dir)
        if os.path.isdir(folder):
            for filename in sorted(os.listdir(folder)):
                if filename.endswith((".yaml", ".yml")):
                    sources.append(load_file(os.path.join(folder, filename), kind="user"))

    for path in config_paths or []:
        sources.extend(load_path(path, kind="user"))

    return sources, found


@dataclass
class MergedConfig:
    sources: list[ConfigSource]
    plugins: list[BujangPlugin]
    clusters: dict = field(default_factory=dict)
    cluster_sources: dict = field(default_factory=dict)

    @classmethod
    def merge(cls, sources, plugins) -> MergedConfig:
        merged = cls(sources=sources, plugins=plugins)
        for source in sources:
            for name, spec in source.clusters.items():
                merged.clusters[name] = {**merged.clusters.get(name, {}), **spec}
                merged.cluster_sources.setdefault(name, []).append(source.describe())
        return merged

    def profiles(self) -> tuple[dict, dict]:
        """(name -> profile, name -> source) merged, read now"""
        profiles, origin = {}, {}
        for source in self.sources:
            for name, value in source.load_profiles().items():
                profiles[name] = value
                origin[name] = source.describe()
        return profiles, origin

    def script_roots(self) -> list[str]:
        """Script folders, highest priority first"""
        roots = []
        for source in reversed(self.sources):
            for root in reversed(source.scripts):
                if root not in roots:
                    roots.append(root)
        return roots

    def describe(self) -> dict:
        _, profile_origin = self.profiles()
        return {
            "sources": [s.describe() for s in self.sources],
            "plugins": [
                {"name": p.name, "config_dir": p.config_dir, "version": p.version, "ssh_config": p.ssh_config}
                for p in self.plugins
            ],
            "clusters": {
                name: {"source": sources[-1], "sources": sources} for name, sources in self.cluster_sources.items()
            },
            "profiles": {name: {"source": source} for name, source in profile_origin.items()},
            "scripts": self.script_roots(),
        }


def plugin_dir(module_file: str, *parts: str) -> str:
    """Helper for plugins: a folder next to the plugin module"""
    return str(Path(module_file).parent.joinpath(*parts))
