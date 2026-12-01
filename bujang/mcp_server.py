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
    BUJANG_MCP_WAIT_MAX     longest wait_for_job call in seconds (240, under the 300 s client timeout)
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

# longest wait_for_job call: Claude Code aborts a tool silent for 300 s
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
):
    """Change the settings read from the environment (the environment gives the defaults).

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

INSTRUCTIONS = (
    "Submit and monitor Slurm jobs on the clusters known to bujang. "
    "A person watches what you do on the bujang Agent Activity page: call `log_note` to state your plan "
    "before submitting, and your findings once jobs finish. Every action that changes something needs a "
    "`reason`. Prefer existing templates and profiles (`list_templates`, `list_profiles`) over handwritten "
    "scripts. Jobs take minutes to hours: use `wait_for_job` or check back with `job_status` instead of "
    "polling in a tight loop. Set the experiment fields at submit time to group jobs together"
)


def get_server():
    """The MCP server (created with the configured name on first call, with every tool)"""
    global _server
    if _server is None:
        server = MCPServer(MCP_NAME, instructions=INSTRUCTIONS)
        for fn in _TOOLS:
            server.tool()(fn)
        _server = server
    return _server


def __getattr__(name):
    # `bujang.mcp_server.mcp`: the server, created on first access
    if name == "mcp":
        return get_server()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def tool(fn):
    """mcp.tool() that knows who calls: the MCP Context is injected and kept in _caller

    Tools calling other tools (submit_job -> get_template) keep the identity of the caller.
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
                return await fn(*args, **kwargs)
            finally:
                if token is not None:
                    _caller.reset(token)
    else:

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            token = _enter(kwargs)
            try:
                return fn(*args, **kwargs)
            finally:
                if token is not None:
                    _caller.reset(token)

    params = list(sig.parameters.values())
    if not wants_ctx:
        params.append(inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context))
    sig = sig.replace(parameters=params)
    wrapper.__signature__ = sig
    wrapper.__annotations__ = {
        **{name: p.annotation for name, p in sig.parameters.items()},
        "return": sig.return_annotation,
        "ctx": Context,
    }
    _TOOLS.append(wrapper)
    if _server is not None:
        _server.tool()(wrapper)
    return wrapper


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
        import requests

        try:
            response = requests.request(method, f"{BASE_URL}{path}", headers=headers, json=json_body, timeout=timeout)
        except requests.RequestException as exc:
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
    """Clusters bujang can submit to, with whether this agent may use them"""
    clusters = _get("/clusters", "list_clusters")
    for c in clusters:
        c["allowed"] = not ALLOWED_CLUSTERS or c["name"] in ALLOWED_CLUSTERS
    return clusters


@tool
def cluster_status(cluster: str) -> dict:
    """Whether the Slurm controller of `cluster` answers (sinfo over ssh)"""
    return _get(f"/status?cluster={quote(cluster)}", "cluster_status")


@tool
def list_profiles(cluster: str | None = None) -> list[dict]:
    """Preconfigured slurm requests (node type, GPUs, time) usable as `profile` in submit_job"""
    profiles = _get("/profiles", "list_profiles")
    if cluster:
        profiles = [p for p in profiles if p.get("cluster") == cluster]
    return [
        {k: p.get(k) for k in ("name", "cluster", "node", "description", "sbatch_args", "executor")} for p in profiles
    ]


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
) -> dict:
    """Submit one sbatch job.

    The script is `script`, or the content of `template` (see list_templates). The resources are
    the sbatch arguments of `profile` (see list_profiles), plus `sbatch_args` (["--time=2:00:00"]),
    which win over the profile's. `env` sets environment variables at the top of the script.
    `reason`: why this job, shown in the UI next to it.
    `experiment`: a name grouping related jobs and pipeline runs (the same for every job of one
    investigation); they are listed together in the local cache, experiments/<experiment>/.
    `label`: what the job is, shown in the job list in place of its id (the id comes from the job name)
    ("train lr={LR} bs={BATCH_SIZE}": `{NAME}` is the value of the script argument / env NAME). Without
    it, the script's `export BUJANG_JOB_LABEL=...` line, if any.
    """
    _require_write(reason)
    _require_cluster(cluster)

    if (template is None) == (script is None):
        raise AgentToolError("Give exactly one of `template` or `script`")
    if script is None:
        script = get_template(template)["content"]

    args = []
    if profile:
        found = [p for p in list_profiles(cluster) if p["name"] == profile]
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
        exports = "\n".join(f"export {k}={json.dumps(str(v))}" for k, v in env.items())
        lines = script.split("\n")
        # after the shebang and the #SBATCH lines
        at = 0
        while at < len(lines) and (lines[at].startswith("#!") or lines[at].startswith("#SBATCH")):
            at += 1
        script = "\n".join(lines[:at] + [exports] + lines[at:])

    body = {"cluster": cluster, "script": script, "sbatch_args": args}
    if job_name:
        body["job_name"] = job_name
    if experiment:
        body["experiment"] = experiment
    if label:
        body["label"] = label

    result = _post("/submit", "submit_job", reason, body)
    result["cluster"] = cluster
    result["ui"] = _job_ui(result.get("jr_job_id"), result.get("job_id"))
    result.pop("message", None)
    return result


@tool
def rerun_job(jr_job_id: str, reason: str) -> dict:
    """Submit a previous job again: same script and sbatch arguments, on the same cluster"""
    _require_write(reason)
    cluster = _get(f"/jobs/{quote(jr_job_id)}/cluster", "rerun_job")["cluster"]
    _require_cluster(cluster)
    result = _get(f"/rerun/{quote(jr_job_id)}", "rerun_job", reason=reason)
    result["cluster"] = cluster
    result["ui"] = _job_ui(result.get("jr_job_id"), result.get("job_id"))
    result.pop("message", None)
    return result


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
    return _post(path, "cancel_job", reason)


@tool
def run_pipeline(
    reason: str, name: str | None = None, definition: dict | None = None, experiment: str | None = None
) -> dict:
    """Start a pipeline: a saved one (`name`, see list_pipelines) or a `definition`.

    Returns a run id right away, the jobs are submitted in the background: follow with pipeline_status.
    `experiment`: a name grouping related jobs and runs (see submit_job), given to every job of the run.
    A node of the definition can have a `label` ("train lr={LR}", see submit_job): on a job it names that
    job, on a parallel / sequential group it names every job under it (resolved with each job's env).
    """
    _require_write(reason)
    if (name is None) == (definition is None):
        raise AgentToolError("Give exactly one of `name` or `definition`")
    if definition is None:
        definition = get_pipeline(name)

    clusters = {step.get("cluster") for step in _pipeline_steps(definition) if step.get("cluster")}
    for c in clusters:
        _require_cluster(c)

    body = {"definition": definition, "context": {}}
    if experiment:
        body["experiment"] = experiment
    return _post("/pipeline/run", "run_pipeline", reason, body)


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


def _status(jr_job_id, tool):
    jr = quote(jr_job_id)
    where = _get(f"/jobs/{jr}/cluster", tool)
    cluster = where["cluster"]
    # ssh step of a pipeline: no slurm job id, its runner writes its state
    if where.get("executor") == "ssh":
        ssh = _get(f"/jobs/{jr}/ssh/status", tool)
        state = ssh.get("state")
        return {
            "jr_job_id": jr_job_id,
            "cluster": cluster,
            "executor": "ssh",
            "state": state,
            "terminal": state in TERMINAL_STATES,
        }

    script = _get(f"/jobs/{jr}/script", tool)
    state = _get(f"/jobs/{jr}/status/0", tool).get("status")
    return {
        "jr_job_id": jr_job_id,
        "cluster": cluster,
        "executor": "slurm",
        "state": state,
        "terminal": state in TERMINAL_STATES,
        "job_name": script.get("job_name"),
        "sbatch_args": script.get("sbatch_args"),
    }


@tool
def job_status(jr_job_id: str) -> dict:
    """State of a job (PENDING, RUNNING, COMPLETED, FAILED, ...) from its jr_job_id"""
    return _status(jr_job_id, "job_status")


@tool
async def wait_for_job(jr_job_id: str, timeout_s: int = 240, poll_s: int = 30, ctx: Context | None = None) -> dict:
    """Wait until the job reaches a terminal state, at most `timeout_s` per call (capped, default 240 s).

    Returns the job status; `timed_out: true` means it is still going: call wait_for_job again.
    """
    import anyio

    timeout_s = max(30, min(timeout_s, WAIT_MAX))
    poll_s = max(10, poll_s)
    start = time.time()
    deadline = start + timeout_s
    while True:
        # the API calls block (ssh, rsync): off the event loop, other agents keep going
        status = await anyio.to_thread.run_sync(_status, jr_job_id, "wait_for_job")
        state = status.get("state") or ""
        if state in TERMINAL_STATES or time.time() >= deadline:
            status["timed_out"] = state not in TERMINAL_STATES
            if status["timed_out"]:
                status["hint"] = (
                    f"still {state or 'unknown'} after {int(time.time() - start)} s, call wait_for_job again"
                )
            return status

        if ctx is not None:
            # keeps the client from giving up on a silent tool, when it asked for progress
            try:
                await ctx.report_progress(time.time() - start, timeout_s, f"{jr_job_id}: {state}")
            except Exception:
                pass
        await anyio.sleep(min(poll_s, max(1, deadline - time.time())))


@tool
def job_logs(
    jr_job_id: str,
    stream: Literal["stdout", "stderr"] = "stdout",
    tail_lines: int = 200,
    offset: int | None = None,
    max_bytes: int = 20000,
) -> dict:
    """Output of a job, synced from the cluster.

    By default the last `tail_lines` lines (within `max_bytes`). Give `offset` to read `max_bytes` from
    there instead (the response has the total `size`, to page through a long log).
    """
    jr = quote(jr_job_id)
    max_bytes = max(1000, min(max_bytes, 200_000))
    # an empty range syncs the job folder and gives the size
    head = _get(f"/jobs/{jr}/{stream}/0/0", "job_logs")
    size = head.get("size", 0)

    start = max(0, size - max_bytes) if offset is None else max(0, offset)
    end = min(size, start + max_bytes)
    data = _get(f"/jobs/{jr}/{stream}/{start}/{end}", "job_logs").get("data", "") if end > start else ""

    if offset is None:
        lines = data.splitlines()
        if start > 0 and lines:
            lines = lines[1:]  # first line is cut
        data = "\n".join(lines[-tail_lines:])

    return {
        "jr_job_id": jr_job_id,
        "stream": stream,
        "size": size,
        "start": start,
        "end": end,
        "sync": head.get("status"),
        "data": data,
    }


@tool
def pipeline_runs(limit: int = 20) -> list[dict]:
    """Pipeline runs, most recent first"""
    return _get("/pipeline/runs", "pipeline_runs")[:limit]


@tool
def pipeline_status(run_id: str, log_lines: int = 50) -> dict:
    """State of a pipeline run and of each of its steps, with the end of the pipeline log"""
    run = _get(f"/pipeline/runs/{quote(run_id)}", "pipeline_status")
    if isinstance(run.get("log"), str):
        run["log"] = "\n".join(run["log"].splitlines()[-log_lines:])
    if "steps" in run:
        run["steps"] = [
            {
                k: s.get(k)
                for k in ("step", "name", "job_id", "slurm_jobid", "cluster", "executor", "profile", "state")
                if k in s
            }
            for s in run["steps"]
        ]
    return run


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

    if args.http:
        get_server().run("streamable-http", host=args.host, port=args.port)
    else:
        get_server().run()


if __name__ == "__main__":
    main()
