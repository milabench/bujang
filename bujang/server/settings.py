"""Settings: the user file of `bujang init`, and the logic of the /settings routes.

The user file is ``<user_config_dir>/config.yaml`` (~/.config/bujang/config.yaml): `bujang init`
and ``PUT /settings`` write it, every command and server reads it. The routes that write
(``PUT /settings``, ``/settings/ssh/install``, ``/settings/ssh/remove``) answer 403 unless the
Bujang instance is writable (``BujangConfig(settings_writable=True)``; ``bujang serve`` turns it
on). Secret values and database passwords are never returned.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import yaml

from .. import sshcheck
from .. import sshconfig as sc
from ..config import DEFAULT_MCP_INSTRUCTIONS, BujangConfig
from ..errors import BujangError
from ..plugin import mcp_paragraphs
from ..sshlogin import LoginError
from . import overview, sshsetup
from .slurm import LOCAL

# file written by `bujang init` in the user config dir
USER_FILE = "config.yaml"

# fields of the user file the settings page edits; the ones read only at startup need a restart
EDITABLE = (
    "local_cache",
    "workdir",
    "database_url",
    "show_examples",
    "jobs_merged",
    "mcp_instructions",
    "overview_layout",
)

# what the tables of the databases hold (settings page)
TABLES = {
    # SQLAlchemy (database_url / the host's database)
    "scheduled_jobs": "cron-scheduled job definitions",
    "scheduled_job_runs": "each submission of a scheduled job",
    # state.db
    "jobs": "index of the job folders (rebuilt from jobs/ when deleted)",
    "links": "what the organizer folders hold (rebuilt from jobs/)",
    "kv": "small state: rate limits, leases, sync times, update check",
    "activity": "agent activity log (MCP calls and notes)",
    "tasks": "background tasks running now",
    "task_runs": "history of the background tasks (pruned after task_history_days)",
    "sync_queue": "rsyncs waiting for their cluster (one per cluster at a time)",
    "overview_layouts": "Overview tab layouts saved for an experiment or a script",
}
RESTART = ("local_cache", "database_url")

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# one word: no blank, no quote, no backslash, no comment
_WORD = re.compile(r"^[^\s\"'\\#]+$")

READ_ONLY = (
    "settings are read-only on this server: the host did not turn editing on (BujangConfig(settings_writable=True))"
)


#
# The user file (shared with `bujang init`)
#
def user_file(config: BujangConfig | None = None) -> str | None:
    """~/.config/bujang/config.yaml (None when the user config dir is turned off)"""
    folder = (config or BujangConfig.from_env()).user_config_dir
    if not folder:
        return None
    return os.path.join(os.path.expanduser(folder), USER_FILE)


def resolve_config(config_paths=()) -> BujangConfig:
    """The config `bujang serve` would use: environment, then the settings of the YAML sources"""
    from .sources import collect_sources

    config = BujangConfig.from_env(extra_config_paths=list(config_paths))
    sources, _ = collect_sources(config.plugins, config.config_paths, config.user_config_dir)
    for source in sources:
        config.apply_settings(source.settings)
    return config


def read_settings(path: str | None) -> dict:
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a YAML mapping")
    return data


def write_settings(path: str, settings: dict) -> dict:
    """Set `settings` in the YAML file `path`, keeping its other keys (None removes a key).

    Returns the old values.
    """
    data = read_settings(path)
    old = {key: data.get(key) for key in settings}
    for key, value in settings.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write("# bujang user settings (written by `bujang init`, edit freely)\n")
        yaml.safe_dump(data, fp, sort_keys=False)
    os.replace(tmp, path)
    return old


#
# Validation
#
def one_line(name: str, value, allow_empty: bool = False) -> str:
    """A string without control characters (no newline injection), stripped"""
    if not isinstance(value, str):
        raise BujangError(400, f"{name}: expected a string")
    if _CONTROL.search(value):
        raise BujangError(400, f"{name}: control characters (newlines) are not allowed")
    value = value.strip()
    if not value and not allow_empty:
        raise BujangError(400, f"{name}: empty value")
    return value


# longest mcp_instructions: they are sent to every agent session, keep them short
MCP_INSTRUCTIONS_MAX = 4000


def mcp_instructions(value) -> str | None:
    """Several lines of text (None or blank: back to the default instructions)"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise BujangError(400, "mcp_instructions: expected a string")
    value = value.replace("\r\n", "\n").strip()
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value):
        raise BujangError(400, "mcp_instructions: control characters are not allowed (newlines and tabs are)")
    if len(value) > MCP_INSTRUCTIONS_MAX:
        raise BujangError(400, f"mcp_instructions: at most {MCP_INSTRUCTIONS_MAX} characters, got {len(value)}")
    return value or None


def local_path(name: str, value) -> str:
    """A local path: one line, ~ and relative paths expanded"""
    return os.path.abspath(os.path.expanduser(one_line(name, value)))


def ssh_config_path(value) -> str:
    """The ssh config to read or edit: ~/.ssh/config by default, ~ expanded, symlinks followed"""
    path = sc.resolve_path(one_line("file", value or sshsetup.DEFAULT_SSH_CONFIG))
    if os.path.isdir(path):
        raise BujangError(400, f"file: {path} is a folder")
    return path


def mask_url(url: str | None) -> str | None:
    """The database URL with its password replaced by ***"""
    if not url:
        return url
    try:
        from sqlalchemy.engine import make_url

        return make_url(url).render_as_string(hide_password=True)
    except Exception:
        return re.sub(r"(://[^:/@]*:)[^@]*@", r"\1***@", url)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


class SettingsService:
    """The /settings routes of a Bujang instance (see the module docstring)"""

    def __init__(self, bujang):
        self.bujang = bujang
        # values PUT /settings wrote to the user file and applied to the running server: the sources
        # were read at start up, they do not have them
        self._applied: dict = {}

    @property
    def config(self) -> BujangConfig:
        return self.bujang.config

    def require_writable(self, request=None):
        if not self.bujang.settings_writable:
            raise BujangError(403, READ_ONLY)
        # a JSON content type: browsers send it cross-site only after a CORS preflight
        if request is not None:
            content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
            if content_type != "application/json":
                raise BujangError(415, "send the body as application/json")

    #
    # GET /settings
    #
    def _origin(self, key: str, value) -> dict:
        """Where the running value of the field `key` comes from"""
        env = f"BUJANG_{key.upper()}"
        if os.environ.get(env) is not None and os.environ[env] == str(value):
            return {"kind": "env", "name": env, "path": None}
        if key in self._applied and self._applied[key] == value:
            if getattr(BujangConfig(), key) == value:
                return {"kind": "default", "name": "default", "path": None}
            return {"kind": "user", "name": USER_FILE, "path": self.user_file_path()}
        # the first source that sets it wins (BujangConfig.apply_settings)
        for source in self.bujang.config_sources.sources:
            if key in source.settings:
                if source.settings[key] == value:
                    return source.describe()
                break
        if getattr(BujangConfig(), key) == value:
            return {"kind": "default", "name": "default", "path": None}
        return {"kind": "code", "name": "BujangConfig", "path": None}

    def _field(self, key: str, file_values: dict) -> dict:
        value = getattr(self.config, key)
        origin = self._origin(key, value)
        env = f"BUJANG_{key.upper()}"
        file_value = file_values.get(key)
        # the user file decides when nothing above it sets the field
        overridden = origin["kind"] in ("env", "code") or (
            origin["kind"] != "default" and origin.get("path") != self.user_file_path()
        )
        editable = True
        reason = None
        if key == "database_url" and self.config.database is not None:
            editable, reason = False, "the host passes the database in code (BujangConfig(database=...))"
        masked = key == "database_url"
        shown = mask_url(value) if masked else value
        if key == "database_url" and not value and self.config.database is None:
            shown = None
        pending = file_value is not None and file_value != value and not overridden
        return {
            "value": shown,
            "file": mask_url(file_value) if masked else file_value,
            "origin": origin,
            "env": env if os.environ.get(env) is not None else None,
            "overridden": overridden,
            "restart": key in RESTART,
            "pending": pending,
            "editable": editable,
            "reason": reason,
        }

    def user_file_path(self) -> str | None:
        return user_file(self.config)

    def _clusters(self) -> list[dict]:
        sources = self.bujang.config_sources.sources
        out = []
        for name, ctx in self.bujang.clusters.items():
            origin = {"kind": "workdir", "name": "workdir", "path": None}
            for source in reversed(sources):
                spec = source.clusters.get(name)
                if spec and spec.get("remote_folder"):
                    origin = source.describe()
                    break
            out.append({"name": name, "ssh": ctx.ssh, "remote_folder": ctx.remote_folder, "origin": origin})
        return out

    def _database(self) -> dict:
        config = self.config
        db = config.database
        info = {
            "host_provided": db is not None,
            "kind": None,
            "url": None,
            "backend": None,
            "sqlite_path": None,
            "host": None,
            "name": None,
            "editable": db is None,
            "enabled": self.bujang.has_database,
            "tables": [],
            "error": None,
        }
        url = None
        if db is not None:
            from sqlalchemy.engine import Engine

            if isinstance(db, Engine):
                info["kind"] = "engine"
                url = db.url
            else:
                info["kind"] = "sessionmaker" if hasattr(db, "kw") else "callable"
                bind = getattr(db, "kw", {}).get("bind")
                url = getattr(bind, "url", None)
        elif self.bujang.has_database:
            info["kind"] = "url"
            url = config.resolved_database_url()

        if url is not None:
            try:
                from sqlalchemy.engine import make_url

                parsed = make_url(str(url)) if not hasattr(url, "drivername") else url
                info["url"] = parsed.render_as_string(hide_password=True)
                info["backend"] = parsed.get_backend_name()
                if info["backend"] == "sqlite":
                    info["sqlite_path"] = parsed.database
                else:
                    info["host"] = parsed.host
                    info["name"] = parsed.database
            except Exception as exc:
                info["url"] = mask_url(str(url))
                info["error"] = f"invalid database URL: {type(exc).__name__}"

        if self.bujang.has_database and info["error"] is None:
            info["tables"], info["error"] = self._tables(info)
        for table in info["tables"]:
            table["description"] = TABLES.get(table["name"])
        info["local"] = self._local_databases()
        return info

    def _local_databases(self) -> list[dict]:
        """The SQLite files of the local cache: state.db (index, tasks, ...) and fakeslurm.db"""
        from .state import sqlite_tables

        out = []
        for name, what in (
            ("state.db", "the index of jobs/, small state, agent activity, background tasks and their history"),
            ("fakeslurm.db", "the fake Slurm of the local clusters"),
        ):
            path = os.path.join(self.bujang.local_cache, name)
            entry = {"name": name, "path": path, "description": what, "exists": os.path.exists(path),
                     "size": None, "tables": [], "error": None}  # fmt: skip
            if entry["exists"]:
                try:
                    entry["size"] = sum(
                        os.path.getsize(p) for p in (path, path + "-wal", path + "-shm") if os.path.exists(p)
                    )
                    entry["tables"] = [
                        {**t, "exists": True, "description": TABLES.get(t["name"])} for t in sqlite_tables(path)
                    ]
                except Exception as exc:
                    entry["error"] = f"cannot read the tables ({type(exc).__name__})"
            out.append(entry)
        return out

    def _tables(self, info) -> tuple[list[dict], str | None]:
        from sqlalchemy import func, inspect, select

        from ..models import Base

        # a sqlite file that is not there yet: no tables, and do not create it
        path = info.get("sqlite_path")
        if path and path != ":memory:" and not os.path.exists(path):
            return [{"name": t.name, "exists": False, "rows": None} for t in Base.metadata.sorted_tables], None
        try:
            with self.bujang.session() as session:
                existing = set(inspect(session.get_bind()).get_table_names())
                tables = []
                for table in Base.metadata.sorted_tables:
                    rows = None
                    if table.name in existing:
                        rows = session.execute(select(func.count()).select_from(table)).scalar()
                    tables.append({"name": table.name, "exists": table.name in existing, "rows": rows})
                return tables, None
        except Exception as exc:
            # the message of a driver error can carry the URL: only its type
            return [], f"cannot read the tables ({type(exc).__name__})"

    def _general(self) -> dict:
        from .. import __version__

        server = dict(self.bujang.server_info)
        mcp = dict(server.pop("mcp", None) or {})
        mcp.setdefault("mounted", False)
        mcp.setdefault("path", None)
        mcp.setdefault("disabled", False)
        if not mcp.get("url"):
            mcp["url"] = self.config.mcp_url or _mcp_served_url()
        # what mcp_instructions replaces (the settings page shows it when the field is empty)
        mcp["default_instructions"] = "\n\n".join(
            [DEFAULT_MCP_INSTRUCTIONS, *mcp_paragraphs(self.bujang.config_sources.plugins)]
        )
        return {
            "version": __version__,
            "plugins": [
                {"name": p.name, "version": p.version, "ssh_config": bool(p.ssh_config)}
                for p in self.bujang.config_sources.plugins
            ],
            "default_cluster": self.bujang.default_cluster_name,
            "clusters": list(self.bujang.clusters),
            "server": {
                "standalone": bool(server.get("standalone", False)),
                "host": server.get("host"),
                "url": server.get("url"),
            },
            "mcp": mcp,
        }

    def info(self) -> dict:
        path = self.user_file_path()
        try:
            file_values = read_settings(path)
            file_error = None
        except Exception as exc:
            file_values, file_error = {}, str(exc)
        writable = bool(self.bujang.settings_writable)
        return {
            "writable": writable,
            "read_only_reason": None if writable else READ_ONLY,
            "user_file": {
                "path": path,
                "exists": bool(path and os.path.exists(path)),
                "user_config_dir": self.config.user_config_dir,
                "error": file_error,
            },
            "fields": {key: self._field(key, file_values) for key in EDITABLE},
            "secrets_file": self.config.secrets_file,
            "clusters": self._clusters(),
            "sources": self.bujang.config_sources.describe(),
            "database": self._database(),
            "general": self._general(),
        }

    #
    # PUT /settings
    #
    def update(self, body, request=None) -> dict:
        self.require_writable(request)
        if not isinstance(body, dict) or not body:
            raise BujangError(400, f"expected a JSON object with some of {', '.join(EDITABLE)}")
        unknown = set(body) - set(EDITABLE)
        if unknown:
            raise BujangError(400, f"not editable here: {', '.join(sorted(unknown))}")
        settings = {}
        if "local_cache" in body:
            folder = local_path("local_cache", body["local_cache"])
            if os.path.exists(folder) and not os.path.isdir(folder):
                raise BujangError(400, f"local_cache: {folder} exists and is not a folder")
            settings["local_cache"] = folder
        if "workdir" in body:
            # a folder of the clusters: kept as given (~ is the remote home)
            settings["workdir"] = one_line("workdir", body["workdir"])
        for key in ("show_examples", "jobs_merged"):
            if key in body:
                if not isinstance(body[key], bool):
                    raise BujangError(400, f"{key}: expected true or false")
                settings[key] = body[key]
        if "mcp_instructions" in body:
            settings["mcp_instructions"] = mcp_instructions(body["mcp_instructions"])
        if "overview_layout" in body:
            value = body["overview_layout"]
            try:
                settings["overview_layout"] = None if value is None else overview.validate(value)
            except ValueError as exc:
                raise BujangError(400, f"overview_layout: {exc}") from None
        if "database_url" in body:
            if self.config.database is not None:
                raise BujangError(400, "database_url: the host passes the database in code, it is not editable")
            value = body["database_url"]
            if value is None or (isinstance(value, str) and not value.strip()):
                settings["database_url"] = None  # back to sqlite in the job folder
            else:
                value = one_line("database_url", value)
                current = self.config.database_url or self.config.resolved_database_url()
                if "***" in value and value == mask_url(current):
                    pass  # the masked value sent back: unchanged
                else:
                    try:
                        from sqlalchemy.engine import make_url

                        make_url(value)
                    except Exception:
                        raise BujangError(400, "database_url: not a database URL") from None
                    settings["database_url"] = value

        path = self.user_file_path()
        if path is None:
            raise BujangError(409, "the user config dir is turned off (user_config_dir=None)")
        if not settings:
            return {"written": None, "applied": [], "restart": [], "settings": self.info()}

        if "local_cache" in settings:
            os.makedirs(settings["local_cache"], exist_ok=True)
        try:
            write_settings(path, settings)
        except ValueError as exc:
            raise BujangError(409, str(exc)) from None

        applied, restart = [], []
        for key, value in settings.items():
            field = self._field(key, read_settings(path))
            if field["overridden"]:
                continue
            if key in RESTART:
                restart.append(key)
            elif key == "workdir":
                self._applied[key] = value
                self.config.workdir = value
                self.bujang.reload()
                applied.append(key)
            elif key in ("show_examples", "jobs_merged", "overview_layout"):
                self._applied[key] = value
                setattr(self.config, key, value)
                applied.append(key)
            elif key == "mcp_instructions":
                self._applied[key] = value
                self.config.mcp_instructions = value
                # the agents connecting from now on get them (open sessions keep theirs)
                module = sys.modules.get("bujang.mcp_server")
                if module is not None:
                    module.set_instructions(value)
                applied.append(key)
        return {
            "written": {"path": path, "keys": sorted(settings)},
            "applied": applied,
            "restart": restart,
            "settings": self.info(),
        }

    #
    # GET /settings/secrets
    #
    def secrets(self) -> dict:
        """Names and sources of the secrets, never their values"""
        from .secrets import EnvSecretProvider, FileSecretProvider, TomlSecretProvider

        store = self.bujang.secret_store
        file_provider = store.file_provider()
        names: dict[str, dict] = {}
        providers = []
        for provider in store.providers:
            kind = provider.name.split(":", 1)[0].split("/", 1)[0]
            providers.append({"kind": kind, "name": provider.name, "available": bool(provider.available())})
            if isinstance(provider, FileSecretProvider | TomlSecretProvider) and provider.available():
                for key in provider.keys():
                    names.setdefault(key, {"name": key, "source": "file" if kind == "file" else "toml"})
        env = any(isinstance(p, EnvSecretProvider) for p in store.providers)
        for entry in names.values():
            entry["env_shadowed"] = env and os.environ.get(entry["name"]) is not None
        return {
            "secrets": sorted(names.values(), key=lambda e: e["name"]),
            "file": file_provider.name.removeprefix("file:") if file_provider else None,
            "editable": file_provider is not None,
            "providers": providers,
        }

    #
    # SSH
    #
    def _plugins(self, names=None) -> list:
        try:
            return sshsetup.ssh_plugins(names or None, found=self.bujang.config_sources.plugins)
        except sc.SshConfigError as exc:
            raise BujangError(400, str(exc)) from None

    def ssh(self, file=None) -> dict:
        path = ssh_config_path(file)
        old = sc.read_config(path)
        plugins, error = [], None
        try:
            plugins = [sshsetup.plugin_status(old, p) for p in self._plugins()]
            known = {p["name"] for p in plugins}
            others = [{"name": b.name, "version": b.version} for b in sc.installed(old) if b.name not in known]
        except sc.SshConfigError as exc:
            error, others = str(exc), []
        return {
            "file": path,
            "default_file": os.path.expanduser(sshsetup.DEFAULT_SSH_CONFIG),
            "exists": os.path.exists(path),
            "plugins": plugins,
            "other_blocks": others,
            "error": error,
            "writable": bool(self.bujang.settings_writable),
        }

    def _values(self, body, plugins) -> dict:
        values = body.get("values") or {}
        if not isinstance(values, dict):
            raise BujangError(400, "values: expected an object {PLACEHOLDER: value}")
        known = {name for p in plugins for name in sc.placeholders(sshsetup.read_text(p.ssh_config))}
        clean = {}
        for key, value in values.items():
            if key not in known:
                raise BujangError(400, f"values: {key!r} is not a placeholder of {', '.join(p.name for p in plugins)}")
            if not isinstance(value, str) or not _WORD.match(value):
                raise BujangError(400, f"values: {key} must be one word (no blank, quote, # or newline)")
            clean[key] = value
        return clean

    def _plan(self, body) -> tuple[str, sc.Plan, str]:
        if body is not None and not isinstance(body, dict):
            raise BujangError(400, "expected a JSON object")
        body = body or {}
        action = body.get("action", "install")
        if action not in ("install", "remove"):
            raise BujangError(400, "action: install or remove")
        path = ssh_config_path(body.get("file"))
        names = body.get("plugins") or None
        if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)):
            raise BujangError(400, "plugins: expected a list of plugin names")
        old = sc.read_config(path)
        try:
            if action == "remove":
                if names:
                    self._plugins(names)  # unknown names are an error, as for install
                plan = sc.plan_remove(old, names)
            else:
                plugins = self._plugins(names)
                if not plugins:
                    raise BujangError(400, "no loaded plugin ships an ssh config")
                given = self._values(body, plugins)
                plan = sshsetup.plan_install_plugins(
                    old, plugins, lambda plugin, content, text: dict(given), dedupe=bool(body.get("dedupe"))
                )
        except sc.SshConfigError as exc:
            raise BujangError(400, str(exc)) from None
        return path, plan, action

    @staticmethod
    def _describe(path: str, plan: sc.Plan, action: str) -> dict:
        return {
            "file": path,
            "action": action,
            "changed": plan.changed,
            "diff": plan.diff(path),
            "messages": plan.messages,
            "warnings": plan.warnings,
            "aliases": plan.aliases,
            "hosts": [sshsetup.host_dict(h) for h in plan.hosts],
            "base": _sha(plan.old),
        }

    def ssh_plan(self, body) -> dict:
        """The diff of an install / remove, nothing written"""
        return self._describe(*self._plan(body))

    def _apply(self, body, request, action: str) -> dict:
        self.require_writable(request)
        body = dict(body or {})
        body["action"] = action
        path, plan, _ = self._plan(body)
        base = body.get("base")
        if base is not None and base != _sha(plan.old):
            raise BujangError(409, f"{path} changed since the preview: preview again")
        result = self._describe(path, plan, action)
        result.update(backup=None, written=False, alias_failures=[])
        if action == "remove" and not plan.messages:
            result["messages"] = [f"{path}: no bujang block to remove"]
            return result
        if not plan.changed:
            return result
        if not body.get("no_backup"):
            result["backup"] = sc.backup(path)
        sc.write_config(path, plan.new)
        result["written"] = True
        if action == "install":
            result["alias_failures"] = sc.check_aliases(path, plan.aliases)
        print(f"[bujang] settings: {action} in {path}", file=sys.stderr)
        return result

    def ssh_install(self, body, request=None) -> dict:
        return self._apply(body, request, "install")

    def ssh_remove(self, body, request=None) -> dict:
        return self._apply(body, request, "remove")

    def ssh_test(self, body, run=None) -> dict:
        """`bujang ssh test`: read only, BatchMode (never prompts), bounded by a deadline"""
        if body is not None and not isinstance(body, dict):
            raise BujangError(400, "expected a JSON object")
        body = body or {}
        names = body.get("clusters") or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise BujangError(400, "clusters: expected a list of cluster or host names")
        try:
            timeout = float(body.get("timeout") or 10)
        except (TypeError, ValueError):
            raise BujangError(400, "timeout: expected a number of seconds") from None
        timeout = min(max(timeout, 1), 60)
        ssh_config = ssh_config_path(body["file"]) if body.get("file") else None
        try:
            targets = sshsetup.ssh_targets(
                self.bujang.clusters, self.bujang.config_sources.cluster_sources, names, body.get("plugins") or []
            )
        except sc.SshConfigError as exc:
            raise BujangError(400, str(exc)) from None
        # each host: three commands of at most timeout + 5 s, in parallel
        deadline = 3 * (timeout + 5)
        run = run or self.bujang.ssh_check_runner or sshcheck._run
        results = sshcheck.check_all(targets, timeout, run, ssh_config, deadline)
        return {
            "ok": all(r.ok for r in results),
            "timeout": timeout,
            "file": ssh_config,
            "results": [r.as_dict() for r in results],
        }

    #
    # /ssh/connections, /ssh/login: open the shared connection of a host (bujang.sshlogin)
    #
    def ssh_connections(self, cluster: str | None = None) -> dict:
        """The ssh hosts of the clusters (login nodes first, then ssh executor hosts) and the
        state of their ControlMaster connection (``ssh -O check``: local, it does not connect)"""
        logins = self.bujang.ssh_logins
        try:
            targets = sshsetup.ssh_targets(
                self.bujang.clusters, self.bujang.config_sources.cluster_sources, [cluster] if cluster else []
            )
        except sc.SshConfigError as exc:
            raise BujangError(400, str(exc)) from None
        targets = [t for t in targets if t.host != LOCAL]
        with ThreadPoolExecutor(max_workers=max(1, min(16, len(targets)))) as pool:
            masters = list(pool.map(lambda t: logins.master(t.host), targets))
        # the clusters with unfinished jobs: the ones the syncs need a connection to
        try:
            busy = {c.name for c in self.bujang.clusters_in_use(fallback=False)}
        except Exception:
            busy = set()
        hosts = []
        for target, master in zip(targets, masters, strict=True):
            active = logins.active(target.host)
            known = self.bujang.known_connection(target.cluster) if target.needs_slurm else None
            hosts.append(
                {
                    "host": target.host,
                    "cluster": target.cluster,
                    "login_node": target.needs_slurm,
                    "master": master,
                    "login": active.as_dict() if active else None,
                    "active_jobs": target.cluster in busy,
                    # what the last sync found when it had no open connection (None: not probed)
                    "reachable": None if master == "open" or known is None else known["ok"],
                    "reason": None if master == "open" or known is None else known["reason"],
                }
            )
        writable = bool(self.bujang.settings_writable)
        return {"writable": writable, "read_only_reason": None if writable else READ_ONLY, "hosts": hosts}

    def _ssh_host(self, body) -> tuple[str, str | None]:
        """{host} or {cluster} (its login node) -> (ssh alias, cluster); only the configured hosts"""
        if not isinstance(body, dict):
            raise BujangError(400, "expected a JSON object")
        host, cluster = body.get("host"), body.get("cluster")
        if host is not None and not isinstance(host, str) or cluster is not None and not isinstance(cluster, str):
            raise BujangError(400, "host, cluster: expected strings")
        if not host and not cluster:
            raise BujangError(400, "give a host or a cluster")
        try:
            targets = sshsetup.ssh_targets(self.bujang.clusters, self.bujang.config_sources.cluster_sources)
        except sc.SshConfigError as exc:
            raise BujangError(400, str(exc)) from None
        if host:
            found = next((t for t in targets if t.host == host and (not cluster or t.cluster == cluster)), None)
        else:
            found = next((t for t in targets if t.cluster == cluster), None)
        if found is None:
            raise BujangError(404, f"not an ssh host of the clusters: {host or cluster}")
        if found.host == LOCAL:
            raise BujangError(400, f"{found.cluster} is a local cluster: there is nothing to connect to")
        return found.host, found.cluster

    def _login(self, login_id: str):
        try:
            return self.bujang.ssh_logins.get(login_id)
        except KeyError:
            raise BujangError(404, f"no ssh login {login_id}") from None

    def ssh_login_start(self, body, request=None) -> dict:
        self.require_writable(request)
        host, cluster = self._ssh_host(body)
        try:
            return self.bujang.ssh_logins.start(host, cluster).as_dict()
        except LoginError as exc:
            raise BujangError(400, str(exc)) from None

    def ssh_login_get(self, login_id: str) -> dict:
        return self._login(login_id).as_dict()

    def ssh_login_answer(self, login_id: str, body, request=None) -> dict:
        self.require_writable(request)
        login = self._login(login_id)
        answer = body.get("answer") if isinstance(body, dict) else None
        if not isinstance(answer, str) or len(answer) > 1024 or "\n" in answer or "\r" in answer:
            raise BujangError(400, "answer: expected one line of text")
        try:
            return self.bujang.ssh_logins.answer(login.id, answer).as_dict()
        except LoginError as exc:
            raise BujangError(409, str(exc)) from None

    def ssh_login_cancel(self, login_id: str, request=None) -> dict:
        self.require_writable(request)
        return self.bujang.ssh_logins.cancel(self._login(login_id).id).as_dict()


def _mcp_served_url() -> str | None:
    """The URL bujang.mcp_server serves on, when the host started it (serve_in_background)"""
    module = sys.modules.get("bujang.mcp_server")
    return getattr(module, "SERVED_URL", None) if module is not None else None


__all__ = [
    "EDITABLE",
    "RESTART",
    "SettingsService",
    "USER_FILE",
    "mask_url",
    "read_settings",
    "resolve_config",
    "user_file",
    "write_settings",
]
