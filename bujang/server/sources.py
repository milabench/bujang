"""Cluster configuration: discovery and merge of the YAML files of plugins, users and the host.

A user file is one YAML document::

    clusters:
      <name>:
        ssh, remote_folder, local_folder, login, login_host, proxy, internet, datamover,
        early_sync_host, early_sync_source
        profiles: {...} | file  the profiles of the cluster (file: relative to this one), see
                                bujang.server.slurm.cluster_profiles
        scripts: dir | [dirs]   its scripts (*.sh) and pipelines (pipeline/*.json)
    global_scripts: dir | [dirs]  scripts and pipelines of every cluster
    hooks: dir | [dirs]     templates of the blocks bujang inserts in the job scripts (as hooks/ below)
    <field>: value          any other BujangConfig field (local_cache, default_cluster, ...)

A config directory (a plugin, a --config folder) has the layout::

    clusters.yaml           {name: cluster}, as under `clusters:`
    *.yaml                  any other file is read as a user file
    layouts/*.yaml          Overview layouts, by script or job pattern (bujang.server.overview)
    hooks/*.sh              the blocks bujang inserts in the job scripts at `# {START}` / `# {END}`
                            (hook_start.sh, hook_end.sh, hook_proxy.sh, hook_epilogue.sh, ...), and
                            the PIPELINE block (hook_pipeline.sh): a file there replaces the one of the
                            same name in bujang/defaults/hooks (bujang.server.slurm.template_dirs)

Still read, the former layout: a `nodes` file or dict in a cluster (node types and their chunks),
top-level `profiles` ({name: [args] | {cluster, args}}: the default cluster without `cluster`),
`scripts` / a scripts/ folder of a config directory (<dir>/<cluster>/, <dir>/common/), profiles.yaml.

Merge order (later wins): built-in defaults < plugins (sorted by name) < user files < explicit
config. Clusters merge per key, their `profiles` per profile (or group) name, their `scripts` add up
(the later source searched first), so do the `hooks` folders.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from importlib.metadata import entry_points

import yaml

from ..plugin import Plugin, plugin_dir  # noqa: F401  (plugin_dir: kept importable from here)

log = logging.getLogger("bujang")

ENTRY_POINT_GROUP = "bujang.plugins"

# layout files of a config directory, the other *.yaml are user files
_LAYOUT = ("clusters.yaml", "clusters.yml", "profiles.yaml", "profiles.yml")

# keys of a user file that are not BujangConfig fields
_CONFIG_KEYS = ("clusters", "profiles", "scripts", "global_scripts", "hooks")


@dataclass(repr=False)
class BujangPlugin(Plugin):
    """A plugin made of configuration only (see `bujang.plugin.Plugin` for the hooks): `config_dir` has
    the config directory layout.

    `ssh_config`: optional ~/.ssh/config entries for the ssh aliases of its clusters, installed by
    `bujang ssh install` (ALL_CAPS_WITH_UNDERSCORE tokens are placeholders filled at install).
    """

    name: str = ""
    config_dir: str | None = None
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
    # former layout: roots with <cluster>/ and common/ folders
    scripts: list[str] = field(default_factory=list)
    # folders of the scripts / pipelines of every cluster
    global_scripts: list[str] = field(default_factory=list)
    # folders of the hook templates (hook_start.sh, ...), see bujang.server.slurm.template_dirs
    hooks: list[str] = field(default_factory=list)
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
def _as_plugin(name: str, obj, version=None) -> Plugin:
    """Entry point object -> Plugin: a Plugin (class or object), a dict, a path, a module, or a callable
    returning one"""
    if isinstance(obj, type) and issubclass(obj, Plugin):
        obj = obj()
    if isinstance(obj, Plugin):
        obj.name = obj.name or name
        if obj.version is None:
            obj.version = version
        for attr in ("config_dir", "ssh_config"):
            if getattr(obj, attr, None) is not None:
                setattr(obj, attr, str(getattr(obj, attr)))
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


def discover_plugins(names: list[str] | None = None) -> list[Plugin]:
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


def _file_path(value: str, base_dir: str | None) -> str:
    value = os.path.expanduser(value)
    return value if os.path.isabs(value) or base_dir is None else os.path.join(base_dir, value)


def resolve_clusters(definitions: dict, base_dir: str | None) -> dict:
    """Copy of the cluster specs with their `profiles` / `nodes` files loaded and their `scripts`
    folders made absolute (relative to base_dir)"""
    clusters = {}
    for name, spec in (definitions or {}).items():
        spec = dict(spec or {})
        for key in ("nodes", "profiles"):
            if isinstance(value := spec.get(key), str):
                with open(_file_path(value, base_dir)) as fp:
                    spec[key] = yaml.safe_load(fp) or {}
        if "scripts" in spec:
            spec["scripts"] = [_file_path(str(v), base_dir) for v in _as_list(spec["scripts"])]
        clusters[name] = spec
    return clusters


def _as_list(value) -> list:
    if not value:
        return []
    return list(value) if isinstance(value, list | tuple) else [value]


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
        global_scripts=_relative(base, data.get("global_scripts")),
        hooks=_relative(base, data.get("hooks")),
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

    if os.path.isdir(hooks := os.path.join(path, "hooks")):
        source.hooks.append(hooks)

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
        if plugin.config_dir:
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
    plugins: list[Plugin]
    clusters: dict = field(default_factory=dict)
    cluster_sources: dict = field(default_factory=dict)

    @classmethod
    def merge(cls, sources, plugins) -> MergedConfig:
        merged = cls(sources=sources, plugins=plugins)
        for source in sources:
            for name, spec in source.clusters.items():
                before = merged.clusters.get(name, {})
                spec = {**before, **spec}
                # profiles per name, scripts add up (the later source first)
                if isinstance(before.get("profiles"), dict) and isinstance(spec.get("profiles"), dict):
                    spec["profiles"] = {**before["profiles"], **spec["profiles"]}
                if before.get("scripts") and "scripts" in source.clusters[name]:
                    spec["scripts"] = [*spec["scripts"], *[s for s in before["scripts"] if s not in spec["scripts"]]]
                merged.clusters[name] = spec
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

    def global_script_dirs(self) -> list[str]:
        """`global_scripts` folders, highest priority first"""
        dirs = []
        for source in reversed(self.sources):
            for folder in reversed(source.global_scripts):
                if folder not in dirs:
                    dirs.append(folder)
        return dirs

    def hook_dirs(self) -> list[str]:
        """Folders of the hook templates, highest priority first (bujang/defaults/hooks last)"""
        dirs = []
        for source in reversed(self.sources):
            for folder in reversed(source.hooks):
                if folder not in dirs:
                    dirs.append(folder)
        return dirs

    def cluster_script_dirs(self) -> list[tuple[str, str]]:
        """(cluster, folder) of the clusters' `scripts`, highest priority first, then the `global_scripts`
        folders as ("common", folder)"""
        dirs = [(name, folder) for name, spec in self.clusters.items() for folder in spec.get("scripts") or []]
        return dirs + [("common", folder) for folder in self.global_script_dirs()]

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
            "hooks": self.hook_dirs(),
            "cluster_scripts": [{"cluster": c, "path": p} for c, p in self.cluster_script_dirs()],
        }
