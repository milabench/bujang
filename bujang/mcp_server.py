"""MCP server to submit and monitor Slurm jobs through a bujang HTTP API

The server is a client of the bujang API (it does not ssh anywhere itself), so what an agent does
goes through the same code as the UI and shows up in it: the Jobs and Pipelines pages, and the
Agent Activity page (/agent) which lists every call, the notes of the agent and the jobs it
submitted with the reason it gave.

`bujang serve` (and `bujang dev`) serve it by default on the same port as the API and the UI,
at /mcp (`--no-mcp` to turn it off); that is `mount()`, usable on any FastAPI / Starlette app:

    from bujang import mcp_server
    manager = mcp_server.mount(app)                  # /mcp on the app's own port
    # app lifespan: async with manager.run(): ...

It also runs on its own, as a client of a bujang server over HTTP:

    python -m bujang.mcp_server --url http://127.0.0.1:8765        # stdio
    python -m bujang.mcp_server --http                             # streamable HTTP on BUJANG_MCP_HOST:BUJANG_MCP_PORT

or in a thread of the process of the app serving the API (Flask app or ASGI app), on its own port:

    mcp_server.configure(name="myapp-slurm", port=5003)   # optional, before the server is created
    mcp_server.serve_in_background(app)

Every MCP connection is an agent session; the agent is named by the X-Agent-Name header, else by
the name the client gives (claude-code, ...):

    claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: bench-bot"

Environment

    BUJANG_URL              bujang server to talk to when not in process (http://127.0.0.1:8765)
    BUJANG_API_PREFIX       prefix of the API routes (/api/slurm)
    BUJANG_UI_URL           UI, for the links given to the agent (BUJANG_URL)
    BUJANG_MCP_PORT         port of the HTTP endpoint (5002), 0: not started by serve_in_background
    BUJANG_MCP_HOST         interface it listens on (127.0.0.1): anyone who reaches it can submit jobs
    BUJANG_MCP_NAME         name of the MCP server (bujang)
    BUJANG_AGENT_NAME       name shown in the activity log (agent)
    BUJANG_MCP_READONLY     1: monitoring only, no submit / cancel / rerun
    BUJANG_MCP_CLUSTERS     comma separated clusters the agent may submit to (all)
    BUJANG_MCP_CANCEL_ANY   1: the agent may cancel jobs it did not submit
    BUJANG_MCP_WAIT_MAX     longest wait_for_job(s) call in seconds (240, under the 300 s client timeout)
    BUJANG_MCP_INSTRUCTIONS what the agents are told when they connect (the `mcp_instructions` setting)
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import threading
import time
import uuid
from contextvars import ContextVar
from typing import Any, Literal
from urllib.parse import quote

from . import names
from .config import DEFAULT_MCP_INSTRUCTIONS
from .server.pipeline import set_arguments as set_script_arguments

try:
    from mcp.server.mcpserver import Context, MCPServer  # mcp >= 2
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover
    from mcp.server.fastmcp import Context
    from mcp.server.fastmcp import FastMCP as MCPServer  # mcp 1.x
    from mcp.server.fastmcp.exceptions import ToolError


def _flag(name):
    return os.environ.get(name, "") not in ("", "0", "false")


BASE_URL = os.environ.get("BUJANG_URL", "http://127.0.0.1:8765").rstrip("/")
API = os.environ.get("BUJANG_API_PREFIX", "/api/slurm").rstrip("/")
# where a person opens the pages (vite dev server: http://localhost:5173)
UI_URL = os.environ.get("BUJANG_UI_URL", BASE_URL).rstrip("/")
AGENT_NAME = os.environ.get("BUJANG_AGENT_NAME", "agent")
READONLY = _flag("BUJANG_MCP_READONLY")
CANCEL_ANY = _flag("BUJANG_MCP_CANCEL_ANY")
ALLOWED_CLUSTERS = {c.strip() for c in os.environ.get("BUJANG_MCP_CLUSTERS", "").split(",") if c.strip()}

# longest wait_for_job(s) call: Claude Code aborts a tool silent for 300 s
WAIT_MAX = int(os.environ.get("BUJANG_MCP_WAIT_MAX", "240"))

MCP_HOST = os.environ.get("BUJANG_MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.environ.get("BUJANG_MCP_PORT", "5002"))
MCP_NAME = os.environ.get("BUJANG_MCP_NAME", "bujang")
# where the endpoint is served once mount() / serve_in_background() ran (the settings page shows it)
SERVED_URL: str | None = None


def configure(
    url=None,
    api_prefix=None,
    ui_url=None,
    agent_name=None,
    readonly=None,
    clusters=None,
    cancel_any=None,
    name=None,
    host=None,
    port=None,
    wait_max=None,
    instructions=None,
):
    """Change the settings read from the environment (the environment gives the defaults).

    `instructions`: what the agents are told when they connect (None: unchanged, "": the default).
    `name` (the MCP server name) is used when the server object is created, on first use of
    `get_server()` / `mcp` / `serve_in_background()`: set it before.
    """
    global BASE_URL, API, UI_URL, AGENT_NAME, READONLY, ALLOWED_CLUSTERS, CANCEL_ANY
    global MCP_NAME, MCP_HOST, MCP_PORT, WAIT_MAX
    if name is not None and name != MCP_NAME:
        if _server is not None:
            raise RuntimeError("bujang.mcp_server: configure(name=...) must be called before the server is created")
        MCP_NAME = name
    if url is not None:
        BASE_URL = url.rstrip("/")
        if ui_url is None and not os.environ.get("BUJANG_UI_URL"):
            UI_URL = BASE_URL
    if api_prefix is not None:
        API = api_prefix.rstrip("/")
    if ui_url is not None:
        UI_URL = ui_url.rstrip("/")
    if agent_name is not None:
        AGENT_NAME = agent_name
    if readonly is not None:
        READONLY = readonly
    if clusters is not None:
        ALLOWED_CLUSTERS = set(clusters)
    if cancel_any is not None:
        CANCEL_ANY = cancel_any
    if host is not None:
        MCP_HOST = host
    if port is not None:
        MCP_PORT = int(port)
    if wait_max is not None:
        WAIT_MAX = int(wait_max)
    if instructions is not None:
        set_instructions(instructions)


# stdio: one session per server process, i.e. per agent conversation
SESSION = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"

# The app serving the API when the MCP server runs in its process: Flask test client or ASGI TestClient
_app = None
_client = None

# Who is calling the current tool: {"session", "agent"}
_caller: ContextVar[dict | None] = ContextVar("mcp_caller", default=None)
# http: mcp-session-id -> readable session id
_sessions: dict[str, str] = {}
_sessions_lock = threading.Lock()

TERMINAL_STATES = {
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "NODE_FAIL",
    "OUT_OF_MEMORY",
    "DEPENDENCY_FAILED",
    "LOST",
    "PREEMPTED",
    "BOOT_FAIL",
    "DEADLINE",
}


class AgentToolError(ToolError):
    """Its message reaches the agent (other exceptions are reported as "Error executing tool")"""


def _client_name(ctx):
    """Name the MCP client gave in its initialize request (claude-code, ...)"""
    try:
        params = ctx.session.client_params
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
        return info.name if info else None
    except Exception:
        return None


def _identify(ctx) -> dict:
    headers = {}
    try:
        headers = {k.lower(): v for k, v in (ctx.headers or {}).items()}
    except Exception:
        pass

    session = SESSION
    if sid := headers.get("mcp-session-id"):
        with _sessions_lock:
            session = _sessions.setdefault(sid, f"{time.strftime('%Y%m%d-%H%M%S')}-{sid[:6]}")

    agent = headers.get("x-agent-name") or os.environ.get("BUJANG_AGENT_NAME") or _client_name(ctx) or AGENT_NAME
    return {"session": session, "agent": agent}


def _who() -> dict:
    return _caller.get() or {"session": SESSION, "agent": AGENT_NAME}


# The MCP server object, created on first use (get_server()) so configure(name=...) can come first.
# The tools are registered on it then.
_server = None
_TOOLS: list = []

# What the agent is told when it connects; the `mcp_instructions` setting replaces it (set_instructions)
DEFAULT_INSTRUCTIONS = DEFAULT_MCP_INSTRUCTIONS
INSTRUCTIONS = os.environ.get("BUJANG_MCP_INSTRUCTIONS", "").strip() or DEFAULT_INSTRUCTIONS
# what the plugins add to the default instructions (Plugin.mcp_instructions(), set_plugins)
PLUGIN_INSTRUCTIONS: list[str] = []


def default_instructions() -> str:
    """The default instructions followed by the paragraphs of the plugins"""
    return "\n\n".join([DEFAULT_INSTRUCTIONS, *PLUGIN_INSTRUCTIONS])


def set_plugins(plugins):
    """The plugins whose `mcp_instructions()` are added to the default instructions"""
    global PLUGIN_INSTRUCTIONS
    from .plugin import mcp_paragraphs

    PLUGIN_INSTRUCTIONS = mcp_paragraphs(plugins)


def set_instructions(text: str | None):
    """Instructions sent to the agents connecting from now on (None or blank: the default ones, with
    the plugins' paragraphs).

    Clients read them when a session starts: the sessions already open keep the old ones.
    """
    global INSTRUCTIONS
    INSTRUCTIONS = text.strip() if text and text.strip() else default_instructions()
    if _server is not None:
        # read at each session's initialize (mcp >= 2: _lowlevel_server, mcp 1.x: _mcp_server)
        low = getattr(_server, "_lowlevel_server", None) or getattr(_server, "_mcp_server", None)
        if low is not None:
            low.instructions = INSTRUCTIONS
    return INSTRUCTIONS


def get_server():
    """The MCP server (created with the configured name on first call, with every tool)"""
    global _server
    if _server is None:
        server = MCPServer(MCP_NAME, instructions=INSTRUCTIONS)
        for fn in _TOOLS:
            _register(server, fn)
        _server = server
    return _server


def _register(server, fn):
    # the tools return compact JSON text: no structuredContent copy, no output schema
    try:
        server.tool(structured_output=False)(fn)
    except TypeError:  # pragma: no cover, mcp < 1.10
        server.tool()(fn)


def _encode(result) -> str:
    """What the agent reads: compact JSON (the mcp default is indent=2, one content block per list item)"""
    if isinstance(result, str):
        return result
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str)


def __getattr__(name):
    # `bujang.mcp_server.mcp`: the server, created on first access
    if name == "mcp":
        return get_server()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def tool(fn):
    """mcp.tool() that knows who calls: the MCP Context is injected and kept in _caller

    The function itself is returned unchanged (Python callers and tools calling tools get its
    Python values, and the identity of the caller is kept); the MCP server gets a wrapper that
    sends the result as compact JSON text.
    """
    # annotations are strings (from __future__), the synthetic signature needs the real types
    sig = inspect.signature(fn, eval_str=True)
    # async tools can take the context themselves (progress notifications)
    wants_ctx = "ctx" in sig.parameters

    def _enter(kwargs):
        ctx = kwargs.get("ctx") if wants_ctx else kwargs.pop("ctx", None)
        return _caller.set(_identify(ctx)) if ctx is not None else None

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            token = _enter(kwargs)
            try:
                return _encode(await fn(*args, **kwargs))
            finally:
                if token is not None:
                    _caller.reset(token)
    else:

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            token = _enter(kwargs)
            try:
                return _encode(fn(*args, **kwargs))
            finally:
                if token is not None:
                    _caller.reset(token)

    params = list(sig.parameters.values())
    if not wants_ctx:
        params.append(inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context))
    sig = sig.replace(parameters=params, return_annotation=str)
    wrapper.__signature__ = sig
    wrapper.__annotations__ = {
        **{name: p.annotation for name, p in sig.parameters.items()},
        "return": str,
        "ctx": Context,
    }
    _TOOLS.append(wrapper)
    if _server is not None:
        _register(_server, wrapper)
    return fn


class _Response:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self.data = data


def _send(method, path, headers, json_body, timeout):
    path = f"{API}{path}"
    if _app is not None and hasattr(_app, "test_client"):
        # in process (Flask): same route handling, agent logging included, without knowing our own port
        with _app.test_client() as client:
            response = client.open(path, method=method, headers=headers, json=json_body)
            data = response.get_json(silent=True)
            return _Response(response.status_code, data if data is not None else response.get_data(as_text=True))

    if _client is not None:
        # in process (ASGI)
        response = _client.request(method, path, headers=headers, json=json_body)
    else:
        # httpx comes with mcp: `bujang wait` and the standalone process need no extra
        import httpx

        try:
            response = httpx.request(method, f"{BASE_URL}{path}", headers=headers, json=json_body, timeout=timeout)
        except httpx.HTTPError as exc:
            raise AgentToolError(f"bujang unreachable at {BASE_URL}: {exc}") from exc
    try:
        return _Response(response.status_code, response.json())
    except ValueError:
        return _Response(response.status_code, response.text)


def _call(method, path, tool, reason=None, json_body=None, timeout=330):
    who = _who()
    headers = {
        "X-Agent-Session": who["session"],
        "X-Agent-Name": quote(who["agent"]),
        "X-Agent-Tool": tool,
    }
    if reason:
        headers["X-Agent-Reason"] = quote(reason)

    response = _send(method, path, headers, json_body if method != "GET" else None, timeout)
    data = response.data

    if response.status_code >= 400 or (isinstance(data, dict) and data.get("error")):
        error = data.get("error") if isinstance(data, dict) else data
        raise AgentToolError(f"{method} {path} failed ({response.status_code}): {str(error)[:2000]}")
    return data


def _get(path, tool, **kw):
    return _call("GET", path, tool, **kw)


def _post(path, tool, reason, body=None, **kw):
    return _call("POST", path, tool, reason=reason, json_body=body or {}, **kw)


def _require_write(reason):
    if READONLY:
        raise AgentToolError("This MCP server is read-only (BUJANG_MCP_READONLY)")
    if not reason or len(reason.strip()) < 10:
        raise AgentToolError("Give a `reason`: one or two sentences on why, a person reads it in the UI")


def _require_cluster(cluster):
    if ALLOWED_CLUSTERS and cluster not in ALLOWED_CLUSTERS:
        raise AgentToolError(f"Cluster {cluster} is not allowed, allowed: {sorted(ALLOWED_CLUSTERS)}")


def _job_ui(jr_job_id, job_id):
    return f"{UI_URL}/jobrunner/{job_id or 0}/{jr_job_id}"


#
# Discovery
#


@tool
def list_clusters() -> list[dict]:
    """Clusters bujang can submit to, with whether this agent may use them.

    `internet`: whether the compute nodes reach the internet. When false, a job cannot download
    (pip install, datasets, git clone): run that part first as an ssh step on the `datamover`
    profile of the cluster (a pipeline step), then the compute job that needs no internet.
    """
    clusters = _get("/clusters", "list_clusters")
    for c in clusters:
        c["allowed"] = not ALLOWED_CLUSTERS or c["name"] in ALLOWED_CLUSTERS
    return clusters


@tool
def cluster_status(cluster: str) -> dict:
    """Whether the Slurm controller of `cluster` answers (sinfo over ssh)"""
    return _get(f"/status?cluster={quote(cluster)}", "cluster_status")


@tool
def list_projects() -> list[dict]:
    """Code repositories registered as bujang projects: `name`, `path` (the repository on this machine),
    `target` (the bujang folder inside it), `jobs_dir` (where its jobs are linked), `jobs` (how many), and
    its own `templates`, `pipelines` and `profiles`.

    When your working directory is inside one of these paths, pass `project=<name>` to submit_job and
    run_pipeline: the job folders (logs, output/) then show in the repository, under `jobs_dir`.
    The project keeps its scripts, pipelines and profiles in `target` (scripts/<cluster>/*.sh,
    scripts/common/, pipeline/*.json next to the scripts, profiles.yaml, clusters.yaml): they are named
    "<project>:<name>" ("myrepo:train.sh", "myrepo:sweep", "myrepo:a100"), and using one tags the job
    with the project. Edit them as files of the repository, or with save_template / save_pipeline /
    save_profile(project=...). In a pipeline of the project a bare name finds the project's first.
    A person registers a repository on the Projects page of bujang.
    """
    data = _get("/projects", "list_projects")
    keys = ("name", "path", "target", "jobs_dir", "exists", "jobs", "templates", "pipelines", "profiles")
    return [{k: p.get(k) for k in keys} for p in data.get("projects", [])]


def _check(check, *args, **kwargs):
    """A check of bujang.names, its refusal as an error the agent reads"""
    try:
        return check(*args, **kwargs)
    except names.InvalidName as e:
        raise AgentToolError(str(e)) from None


def _scoped(name: str, project: str | None) -> str:
    """<project>:<name> when a project is given and the name has none"""
    return f"{project}:{name}" if project and ":" not in name else name


@tool
def list_profiles(cluster: str | None = None) -> dict:
    """Preconfigured slurm requests (node type, GPUs, time) usable as `profile` in submit_job.

    Give `cluster`: every cluster's list is long. Returns {cluster: {node: {"about": ..., "profiles":
    {name: "sbatch args"}}}}; "ssh: <hosts>" marks a profile for the ssh steps of a pipeline.
    """
    return _group_profiles(_profiles(cluster, "list_profiles"))


def _profiles(cluster=None, tool="list_profiles") -> list[dict]:
    profiles = _get("/profiles", tool)
    if cluster:
        profiles = [p for p in profiles if p.get("cluster") == cluster]
    return profiles


def _group_profiles(profiles) -> dict:
    """The profiles by cluster and node, the description said once per node when it is shared"""
    groups: dict = {}
    for p in profiles:
        groups.setdefault(p.get("cluster") or "?", {}).setdefault(p.get("node") or "-", []).append(p)
    out: dict = {}
    for cluster, nodes in groups.items():
        for node, items in nodes.items():
            about = {p.get("description") or "" for p in items}
            shared = about.pop() if len(about) == 1 else None
            entry = {"about": shared} if shared and shared != node else {}
            entry["profiles"] = {}
            for p in items:
                if p.get("executor", "slurm") == "ssh":
                    value = "ssh: " + " ".join(p.get("hosts") or [])
                else:
                    value = " ".join(p.get("sbatch_args") or [])
                if shared is None and p.get("description"):
                    value += f"  # {p['description']}"
                entry["profiles"][p.get("name")] = value
            out.setdefault(cluster, {})[node] = entry
    return out


@tool
def list_secrets() -> list[str]:
    """Names of the secrets a script may use as `{{ secrets.NAME }}` (replaced when the job is submitted).

    You get the names only, never the values: everything bujang returns to you (logs, scripts, data) has
    the values replaced by `{{ secrets.NAME }}`, and a name not in this list does not resolve."""
    return _get("/secrets/list", "list_secrets")


@tool
def list_templates() -> Any:
    """Slurm script templates (slurm/<cluster>/*.sh), usable as `template` in submit_job"""
    return _get("/templates", "list_templates")


@tool
def get_template(name: str) -> dict:
    """Content of a script template, `name` as given by list_templates"""
    return _get(f"/templates/{quote(name)}", "get_template")


@tool
def list_pipelines() -> Any:
    """Pipeline definitions (slurm/<cluster>/pipeline/*.json): several jobs with dependencies"""
    return _get("/pipeline/template/list", "list_pipelines")


@tool
def get_pipeline(name: str) -> dict:
    """Definition of a pipeline"""
    return _get(f"/pipeline/template/load/{quote(name)}", "get_pipeline")


#
# Authoring: the saved scripts, pipelines and profiles (the person's own, listed in the UI)
#


def _exists(found: bool, kind: str, name: str, overwrite: bool):
    if found and not overwrite:
        raise AgentToolError(
            f"{kind} {name} already exists: pick another name, or pass overwrite=True to replace it "
            "(a saved copy hides a built-in or plugin one of the same name)"
        )


def _template_exists(name: str) -> bool:
    try:
        _get(f"/templates/{quote(name)}", "save_template")
        return True
    except AgentToolError:
        return False


@tool
def save_template(name: str, content: str, reason: str, overwrite: bool = False, project: str | None = None) -> dict:
    """Save a script template, usable as `template` in submit_job and in pipelines.

    `name`: a file name ending in .sh ("train.sh"), or "<cluster>/train.sh" for a cluster's folder
    (default: the default cluster). `content`: the sbatch script; its arguments are the `export NAME=value`
    lines, the placeholders are checked. Refuses to replace an existing template unless `overwrite`.
    `project`: save it in that project's folder (list_projects), named "<project>:<name>".
    """
    _require_write(reason)
    if project is not None:
        _check(names.check_name, project, "project")
    name = _scoped(name, project)
    _check(names.check_ref, name, "`name`", (".sh", ".sbatch", ".bash"))
    _exists(_template_exists(name), "Template", name, overwrite)
    return _post("/save-template", "save_template", reason, {"name": name, "content": content})


@tool
def save_pipeline(
    name: str,
    definition: dict,
    reason: str,
    description: str = "",
    overwrite: bool = False,
    project: str | None = None,
) -> dict:
    """Save a pipeline, runnable with run_pipeline(name=...).

    `definition`: the root node, as in the `definition` of get_pipeline (a sequential / parallel group of
    jobs). `name`: a file name ("mnist_sweep": letters, digits, . _ - ...), no "/" and no .json; the steps
    say which cluster they run on. Refuses to replace an existing pipeline
    unless `overwrite`. `project`: save it in that project's folder, named "<project>:<name>"; its steps
    can then use the project's scripts and profiles by their bare names.
    """
    _require_write(reason)
    if project is not None:
        _check(names.check_name, project, "project")
    name = _scoped(name, project)
    _check(names.check_pipeline_name, name, "`name`")
    _check(names.check_pipeline, definition)
    try:
        _get(f"/pipeline/template/load/{quote(name)}", "save_pipeline")
        found = True
    except AgentToolError:
        found = False
    _exists(found, "Pipeline", name, overwrite)
    clusters = {step.get("cluster") for step in _pipeline_steps(definition) if step.get("cluster")}
    for c in clusters:
        _require_cluster(c)
    # the file the UI saves: the route takes the folder from the name ("<cluster>/" or the default cluster)
    body = {"name": name, "type": "pipeline", "description": description, "definition": definition}
    _post("/pipeline/template/save", "save_pipeline", reason, body)
    return {"status": "ok", "name": name}


@tool
def save_profile(
    name: str,
    sbatch_args: list[str],
    reason: str,
    cluster: str | None = None,
    overwrite: bool = False,
    project: str | None = None,
) -> dict:
    """Save a profile: sbatch arguments usable as `profile` in submit_job and in pipelines.

    `sbatch_args`: ["--gres=gpu:1", "--time=2:00:00", ...] (--dependency is dropped). `cluster`: the
    cluster it belongs to (default: the default cluster). Refuses to replace an existing profile unless
    `overwrite`. `project`: save it in the profiles.yaml of that project, named "<project>:<name>".
    """
    _require_write(reason)
    if project is not None:
        _check(names.check_name, project, "project")
    _check(names.check_name, name if project or ":" not in name else name.partition(":")[2], "`name`")
    _check(names.check_sbatch_args, sbatch_args)
    name = _scoped(name, project)
    if cluster:
        _require_cluster(cluster)
    found = any(p.get("name") == name for p in _get("/profiles", "save_profile"))
    _exists(found, "Profile", name, overwrite)
    body = {"name": name, "sbatch_args": list(sbatch_args)}
    if cluster:
        body["cluster"] = cluster
    return _post("/save-profile", "save_profile", reason, body)


#
# Actions
#


@tool
def submit_job(
    cluster: str,
    reason: str,
    template: str | None = None,
    script: str | None = None,
    profile: str | None = None,
    sbatch_args: list[str] | None = None,
    job_name: str | None = None,
    env: dict[str, str] | None = None,
    experiment: str | None = None,
    label: str | None = None,
    paths: list[str] | None = None,
    project: str | None = None,
) -> dict:
    """Submit one sbatch job.

    The script is `script`, or the content of `template` (see list_templates). The resources are
    the sbatch arguments of `profile` (see list_profiles), plus `sbatch_args` (["--time=2:00:00"]),
    which win over the profile's. `env` sets the script's arguments: a name the script declares as
    `export NAME=value` is set in place (its default replaced), anything else is exported at the top.
    `reason`: why this job, shown in the UI next to it.
    `experiment`: a name grouping related jobs and pipeline runs (the same for every job of one
    investigation); they are listed together in the local cache, experiments/<experiment>/.
    `project`: a registered project (list_projects), the code repository you work in: the job folder is
    linked into that repository.
    `label`: what the job is, shown in the job list in place of its id (the id comes from the job name)
    ("train lr={LR} bs={BATCH_SIZE}": `{NAME}` is the value of the script argument / env NAME). Without
    it, the script's `export BUJANG_JOB_LABEL=...` line, if any.
    `paths`: absolute paths of files or folders on this machine, attached to the job: the script finds
    them in $BUJANG_INPUT_DIR (a file by its name, a folder with its tree, hidden files left out). Read
    by the bujang server, they cost no tokens; at most `attachment_max_mb` in all (100 MB).
    """
    _require_write(reason)
    _require_cluster(cluster)
    files = _read_paths(paths) if paths else None

    if (template is None) == (script is None):
        raise AgentToolError("Give exactly one of `template` or `script`")
    if script is None:
        script = get_template(template)["content"]

    args = []
    if profile:
        found = [p for p in _profiles(cluster, "submit_job") if p["name"] == profile]
        if not found:
            raise AgentToolError(f"No profile {profile} on {cluster}, see list_profiles")
        if found[0].get("executor", "slurm") != "slurm":
            raise AgentToolError(f"Profile {profile} is not a slurm profile, use a pipeline for ssh steps")
        args = list(found[0]["sbatch_args"])

    if sbatch_args:
        overridden = {a.split("=", 1)[0] for a in sbatch_args if a.startswith("--")}
        args = [a for a in args if a.split("=", 1)[0] not in overridden] + list(sbatch_args)

    if not args:
        raise AgentToolError("Give a `profile` or `sbatch_args`, the job needs resources")

    if env:
        _check(names.check_env, env)
        # A script's arguments ARE its `export NAME=value` lines, so a plain export above them is
        # overwritten by the default and the override vanishes without a warning -- a job that runs
        # happily and is not the one that was asked for. Set the arguments in place first; only what
        # the script does not declare is exported at the top.
        script, rest = set_script_arguments(script, env)
        if rest:
            exports = "\n".join(f"export {k}={json.dumps(str(v))}" for k, v in rest.items())
            lines = script.split("\n")
            # after the shebang and the #SBATCH lines
            at = 0
            while at < len(lines) and (lines[at].startswith("#!") or lines[at].startswith("#SBATCH")):
                at += 1
            script = "\n".join(lines[:at] + [exports] + lines[at:])

    _check(names.check_job_name, job_name, "`job_name`")
    _check(names.check_line, label, "`label`")
    _check(names.check_sbatch_args, args)
    body = {"cluster": cluster, "script": script, "sbatch_args": args}
    if template:
        body["template"] = template
    if job_name:
        body["job_name"] = job_name
    if experiment:
        body["experiment"] = experiment
    if project:
        body["project"] = project
    if label:
        body["label"] = label
    if files:
        body["files"] = files

    result = _post("/submit", "submit_job", reason, body)
    if files:
        return _submitted(result, attached=len(files))
    return _submitted(result)


def _attachment_limit() -> float:
    """Bytes the API accepts in all (attachment_max_mb of the app in process, else the default)"""
    bujang = getattr(getattr(_app, "state", None), "bujang", None)
    mb = bujang.config.attachment_max_mb if bujang is not None else 100
    return float(mb or 0) * 1024 * 1024


def _read_paths(paths: list[str]) -> list[dict]:
    """The `files` of /submit for local files and folders: [{"name", "content" (base64)}].

    A file is attached by its name, a folder as <folder name>/<its tree>; hidden files and folders
    (.git, .venv, ...) and __pycache__ are left out. The sizes are checked before anything is read.
    """
    import base64

    found: list[tuple[str, str]] = []
    for raw in paths:
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            raise AgentToolError(
                f"`paths`: {raw} is not absolute (the bujang server does not run in your working directory)"
            )
        path = os.path.normpath(path)
        if os.path.isfile(path):
            found.append((os.path.basename(path), path))
        elif os.path.isdir(path):
            base = os.path.basename(path)
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
                for name in sorted(files):
                    if name.startswith("."):
                        continue
                    full = os.path.join(root, name)
                    if os.path.isfile(full):
                        found.append((f"{base}/{os.path.relpath(full, path).replace(os.sep, '/')}", full))
        else:
            raise AgentToolError(f"`paths`: {raw} is not a file or a folder")

    if not found:
        raise AgentToolError("`paths`: no file to attach (empty folders, or only hidden files)")
    seen: dict[str, str] = {}
    for name, full in found:
        if name in seen:
            raise AgentToolError(f"`paths`: {seen[name]} and {full} would both be input/{name}")
        seen[name] = full

    limit = _attachment_limit()
    total = sum(os.path.getsize(full) for _, full in found)
    if limit and total > limit:
        raise AgentToolError(
            f"`paths`: {total / 1024 / 1024:.1f} MB to attach, more than the {limit / 1024 / 1024:g} MB allowed "
            "(attachment_max_mb): put big inputs on the cluster instead"
        )

    files = []
    for name, full in found:
        try:
            with open(full, "rb") as fp:
                content = fp.read()
        except OSError as exc:
            raise AgentToolError(f"`paths`: cannot read {full}: {exc}") from None
        files.append({"name": name, "content": base64.b64encode(content).decode("ascii")})
    return files


def _submitted(result, **extra) -> dict:
    """The ids of a submitted job and its page (the API's success flag and sbatch output left out)"""
    return {
        "jr_job_id": result.get("jr_job_id"),
        "job_id": result.get("job_id"),
        **extra,
        "ui": _job_ui(result.get("jr_job_id"), result.get("job_id")),
    }


@tool
def rerun_job(jr_job_id: str, reason: str) -> dict:
    """Submit a previous job again: same script and sbatch arguments, on the same cluster"""
    _require_write(reason)
    cluster = _get(f"/jobs/{quote(jr_job_id)}/cluster", "rerun_job")["cluster"]
    _require_cluster(cluster)
    result = _get(f"/rerun/{quote(jr_job_id)}", "rerun_job", reason=reason)
    return _submitted(result, cluster=cluster)


@tool
def cancel_job(job_id: str, reason: str, cluster: str | None = None) -> dict:
    """scancel a slurm job (slurm job id). Only jobs submitted by an agent, unless allowed otherwise"""
    _require_write(reason)

    if not CANCEL_ANY:
        mine = {j["job_id"] for j in _get("/agent/jobs", "cancel_job") if j.get("job_id")}
        if str(job_id) not in mine:
            raise AgentToolError(
                f"Job {job_id} was not submitted by an agent; ask the person to cancel it "
                "(or run the server with BUJANG_MCP_CANCEL_ANY=1)"
            )

    path = f"/cancel/{quote(str(job_id))}"
    if cluster:
        path += f"?cluster={quote(cluster)}"
    _post(path, "cancel_job", reason)
    return {"cancelled": str(job_id)}


@tool
def release_job(job_id: str, reason: str, cluster: str | None = None) -> dict:
    """scontrol release a held slurm job (slurm job id), e.g. a pipeline step submitted with --hold"""
    _require_write(reason)
    path = f"/release/{quote(str(job_id))}"
    if cluster:
        path += f"?cluster={quote(cluster)}"
    _post(path, "release_job", reason)
    return {"released": str(job_id)}


@tool
def set_job_priority(
    job_id: str, reason: str, priority: int | None = None, nice: int | None = None, cluster: str | None = None
) -> dict:
    """Change the priority of a pending slurm job (slurm job id): scontrol update Priority= / Nice=.
    Pending jobs start highest priority first (priority - nice). On a real cluster only a slurm operator
    may set Priority or a negative nice; local (fake slurm) clusters take both."""
    _require_write(reason)
    if priority is None and nice is None:
        raise AgentToolError("Give priority and/or nice")
    path = f"/priority/{quote(str(job_id))}"
    if cluster:
        path += f"?cluster={quote(cluster)}"
    _post(path, "set_job_priority", reason, body={"priority": priority, "nice": nice})
    return {"job_id": str(job_id), "priority": priority, "nice": nice}


@tool
def run_pipeline(
    reason: str,
    name: str | None = None,
    definition: dict | None = None,
    experiment: str | None = None,
    project: str | None = None,
) -> dict:
    """Start a pipeline: a saved one (`name`, see list_pipelines) or a `definition`.

    Returns a run id right away, the jobs are submitted in the background: follow with pipeline_status.
    `experiment`: a name grouping related jobs and runs (see submit_job), given to every job of the run.
    `project`: a registered project (list_projects, see submit_job): the run folder is linked into its repository.
    A node of the definition can have a `label` ("train lr={LR}", see submit_job): on a job it names that
    job, on a parallel / sequential group it names every job under it (resolved with each job's env).
    """
    _require_write(reason)
    if (name is None) == (definition is None):
        raise AgentToolError("Give exactly one of `name` or `definition`")
    if definition is None:
        _check(names.check_ref, name, "`name`")
        definition = get_pipeline(name)
    _check(names.check_pipeline, definition)

    clusters = {step.get("cluster") for step in _pipeline_steps(definition) if step.get("cluster")}
    for c in clusters:
        _require_cluster(c)

    body = {"definition": definition, "context": {}}
    if experiment:
        body["experiment"] = experiment
    if project:
        body["project"] = project
    result = _post("/pipeline/run", "run_pipeline", reason, body)
    return {"run_id": result.get("run_id"), "name": result.get("name")}


def _pipeline_steps(node):
    if not isinstance(node, dict):
        return []
    if node.get("type") == "job":
        return [node]
    return [job for child in node.get("jobs", []) for job in _pipeline_steps(child)]


@tool
def log_note(
    message: str,
    level: Literal["plan", "progress", "finding", "question", "warning"] = "progress",
    jobs: list[str] | None = None,
) -> dict:
    """Write to the activity log the person watches: your plan, progress, findings, or a question.

    `jobs`: jr_job_ids or run ids the note is about.
    """
    return _post("/agent/note", "log_note", None, {"message": message, "level": level, "jobs": jobs or []})


#
# Monitoring
#


@tool
def list_queue(cluster: str | None = None) -> list[dict]:
    """Pending and running jobs in squeue (of `cluster`, or of every cluster in use)"""
    path = "/jobs" + (f"?cluster={quote(cluster)}" if cluster else "")
    jobs = _get(path, "list_queue")
    out = []
    for j in jobs:
        state = j.get("job_state")
        out.append(
            {
                "job_id": j.get("job_id"),
                "jr_job_id": j.get("jr_job_id"),
                "cluster": j.get("cluster"),
                "name": j.get("name"),
                "state": state[0] if isinstance(state, list) and state else state,
                "reason": j.get("state_reason"),
                "partition": j.get("partition"),
                "nodes": j.get("nodes"),
                "agent": (j.get("agent") or {}).get("agent"),
            }
        )
    return out


@tool
def list_recent_jobs(limit: int = 20, agent_only: bool = False) -> list[dict]:
    """Jobs whose output bujang has, most recent first. `agent_only`: only the agent submitted ones"""
    jobs = _get(f"/jobs/persited/{max(1, min(limit * 5 if agent_only else limit, 500))}", "list_recent_jobs")
    out = []
    for j in jobs:
        if agent_only and not j.get("agent"):
            continue
        info = j.get("info") or {}
        acc = j.get("acc") if isinstance(j.get("acc"), dict) else {}
        state = (acc.get("state") or {}).get("current") or info.get("job_state") or [None]
        out.append(
            {
                "jr_job_id": j.get("name"),
                "label": j.get("label"),
                "job_id": info.get("job_id") or acc.get("job_id"),
                "cluster": j.get("cluster"),
                "state": state[0] if isinstance(state, list) else state,
                "agent": (j.get("agent") or {}).get("agent"),
                "reason": (j.get("agent") or {}).get("reason"),
                "last_modified": j.get("last_modified"),
            }
        )
    return out[:limit]


def _where(jr_job_id, tool):
    """Cluster and executor of a job (they do not change: asked once per wait)"""
    return _get(f"/jobs/{quote(jr_job_id)}/cluster", tool)


def _state(jr_job_id, where, tool):
    jr = quote(jr_job_id)
    # ssh step of a pipeline: no slurm job id, its runner writes its state
    if where.get("executor") == "ssh":
        return _get(f"/jobs/{jr}/ssh/status", tool).get("state")
    return _get(f"/jobs/{jr}/status/0", tool).get("status")


def _status(jr_job_id, tool):
    where = _where(jr_job_id, tool)
    state = _state(jr_job_id, where, tool)
    out = {
        "jr_job_id": jr_job_id,
        "cluster": where["cluster"],
        "executor": "ssh" if where.get("executor") == "ssh" else "slurm",
        "state": state,
        "terminal": state in TERMINAL_STATES,
    }
    if out["executor"] == "slurm":
        script = _get(f"/jobs/{quote(jr_job_id)}/script", tool)
        out["job_name"] = script.get("job_name")
        out["sbatch_args"] = script.get("sbatch_args")
    return out


@tool
def job_status(jr_job_id: str) -> dict:
    """State of a job (PENDING, RUNNING, COMPLETED, FAILED, ...) from its jr_job_id"""
    return _status(jr_job_id, "job_status")


# most jobs one wait watches
WAIT_JOBS_MAX = 50


def _wait_ids(jr_job_ids) -> list[str]:
    if isinstance(jr_job_ids, str):
        jr_job_ids = [jr_job_ids]
    ids = list(dict.fromkeys(i.strip() for i in jr_job_ids or () if i and i.strip()))
    if not ids:
        raise AgentToolError("Give at least one jr_job_id")
    if len(ids) > WAIT_JOBS_MAX:
        raise AgentToolError(f"At most {WAIT_JOBS_MAX} jobs per wait")
    return ids


def _poll(ids, places, tool) -> dict:
    """State of each job; `places` keeps their cluster / executor between polls"""
    states = {}
    for jr in ids:
        if jr not in places:
            places[jr] = _where(jr, tool)
        states[jr] = _state(jr, places[jr], tool) or None
    return states


def _waited(states, until, start) -> dict:
    done = [jr for jr, state in states.items() if state in TERMINAL_STATES]
    met = bool(done) if until == "any" else len(done) == len(states)
    return {"states": states, "done": done, "timed_out": not met, "waited_s": int(time.time() - start)}


def wait_command(jr_job_ids, until="any") -> str:
    """The `bujang wait` command line waiting for the same jobs, to run in the background"""
    return " ".join(["bujang wait", *jr_job_ids, *(["--all"] if until == "all" else []), "--url", BASE_URL])


async def _wait(ids, until, timeout_s, poll_s, ctx, tool) -> dict:
    import anyio

    timeout_s = max(30, min(timeout_s, WAIT_MAX))
    poll_s = max(10, poll_s)
    places: dict = {}
    start = time.time()
    deadline = start + timeout_s
    while True:
        # the API calls block (ssh, rsync): off the event loop, other agents keep going
        states = await anyio.to_thread.run_sync(_poll, ids, places, tool)
        result = _waited(states, until, start)
        if not result["timed_out"] or time.time() >= deadline:
            return result

        if ctx is not None:
            # keeps the client from giving up on a silent tool, when it asked for progress
            try:
                running = ", ".join(f"{jr}: {s}" for jr, s in states.items())
                await ctx.report_progress(time.time() - start, timeout_s, running[:200])
            except Exception:
                pass
        await anyio.sleep(min(poll_s, max(1, deadline - time.time())))


def wait_jobs(jr_job_ids, until="any", timeout_s=None, poll_s=60, on_poll=None) -> dict:
    """Blocking wait for the jobs, without time cap (`bujang wait`); `on_poll(states)` after each poll"""
    ids = _wait_ids(jr_job_ids)
    poll_s = max(10, poll_s)
    places: dict = {}
    start = time.time()
    while True:
        states = _poll(ids, places, "bujang_wait")
        if on_poll is not None:
            on_poll(states)
        result = _waited(states, until, start)
        if not result["timed_out"] or (timeout_s is not None and time.time() - start >= timeout_s):
            return result
        remaining = poll_s if timeout_s is None else min(poll_s, max(1, start + timeout_s - time.time()))
        time.sleep(remaining)


@tool
async def wait_for_jobs(
    jr_job_ids: list[str],
    until: Literal["any", "all"] = "any",
    timeout_s: int = 240,
    poll_s: int = 30,
    ctx: Context | None = None,
) -> dict:
    """Wait until any (or all) of the jobs reach a terminal state, at most `timeout_s` per call (capped, 240 s).

    Returns {states: {jr_job_id: state}, done: [the finished ones], timed_out, waited_s}. With
    until="any", call it again with the jobs not in `done`.

    Jobs of tens of minutes or more: do not chain calls, run the `background` command it returns
    (`bujang wait <ids> --url ...`) as a background shell task and end your turn; it exits, and you
    are called back, when a job finishes.
    """
    ids = _wait_ids(jr_job_ids)
    result = await _wait(ids, until, timeout_s, poll_s, ctx, "wait_for_jobs")
    if result["timed_out"]:
        result["background"] = wait_command(ids, until)
    return result


@tool
async def wait_for_job(jr_job_id: str, timeout_s: int = 240, poll_s: int = 30, ctx: Context | None = None) -> dict:
    """Wait until the job reaches a terminal state, at most `timeout_s` per call (capped, default 240 s).

    Returns {state, timed_out, waited_s}; `timed_out: true` means it is still going. For several jobs,
    or a long one, see wait_for_jobs.
    """
    result = await _wait([jr_job_id], "any", timeout_s, poll_s, ctx, "wait_for_job")
    # the job's settings are in job_status: a wait answers only what changes between calls
    out = {"state": result["states"][jr_job_id], "timed_out": result["timed_out"], "waited_s": result["waited_s"]}
    if result["timed_out"]:
        out["background"] = wait_command([jr_job_id])
    return out


# grep reads the whole log up to this size, the end of it past that
GREP_MAX_BYTES = 64_000_000
# a matching line is cut past this
GREP_LINE_MAX = 1000


@tool
def job_logs(
    jr_job_id: str,
    stream: Literal["stdout", "stderr"] = "stdout",
    tail_lines: int = 50,
    offset: int | None = None,
    max_bytes: int = 8000,
    grep: str | None = None,
    from_start: bool = False,
) -> dict:
    """Output of a job, synced from the cluster.

    By default the last `tail_lines` lines (within `max_bytes`). Give `offset` to read `max_bytes`
    from there instead (the response has the total `size` and the `end` of the range, to page
    through a long log).

    `grep`: a regular expression ("error|Traceback|nan"), searched in the whole log (in the
    `max_bytes` from `offset` when given): `matches` is how many lines match, `data` the last
    `tail_lines` of them (the first ones with `from_start`), as "<line number>: <line>", counted
    from the start of the log (of the part searched: `searched_from`, a log over 64 MB).
    """
    import re

    jr = quote(jr_job_id)
    max_bytes = max(1000, min(max_bytes, 200_000))
    tail_lines = max(1, tail_lines)
    pattern = None
    if grep:
        try:
            pattern = re.compile(grep)
        except re.error as exc:
            raise AgentToolError(f"`grep` is not a regular expression: {exc}") from None
    # an empty range syncs the job folder and gives the size
    head = _get(f"/jobs/{jr}/{stream}/0/0", "job_logs")
    size = head.get("size", 0)
    out = {"size": size}

    if pattern is not None and offset is None:
        # only the matches are sent back: the whole log, or its end when it is huge
        start = max(0, size - GREP_MAX_BYTES)
        data = _get(f"/jobs/{jr}/{stream}/{start}/{size}", "job_logs").get("data", "") if size else ""
        if start:
            out["searched_from"] = start
    else:
        start = max(0, size - max_bytes) if offset is None else max(0, offset)
        end = min(size, start + max_bytes)
        data = _get(f"/jobs/{jr}/{stream}/{start}/{end}", "job_logs").get("data", "") if end > start else ""
        if offset is not None:
            out["end"] = end

    lines = data.splitlines()
    first = 1
    if offset is None and start > 0 and lines:
        lines = lines[1:]  # first line is cut
        first = 2
    if pattern is not None:
        matches = [f"{first + i}: {line[:GREP_LINE_MAX]}" for i, line in enumerate(lines) if pattern.search(line)]
        out["matches"] = len(matches)
        data = "\n".join(matches[:tail_lines] if from_start else matches[-tail_lines:])
    elif offset is None:
        data = "\n".join(lines[-tail_lines:])
    # the log is from the last sync: said only when it is not fresh
    if head.get("status") not in (None, "rsynced"):
        out["sync"] = head.get("status")
    out["data"] = data
    return out


def _data_files(data) -> list[dict]:
    """The data files of GET /jobs/<id>/data, their events (role, count) and field names"""
    return [
        {
            "path": f["path"],
            "events": [
                {
                    "event": e["event"],
                    "role": e.get("role"),
                    "count": e["count"],
                    "fields": [x["name"] for x in e["fields"]],
                }
                for e in f.get("events") or []
            ],
        }
        for f in data.get("files") or []
    ]


@tool
def get_overview_layout(jr_job_id: str) -> dict:
    """The layout of the Overview tab of a job (its log view and charts) and where it comes from.

    `source.kind`: experiment / script (saved with save_overview_layout), file (a layouts/<script>.yaml),
    plugin, setting or default. `blocks`: the charts of the built-in layout, ready to use as panels.
    `keys`: the experiment and script a layout can be saved for. `data`: the data files of the job,
    their events (with their role: metric, log, other) and field names, to write chart panels.
    """
    jr = quote(jr_job_id)
    found = _get(f"/jobs/{jr}/overview/layout", "get_overview_layout")
    found.pop("layouts", None)  # what the page can switch to
    found["data"] = _data_files(_get(f"/jobs/{jr}/data", "get_overview_layout"))
    return found


@tool
def get_collection_overview_layout(organizer: Literal["experiments", "groups", "projects"], value: str) -> dict:
    """The layout of the Overview of an experiment, a group or a project: its jobs compared (the page's
    Overview tab). Its charts read the data of every job, each row with `_job` (the job id), `_label` and
    `args` (the script arguments: color a chart by "_job" or "args.LR"); a "compare" panel is a table of
    the jobs. `data`: the data files of the jobs (paths "<job id>/<file>"), their events and fields.
    Save one with save_overview_layout(scope=organizer, key=value); a project's goes in its repository.
    """
    base = f"/collections/{quote(organizer)}/{quote(value, safe='')}"
    found = _get(f"{base}/overview/layout", "get_collection_overview_layout")
    found.pop("layouts", None)
    found["data"] = _data_files(_get(f"{base}/data", "get_collection_overview_layout"))
    found["notes"] = _get(f"{base}/notes", "get_collection_overview_layout").get("markdown")
    return found


# most rows job_data sends back
DATA_ROWS_MAX = 1000


@tool
def job_data(
    jr_job_id: str,
    event: str | None = None,
    fields: str | None = None,
    files: str | None = None,
    require: str | None = None,
    role: str | None = None,
    limit: int = 200,
    order: Literal["latest", "first"] = "latest",
) -> dict:
    """Structured results of a job: the rows of the data files it wrote in its artifact folders
    (output/, and those of the artifact_dirs setting), synced from the cluster.

    Without `event`, `fields` nor `role`: what there is, {files: [{path, events: [{event, role, count,
    fields}]}]}, to pick from. Then the rows: `event` (comma separated events), `fields` (comma
    separated dotted names, keeps only them), `files` (comma separated paths or globs relative to the
    job folder), `require` (fields a row must have), `role` (metric, log, other), at most `limit` rows
    (1000): the last ones (`order` "latest", what a running job wrote last) or the first ones. Each row has `_file`
    and `_name` (its file). `truncated: true`: there are more rows.
    """
    from urllib.parse import urlencode

    jr = quote(jr_job_id)
    # syncs the job folder (rate limited) and describes its files
    schema = _get(f"/jobs/{jr}/data", "job_data")
    if not (event or fields or role):
        return {"files": _data_files(schema), "truncated": bool(schema.get("truncated"))}

    limit = max(1, min(limit, DATA_ROWS_MAX))
    query = {"event": event, "fields": fields, "files": files, "require": require, "role": role, "limit": limit + 1}
    query["order"] = "first" if order == "first" else "latest"
    query = urlencode({k: v for k, v in query.items() if v})
    rows = _get(f"/jobs/{jr}/data/rows?{query}", "job_data")
    if not isinstance(rows, list):
        raise AgentToolError(f"unexpected answer for the rows of {jr_job_id}: {str(rows)[:200]}")
    kept = rows[:limit] if order == "first" else rows[-limit:]
    return {"rows": kept, "count": len(kept), "truncated": len(rows) > limit}


SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")


def skill_text(name: str) -> str:
    """The body of the skill `name` (bujang/skills/<name>/SKILL.md), without its front matter"""
    with open(os.path.join(SKILLS_DIR, name, "SKILL.md"), encoding="utf-8") as fp:
        text = fp.read()
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            text = text[end + 4 :]
    return text.strip()


@tool
def instrumentation_guide() -> str:
    """How to instrument a training script with bujang.instrumentation before submitting it: the event
    writer, the logging handler, GPU sampling, TimedIterator on the data loader, TimedDataset on the dataset,
    progress events and training metrics, and how to check the result. Read it when asked to migrate, port
    or instrument code for bujang, or before submitting a training script that does not import bujang."""
    return skill_text("bujang-instrument")


@tool
def save_overview_layout(
    scope: Literal["experiment", "script", "experiments", "groups", "projects"],
    key: str,
    layout: dict | None,
    reason: str,
) -> dict:
    """Save the Overview layout of every job of an experiment or of a script (`keys` of get_overview_layout);
    `layout` null removes it. scope "experiments" / "groups" / "projects" (key: its name): the Overview of
    that collection, its jobs compared (get_collection_overview_layout); a project's is written in its
    repository (<project folder>/layouts/overview.yaml).

    `layout`: {"panels": [...]}, each panel {"kind": "logs", "title"?, "levels"?: ["info", ...]},
    {"kind": "chart", "title"?, "event", "files"?: "output/*.jsonl", and either "x" / "y" / "color" /
    "mark" / "aggregate" (fields of the rows, dotted for nested values) or a Vega-Lite "spec" whose data
    is the named dataset "rows" (`blocks` of get_overview_layout: ready made ones), "skip"?: 5 (first x values
    left out)},
    {"kind": "artifacts", "title"?, "files"?: "output/*.png"} (images, sounds and videos of the artifact
    folders), {"kind": "files", "title"?} (the tree of these folders),
    {"kind": "stats", "title"?, "metrics": [{"event", "field", "title"?, "by"?: "name,worker"}], "show"?: ["total",
    "busy", "count", "mean", "std", "min", "median", "p95", "p99", "max"]} (`by`: a row per value of these fields),
    {"kind": "compare", "title"?, "metrics": [{"event", "field", "stat"?: "last" | "first" | "min" | "max" | "mean" |
    "count", "title"?, "scale"?: "higher" | "lower", "rules"?: [{"op": "<" | "<=" | ">" | ">=" | "==" | "!=",
    "value": 0.5, "color": "good" | "bad" | "warn" | "info"}]}], "args"?: ["LR", ...]} (a row per job: its id, label,
    state, pipeline
    step, script arguments and a statistic of each metric; `scale` colors a metric column, its better end green,
    the first matching rule colors a cell),
    or {"kind": "columns", "columns": [[panel, ...], [panel, ...]], "widths"?: [2, 1]} (those panels side by side).
    `event` takes several comma separated events (each row has its own as "type").
    A layout saved for the experiment wins over the script's.
    """
    _require_write(reason)
    body = {"scope": scope, "key": key, "layout": layout}
    return _post("/overview/layouts", "save_overview_layout", reason, body)


@tool
def get_collection_notes(organizer: Literal["experiments", "groups", "projects", "dashboards"], value: str) -> dict:
    """The Markdown note written for a collection, shown above its Overview panels.

    `markdown` is null when nothing has been written yet. `path` is the file it is kept in: a
    project's is in its own repository (<project folder>/notes.md), versioned with the code it
    describes; every other scope's is in the local cache.
    """
    base = f"/collections/{quote(organizer)}/{quote(value, safe='')}"
    return _get(f"{base}/notes", "get_collection_notes")


@tool
def save_collection_notes(
    organizer: Literal["experiments", "groups", "projects", "dashboards"],
    value: str,
    markdown: str | None,
    reason: str,
) -> dict:
    """Write the Markdown note of a collection; null or blank `markdown` removes it.

    This is where the context the panels cannot show goes: what the investigation is for, which
    arm is the control, what has already been ruled out, and what a reader should conclude. It
    replaces the note in full, so send the whole text, not a fragment; read the current one with
    get_collection_notes first when you mean to add to it. At most 256 KB.
    """
    _require_write(reason)
    base = f"/collections/{quote(organizer)}/{quote(value, safe='')}"
    return _post(f"{base}/notes", "save_collection_notes", reason, {"markdown": markdown})


@tool
def pipeline_runs(limit: int = 20) -> list[dict]:
    """Pipeline runs, most recent first; `agent`: the agent that started it"""
    runs = _get("/pipeline/runs", "pipeline_runs")[:limit]
    for run in runs:
        run["agent"] = (run.get("agent") or {}).get("agent")
    return runs


@tool
def pipeline_status(run_id: str, log_lines: int = 20) -> dict:
    """State of a pipeline run and of each of its steps, with the end of the pipeline log"""
    run = _get(f"/pipeline/runs/{quote(run_id)}", "pipeline_status")
    # the definition the run was started with: the agent has it (get_pipeline), it does not change
    run.pop("definition", None)
    if isinstance(run.get("log"), str):
        run["log"] = "\n".join(run["log"].splitlines()[-max(0, log_lines) :])
    if "steps" in run:
        run["steps"] = [
            {
                k: s.get(k)
                for k in (
                    "step",
                    "name",
                    "job_id",
                    "job_label",
                    "slurm_jobid",
                    "cluster",
                    "executor",
                    "profile",
                    "state",
                )
                if s.get(k) is not None
            }
            for s in run["steps"]
        ]
    return {k: v for k, v in run.items() if v is not None}


@tool
def my_session() -> dict:
    """This agent session: id, settings, and the jobs and pipelines it started"""
    who = _who()
    sessions = _get("/agent/sessions", "my_session")
    mine = next((s for s in sessions if s["session"] == who["session"]), {})
    return {
        "session": who["session"],
        "agent": who["agent"],
        "ui": UI_URL,
        "activity_page": f"{UI_URL}/agent?session={quote(who['session'])}",
        "readonly": READONLY,
        "allowed_clusters": sorted(ALLOWED_CLUSTERS) or "all",
        "jobs": mine.get("jobs", []),
        "pipelines": mine.get("pipelines", []),
    }


def mount(app, *, path: str = "/mcp", host: str = "127.0.0.1", url: str | None = None):
    """Serve the MCP endpoint on `app` itself (FastAPI / Starlette), at `path`, on the app's own port.

    The tools call the API in process (no second port, no request back through the network).
    Returns the session manager: the app lifespan must run it (`async with manager.run(): ...`),
    `bujang.cli.serve.app.create_app` does. `host` is the interface the app listens on: on
    localhost, mcp turns on its DNS rebinding protection. `url`: where the app is reachable,
    for the UI links given to the agent.

    The tool calls go through one module-level client: one mounted app per process.
    """
    global _app, _client, SERVED_URL
    from starlette.testclient import TestClient

    server = get_server()
    if not hasattr(type(server), "session_manager"):  # pragma: no cover
        raise RuntimeError("mounting the MCP endpoint needs mcp >= 2")
    mcp_app = server.streamable_http_app(streamable_http_path=path, host=host)
    # first, so the UI catch-all route of the app does not take /mcp
    app.router.routes[0:0] = list(mcp_app.routes)
    _app = app
    _client = TestClient(app, raise_server_exceptions=False)
    # the app's `mcp_instructions` setting, when it is a bujang app (the settings page changes it later)
    bujang = getattr(getattr(app, "state", None), "bujang", None)
    if bujang is not None:
        set_plugins(bujang.config_sources.plugins)
        set_instructions(bujang.config.mcp_instructions)
    if url is not None:
        configure(url=url)
        SERVED_URL = url.rstrip("/") + path
    return server.session_manager


def serve_in_background(app, host=None, port=None):
    """Serve the MCP endpoint from a thread of the process serving the API, calling `app` in process.

    `app`: a Flask app (its test client is used) or an ASGI app (starlette TestClient, needs httpx)
    """
    global _app, _client, SERVED_URL
    host = host or MCP_HOST
    port = MCP_PORT if port is None else port
    if not port:
        return None

    # flask run --debug loads the app in the reloader process too: only the one serving requests
    if os.environ.get("FLASK_DEBUG") in ("1", "true") and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return None

    import asyncio

    import uvicorn

    _app = app
    if not hasattr(app, "test_client"):
        from starlette.testclient import TestClient

        _client = TestClient(app)
    config = uvicorn.Config(get_server().streamable_http_app(host=host), host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    def run():
        try:
            asyncio.run(server.serve())
        except BaseException as exc:  # port taken (another worker has it): the app keeps going
            print(f"[mcp] not serving on {host}:{port}: {exc!r}")

    thread = threading.Thread(target=run, name="mcp-server", daemon=True)
    thread.start()
    SERVED_URL = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/mcp"
    print(f"[mcp] bujang MCP server on http://{host}:{port}/mcp")
    return thread


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    parser.add_argument("--url", default=None, help=f"bujang server ({BASE_URL})")
    parser.add_argument("--api-prefix", default=None, help=f"prefix of the API routes ({API})")
    parser.add_argument("--host", default=MCP_HOST)
    parser.add_argument("--port", type=int, default=MCP_PORT)
    parser.add_argument("--name", default=MCP_NAME, help=f"name of the MCP server ({MCP_NAME})")
    args = parser.parse_args()
    configure(url=args.url, api_prefix=args.api_prefix, name=args.name, host=args.host, port=args.port)
    try:
        # the `mcp_instructions` setting of this machine (user file, plugins, BUJANG_MCP_INSTRUCTIONS)
        from .server.settings import resolve_config
        from .server.sources import discover_plugins

        config = resolve_config()
        set_plugins(discover_plugins(config.plugins))
        set_instructions(config.mcp_instructions)
    except Exception as exc:  # pragma: no cover, the default instructions then
        print(f"[mcp] settings not read, default instructions: {exc!r}")

    if args.http:
        get_server().run("streamable-http", host=args.host, port=args.port)
    else:
        get_server().run()


if __name__ == "__main__":
    main()
