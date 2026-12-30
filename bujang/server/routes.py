"""The HTTP routes of bujang, shared by the FastAPI and Flask adapters.

Paths are relative to the API prefix (``/api/slurm`` by default) and use the Starlette syntax
(``{name}``, ``{name:int}``, ``{name:path}``); the Flask adapter converts them. The order matters
for FastAPI (first match wins): static paths come before the dynamic ones they overlap with.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    # name of the Bujang method handling the route
    handler: str
    # query parameters given to the handler (None when absent)
    query: tuple[str, ...] = ()
    # the parsed JSON body is given as `body`
    body: bool = False
    # the RequestInfo is given as `request`
    request: bool = False

    def params(self) -> list[tuple[str, str]]:
        """(name, converter) of the path parameters"""
        out = []
        for match in re.finditer(r"{(\w+)(?::(\w+))?}", self.path):
            out.append((match.group(1), match.group(2) or "str"))
        return out

    def flask_rule(self) -> str:
        def convert(match):
            name, conv = match.group(1), match.group(2)
            return f"<{conv}:{name}>" if conv else f"<{name}>"

        return re.sub(r"{(\w+)(?::(\w+))?}", convert, self.path)


ROUTES: list[Route] = [
    # Jobs
    Route("GET", "/jobs/persited/old", "persisted_old"),
    Route("GET", "/jobs/persited", "persisted"),
    Route("GET", "/jobs/persited/{limit:int}", "persisted_limited"),
    Route("GET", "/status", "status"),
    Route("GET", "/jobs/all", "all_jobs"),
    Route("GET", "/jobs/old/{job_id:int}", "old_job_status"),
    Route("GET", "/jobs/{job_id:int}", "active_job_status"),
    Route("GET", "/jobs", "jobs", query=("cluster",)),
    Route("GET", "/job/save/{jr_job_id}/{message}", "save_job"),
    # Marks of a job: important, manual groups (groups/<group>/<job id>)
    Route("GET", "/jobs/{jr_job_id}/marks", "job_marks"),
    Route("POST", "/jobs/{jr_job_id}/marks", "job_set_marks", body=True),
    Route("GET", "/groups", "job_groups_list"),
    Route("GET", "/rerun/{jr_job_id}", "rerun"),
    Route("GET", "/jobs/{jr_job_id}/script", "job_script"),
    Route("GET", "/jobs/{jr_job_id}/earlysync/{job_id}", "early_sync"),
    Route("POST", "/submit", "submit", body=True),
    Route("POST", "/cancel/{job_id}", "cancel", query=("cluster",)),
    Route("POST", "/release/{job_id}", "release", query=("cluster",)),
    Route("POST", "/priority/{job_id}", "set_priority", query=("cluster",), body=True),
    Route("GET", "/jobs/{jr_job_id}/acc/{job_id}", "job_acc"),
    Route("GET", "/jobs/{jr_job_id}/info/{job_id}", "job_info"),
    Route("GET", "/jobs/{jr_job_id}/status/{job_id:int}", "job_status"),
    Route("GET", "/jobs/{jr_job_id}/ssh/status", "ssh_job_status"),
    Route("POST", "/jobs/{jr_job_id}/refresh", "job_refresh"),
    Route("DELETE", "/jobs/{jr_job_id}", "job_delete"),
    Route("GET", "/jobs/{jr_job_id}/cluster", "job_cluster_info"),
    Route("GET", "/jobs/{jr_job_id}/info", "job_info_cached"),
    Route("GET", "/jobs/{jr_job_id}/stdout/size", "stdout_size"),
    Route("GET", "/jobs/{jr_job_id}/stdout/tail", "stdout_tail"),
    Route("GET", "/jobs/{jr_job_id}/stdout", "stdout"),
    Route("GET", "/jobs/{jr_job_id}/stdout/{start:int}/{end:int}", "stdout"),
    Route("GET", "/jobs/{jr_job_id}/stderr/size", "stderr_size"),
    Route("GET", "/jobs/{jr_job_id}/stderr/tail", "stderr_tail"),
    Route("GET", "/jobs/{jr_job_id}/stderr", "stderr"),
    Route("GET", "/jobs/{jr_job_id}/stderr/{start:int}/{end:int}", "stderr"),
    # Artifacts: the files of the artifact_dirs of a job folder (output/ by default): HTML reports, plots
    Route("GET", "/jobs/{jr_job_id}/artifacts", "artifacts_list"),
    Route("GET", "/jobs/{jr_job_id}/artifacts/{path:path}", "artifact_file"),
    # data files of the artifact folders, for plots: the files with their schema, and their rows
    Route("GET", "/jobs/{jr_job_id}/data", "data_list"),
    Route(
        "GET",
        "/jobs/{jr_job_id}/data/rows",
        "data_rows",
        query=("files", "event", "fields", "limit", "require", "role", "order"),
    ),
    # Layout of the Overview tab: the one of a job (and where it comes from), the saved ones
    Route("GET", "/jobs/{jr_job_id}/overview/layout", "overview_layout"),
    Route("GET", "/overview/layouts", "overview_layouts"),
    # Overview of a collection (experiments, groups, projects / <value>): the data of its jobs combined
    # (each file under "<job id>/", each row with _job, _label, args), its layout
    Route("GET", "/collections/{organizer}/{value}/data", "collection_data"),
    Route(
        "GET",
        "/collections/{organizer}/{value}/data/rows",
        "collection_rows",
        query=("files", "event", "fields", "limit", "require", "role", "order"),
    ),
    Route("GET", "/collections/{organizer}/{value}/overview/layout", "collection_overview_layout"),
    Route("POST", "/overview/layouts", "overview_layouts_save", body=True),
    # The Markdown note of a collection: what the investigation is for, shown above its panels
    Route("GET", "/collections/{organizer}/{value}/notes", "collection_notes"),
    Route("POST", "/collections/{organizer}/{value}/notes", "collection_notes_save", body=True),
    # Custom dashboards (glob patterns and/or manual run lists compared via /collections/dashboards/<id>/*)
    Route("GET", "/dashboards", "dashboards_list"),
    Route("GET", "/dashboards/{dashboard_id}", "dashboard_get"),
    Route("POST", "/dashboards", "dashboard_save", body=True),
    Route("DELETE", "/dashboards/{dashboard_id}", "dashboard_delete"),
    # Templates and profiles
    Route("GET", "/templates", "templates_list"),
    Route("GET", "/templates/{template_name:path}", "template_content"),
    Route("POST", "/save-template", "save_template", body=True),
    Route("GET", "/clusters", "clusters_list"),
    # what sinfo --json says of a cluster (partitions, nodes, CPUs, GPUs): asked once a day, or on Refresh
    Route("GET", "/clusters/{name}/sinfo", "cluster_sinfo"),
    Route("POST", "/clusters/{name}/sinfo/refresh", "cluster_sinfo_refresh"),
    # what a job of a cluster finds in its environment (the submit page)
    Route("GET", "/job/environment", "job_environment", query=("cluster", "name")),
    Route("GET", "/config/sources", "config_sources_info"),
    Route("GET", "/profiles", "profiles"),
    Route("POST", "/save-profile", "save_profile", body=True),
    # Secrets
    Route("GET", "/secrets/list", "secrets_list"),
    Route("GET", "/secrets/test/{name}", "secrets_test"),
    Route("POST", "/secrets/set", "secrets_set", body=True),
    Route("DELETE", "/secrets/delete/{name}", "secrets_delete"),
    # Settings (writes answer 403 unless BujangConfig(settings_writable=True))
    Route("GET", "/settings", "settings_get"),
    # UI extensions of the plugins (Plugin.ui_extension): the list, then their files
    Route("GET", "/ui/extensions", "ui_extensions_list"),
    Route("GET", "/ui/extensions/{name}/{path:path}", "ui_extension_file"),
    Route("PUT", "/settings", "settings_update", body=True, request=True),
    Route("GET", "/settings/secrets", "settings_secrets"),
    Route("GET", "/settings/ssh", "settings_ssh", query=("file",)),
    Route("POST", "/settings/ssh/plan", "settings_ssh_plan", body=True),
    Route("POST", "/settings/ssh/install", "settings_ssh_install", body=True, request=True),
    Route("POST", "/settings/ssh/remove", "settings_ssh_remove", body=True, request=True),
    Route("POST", "/settings/ssh/test", "settings_ssh_test", body=True),
    # ssh logins: open the shared connection (ControlMaster) of a host, MFA prompts answered in the UI
    Route("GET", "/ssh/connections", "ssh_connections", query=("cluster",)),
    Route("POST", "/ssh/login", "ssh_login_start", body=True, request=True),
    Route("GET", "/ssh/login/{login_id}", "ssh_login_get"),
    Route("POST", "/ssh/login/{login_id}/answer", "ssh_login_answer", body=True, request=True),
    Route("POST", "/ssh/login/{login_id}/cancel", "ssh_login_cancel", request=True),
    # The index of the jobs (state.db) and the background sync with the clusters
    Route("GET", "/sync", "sync_status"),
    Route("POST", "/sync", "sync_now", request=True),
    # Janitor: the background tasks (running, periodic, history, stats), the sync queue, the cleanups
    Route("GET", "/janitor", "janitor_overview"),
    Route("GET", "/janitor/timeline", "janitor_timeline", query=("hours",)),
    Route("GET", "/janitor/history", "janitor_history", query=("name", "kind", "cluster", "status", "since", "limit")),
    Route("GET", "/janitor/cleanup", "janitor_cleanup"),
    Route("POST", "/janitor/archive", "janitor_archive", body=True),
    Route("POST", "/janitor/remove-stale", "janitor_remove_stale", body=True),
    Route("POST", "/janitor/prune", "janitor_prune"),
    # Organizers: the views of jobs/ (clusters/, experiments/, ...) and the jobs under each value
    Route("GET", "/organizers", "organizers_list"),
    Route("GET", "/organizers/{name}/values", "organizer_values", query=("search", "sort", "offset", "limit")),
    # Projects: registered code repositories, their jobs linked into <repo>/<folder>/ (writes: settings_writable)
    Route("GET", "/projects", "projects_list"),
    Route("POST", "/projects/sync", "projects_sync", body=True),
    Route("POST", "/projects", "projects_register", body=True, request=True),
    Route("DELETE", "/projects/{name}", "projects_remove"),
    # Update check (PyPI, once a day) and self-update (403 unless settings_writable)
    Route("GET", "/update", "update_check", query=("force",)),
    Route("POST", "/update", "update_install", request=True),
    # Pipelines
    Route("GET", "/pipeline/template/list", "pipeline_list"),
    Route("POST", "/pipeline/template/save", "pipeline_save", body=True),
    Route("GET", "/pipeline/template/load/{name:path}", "pipeline_load"),
    Route("GET", "/pipeline/runs", "pipeline_runs"),
    Route("GET", "/pipeline/runs/{run_id}", "pipeline_run_status"),
    Route("POST", "/pipeline/run/{name:path}", "pipeline_run_template", body=True),
    Route("POST", "/pipeline/run", "pipeline_run", body=True),
    # Agents (MCP server)
    Route("POST", "/agent/note", "agent_note", body=True, request=True),
    Route("GET", "/agent/activity", "agent_activity", query=("session", "since", "limit", "writes")),
    Route("GET", "/agent/sessions", "agent_sessions"),
    Route("GET", "/agent/jobs", "agent_jobs"),
    # Scheduled jobs
    Route("GET", "/scheduled/list", "scheduled_list"),
    Route("POST", "/scheduled/create", "scheduled_create", body=True),
    Route("PUT", "/scheduled/{job_id:int}", "scheduled_update", body=True),
    Route("DELETE", "/scheduled/{job_id:int}", "scheduled_delete"),
    Route("POST", "/scheduled/{job_id:int}/toggle", "scheduled_toggle"),
    Route("POST", "/scheduled/{job_id:int}/run-now", "scheduled_run_now"),
    Route("GET", "/scheduled/{job_id:int}/runs", "scheduled_runs"),
    Route("GET", "/scheduled/{job_id:int}/template-diff", "scheduled_template_diff"),
    Route("POST", "/scheduled/{job_id:int}/sync-template", "scheduled_sync_template"),
]


class Headers(dict):
    """Case insensitive header mapping"""

    def __init__(self, items=()):
        super().__init__()
        pairs = items.items() if hasattr(items, "items") else items
        for k, v in pairs:
            self[k] = v

    def __setitem__(self, key, value):
        super().__setitem__(key.lower(), value)

    def __getitem__(self, key):
        return super().__getitem__(key.lower())

    def __contains__(self, key):
        return super().__contains__(key.lower())

    def get(self, key, default=None):
        return super().get(key.lower(), default)


@dataclass
class RequestInfo:
    """What the service needs to know about a request, built by the adapters"""

    method: str
    # full path as received (prefix included) and path relative to the prefix
    path: str
    route_path: str
    query_string: str = ""
    headers: Headers = field(default_factory=Headers)
    # parsed JSON body, None when there is none or it is not JSON
    body: Any = None
    started: float = field(default_factory=time.time)

    @property
    def full_path(self) -> str:
        # werkzeug's Request.full_path
        return f"{self.path}?{self.query_string}"


@dataclass
class Reply:
    """Response of a route: JSON `data`, or the file `file` (JSON unless `media_type` says otherwise)"""

    status: int = 200
    data: Any = None
    file: str | None = None
    # the body itself, of type `media_type` (a file's content rewritten for an agent: secrets redacted)
    content: bytes | None = None
    media_type: str = "application/json"
    # extra response headers (an artifact: its Content-Security-Policy)
    headers: dict | None = None

    @property
    def is_json(self) -> bool:
        return self.media_type == "application/json"

    def json(self):
        """The data of the response (the content of `file` when it is a file)"""
        if self.file is None:
            return self.data
        if not self.is_json:
            return None
        try:
            with open(self.file) as fp:
                return json.load(fp)
        except Exception:
            return None


def parse_json_body(raw: bytes | str | None):
    """Body of a request as JSON, None when empty or invalid"""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
