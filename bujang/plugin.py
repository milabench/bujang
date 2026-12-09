"""Plugins: one object per installed package, found with the entry point group ``bujang.plugins``,
bringing everything that package adds to bujang. Every part is optional:

* `config_dir`: cluster configuration (``clusters.yaml``, ``profiles.yaml``, ``scripts/``, settings),
  merged after the built-in defaults and before the user files
* `ssh_config`: the ``~/.ssh/config`` entries of its clusters, installed by ``bujang ssh install``
* `organizers()`: `Organizer` classes or objects (folders of the local cache, see `bujang.organizer`)
* `data_processors()`: `DataProcessor` classes or objects reading the data files of the jobs, any
  format (the job page's plots and log view, see `bujang.instrumentation.reader`; `CsvProcessor` is one), tried before
  the JSONL one
* `overview_layout(job, data)`: the layout of the Overview tab of a job (its log view and charts, see
  `bujang.server.overview`), None to leave the job to the next plugin / the settings
* `validators()`: `Validator` classes or objects checking the JSON lines files of a running job (early
  failures, see `bujang.instrumentation.validation`), run after the built-in ones
* `mcp_instructions()`: a paragraph added to the default instructions of the MCP server (the
  ``mcp_instructions`` setting, when set, replaces them all)
* `overview_blocks()`: the Overview block kinds it adds, ``{kind: [field names] or None}`` (None: any
  JSON fields); the server accepts layouts using them, its `ui_extension` draws them
* `ui_extension`: a built ES module (``defineBujangExtension`` of ``@milabench/bujang``, built with
  ``bujangExtensionVite``) the bujang UI imports at start up; its folder is served with it (chunks, CSS)

Write one::

    # my_package/__init__.py
    from bujang.plugin import Plugin, plugin_dir

    class MyPlugin(Plugin):
        name = "mine"
        config_dir = plugin_dir(__file__, "config")

        def organizers(self):
            return [ByMonth]

        def mcp_instructions(self):
            return "Jobs of the `nightly` experiment are submitted by a cron job: do not cancel them."

    # pyproject.toml
    [project.entry-points."bujang.plugins"]
    mine = "my_package:MyPlugin"

The entry point can be a `Plugin` subclass or object, a function returning one, or (configuration
only) a dict ``{"name", "config_dir", "ssh_config"}`` or a folder path. A hook that raises is
skipped with a warning: a plugin never stops bujang.

Plugins only run where bujang serves its API (and in the MCP server): a job never imports them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

from .instrumentation.reader import (  # noqa: F401  (for the plugins)
    LOG,
    METRIC,
    OTHER,
    CsvProcessor,
    DataProcessor,
    JsonlProcessor,
    RecordProcessor,
)

log = logging.getLogger("bujang")


class Plugin:
    """Base class of the plugins: override the attributes and hooks the plugin provides."""

    # its name in BUJANG_PLUGINS / the `plugins` setting (the entry point name when empty)
    name: str = ""
    # folder with the cluster configuration layout (bujang.server.sources)
    config_dir: str | None = None
    # ~/.ssh/config entries (ALL_CAPS_WITH_UNDERSCORE tokens are placeholders filled at install)
    ssh_config: str | None = None
    # version of the distribution, filled when the plugin is discovered
    version: str | None = None
    # the built JS module of its UI extension: plugin_dir(__file__, "ui", "index.js")
    ui_extension: str | None = None

    def organizers(self) -> Iterable:
        """`Organizer` subclasses or objects; the `organizers` setting picks them by name"""
        return ()

    def data_processors(self) -> Iterable:
        """`DataProcessor` subclasses or objects: the first one whose `match()` takes a file reads it,
        the JSONL one reads the others"""
        return ()

    def overview_layout(self, job, data: dict) -> dict | None:
        """The Overview layout of `job` (a `bujang.organizer.JobInfo`: id, path, meta(), argument(),
        cluster, ...), None when this plugin has none for it. `data`: its data files with their
        events, roles and fields (GET /jobs/<id>/data). A layout saved for the job's experiment or
        script wins over it; it wins over the `overview_layout` setting."""
        return None

    def validators(self) -> Iterable:
        """`bujang.instrumentation.validation.Validator` subclasses or configured objects (copied for each
        job: a validator keeps state about the job it reads)"""
        return ()

    def mcp_instructions(self) -> str | None:
        """A short paragraph added to the default instructions of the MCP server"""
        return None

    def overview_blocks(self) -> dict:
        """Overview block kinds this plugin adds: ``{kind: [its field names besides kind and title]}``, or
        ``{kind: None}`` to accept any field. Drawn by the plugin's `ui_extension`."""
        return {}

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"


def plugin_dir(module_file: str, *parts: str) -> str:
    """A folder next to the plugin module: ``plugin_dir(__file__, "config")``"""
    return str(Path(module_file).parent.joinpath(*parts))


def call_hook(plugins: Iterable, hook: str, *args) -> list[tuple[Plugin, object]]:
    """(plugin, result) of `hook` for the plugins that have it, in plugin order; one that raises is
    left out with a warning"""
    results = []
    for plugin in plugins or ():
        method = getattr(plugin, hook, None)
        if not callable(method):
            continue
        try:
            results.append((plugin, method(*args)))
        except Exception as exc:
            log.warning("bujang plugin %s: %s() failed: %s", getattr(plugin, "name", plugin), hook, exc)
    return results


def _instances(plugins: Iterable, hook: str, base: type) -> list:
    """The objects `hook` of the plugins gives, in plugin order, the classes instantiated; what is not
    a `base` is left out with a warning"""
    found = []
    for plugin, items in call_hook(plugins, hook):
        for item in items or ():
            if isinstance(item, type) and issubclass(item, base):
                try:
                    item = item()
                except Exception as exc:
                    log.warning("bujang plugin %s: %s() failed: %s", plugin.name, item.__name__, exc)
                    continue
            if isinstance(item, base):
                found.append(item)
            else:
                log.warning("bujang plugin %s: %r is not a %s", plugin.name, item, base.__name__)
    return found


def data_processors(plugins: Iterable) -> list[DataProcessor]:
    """The `data_processors()` of the plugins, in plugin order (the JSONL one is not in it)"""
    return _instances(plugins, "data_processors", DataProcessor)


def validators(plugins: Iterable, builtin: bool = True) -> list:
    """The validators of the job files: the built-in ones (`builtin`), then the `validators()` of the
    plugins in plugin order (classes and objects, `bujang.instrumentation.validation.Validation` takes both)"""
    from .instrumentation.validation import Validator, default_validators

    found = list(default_validators()) if builtin else []
    for plugin, items in call_hook(plugins, "validators"):
        for item in items or ():
            if isinstance(item, Validator) or (isinstance(item, type) and issubclass(item, Validator)):
                found.append(item)
            else:
                log.warning("bujang plugin %s: %r is not a Validator", plugin.name, item)
    return found


def mcp_paragraphs(plugins: Iterable) -> list[str]:
    """The `mcp_instructions()` of the plugins, the empty ones left out"""
    return [
        text.strip() for _, text in call_hook(plugins, "mcp_instructions") if isinstance(text, str) and text.strip()
    ]


def overview_blocks(plugins: Iterable) -> dict[str, frozenset | None]:
    """{kind: allowed fields (None: any)} of the `overview_blocks()` of the plugins; a later plugin wins on a
    kind, an invalid entry is left out with a warning"""
    found: dict[str, frozenset | None] = {}
    for plugin, kinds in call_hook(plugins, "overview_blocks"):
        if not isinstance(kinds, dict):
            if kinds:
                log.warning("bujang plugin %s: overview_blocks() must return a dict", plugin.name)
            continue
        for kind, fields in kinds.items():
            if not isinstance(kind, str) or not kind.strip():
                log.warning("bujang plugin %s: block kind %r is not a name", plugin.name, kind)
            elif fields is None:
                found[kind] = None
            elif isinstance(fields, (list, tuple, set, frozenset)) and all(isinstance(f, str) for f in fields):
                found[kind] = frozenset(fields)
            else:
                log.warning(
                    "bujang plugin %s: fields of block kind %s must be a list of names or None", plugin.name, kind
                )
    return found


def ui_extensions(plugins: Iterable) -> list[tuple[Plugin, Path]]:
    """(plugin, entry file) of the plugins with a `ui_extension` file, in plugin order; a missing file is left
    out with a warning"""
    found = []
    for plugin in plugins or ():
        entry = getattr(plugin, "ui_extension", None)
        if not entry:
            continue
        path = Path(entry).expanduser()
        if path.is_file():
            found.append((plugin, path.resolve()))
        else:
            log.warning("bujang plugin %s: ui_extension %s is not a file (not built?)", plugin.name, entry)
    return found
