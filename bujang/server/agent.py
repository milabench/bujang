"""Observability of the agents driving the slurm integration (see bujang.mcp_server).

The MCP server is a client of the API like the UI. Its requests carry headers that
identify the agent session; every such request is appended to an activity log, and the jobs
it submits are tagged so the UI can show who submitted them and why.

    X-Agent-Session    id of one MCP server process (one agent conversation)
    X-Agent-Name       name of the agent (claude-code, ...)
    X-Agent-Tool       MCP tool that made the request
    X-Agent-Reason     why, required by the tools that change something (percent-encoded)

Files, next to the job folders (the leading dot keeps them out of the job list):

    .agent/activity.jsonl                one event per line: tool calls and notes
    <job>/meta/agent.json                job submitted by an agent: session, name, reason
    .pipelines/<run id>/agent.json       pipeline run started by an agent
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from urllib.parse import unquote

from filelock import FileLock

log = logging.getLogger("bujang")

# the script of a submission is kept so one can see what the agent ran, within reason
MAX_FIELD = 64 * 1024
MAX_MESSAGE = 2000

# requests not logged (relative to the API prefix): the agent routes log themselves,
# secrets never reach the log
UNLOGGED_PREFIXES = ("/agent/", "/secrets/")

_lock = threading.Lock()
_counter = 0


def _event_id():
    global _counter
    with _lock:
        _counter = (_counter + 1) % 1000
        return f"{time.time_ns()}-{os.getpid()}-{_counter}"


def truncate(value, size=MAX_FIELD):
    if isinstance(value, str) and len(value) > size:
        return value[:size] + f"\n... [{len(value) - size} more characters]"
    return value


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fp:
        json.dump(data, fp, indent=2)


def read_tag(job_dir):
    """meta/agent.json of a job folder, None when a person submitted it"""
    try:
        with open(os.path.join(job_dir, "meta", "agent.json")) as fp:
            return json.load(fp)
    except (OSError, json.JSONDecodeError):
        return None


def steps_of(node):
    """The jobs of a pipeline definition, in order"""
    if node.get("type") == "job":
        return [node]
    return [job for child in node.get("jobs", []) for job in steps_of(child)]


def response_summary(data, is_json=True):
    """The ids, state and error of a response; not the logs nor the listings"""
    if not is_json:
        return None

    if isinstance(data, list):
        return {"count": len(data)}
    if not isinstance(data, dict):
        return {"value": truncate(str(data), MAX_MESSAGE)}

    keep = ("success", "job_id", "jr_job_id", "run_id", "status", "state", "error", "message", "size", "cluster")
    summary = {k: truncate(data[k], MAX_MESSAGE) for k in keep if k in data and not isinstance(data[k], list | dict)}
    if "data" in data and isinstance(data["data"], str):
        summary["bytes"] = len(data["data"])
    return summary


class AgentLog:
    """Activity log of the agents, stored under `root` (the local cache)"""

    def __init__(self, root: str):
        self.root = root

    @property
    def agent_dir(self):
        return os.path.join(self.root, ".agent")

    @property
    def activity_file(self):
        return os.path.join(self.agent_dir, "activity.jsonl")

    @property
    def pipeline_runs(self):
        return os.path.join(self.root, ".pipelines")

    def append_event(self, event: dict) -> dict:
        os.makedirs(self.agent_dir, exist_ok=True)
        event = {"id": _event_id(), "ts": time.time(), **event}
        line = json.dumps(event, default=str) + "\n"
        # several workers can share the folder
        with _lock, FileLock(self.activity_file + ".lock", timeout=10):
            with open(self.activity_file, "a") as fp:
                fp.write(line)
        return event

    def read_events(self, session=None, since=None, limit=500, kinds=None):
        """Most recent `limit` events (oldest first), optionally after the timestamp `since`"""
        if not os.path.exists(self.activity_file):
            return []

        events = []
        with open(self.activity_file) as fp:
            for line in fp:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if session and event.get("session") != session:
                    continue
                if since is not None and event.get("ts", 0) <= since:
                    continue
                if kinds and event.get("kind") not in kinds:
                    continue
                events.append(event)
        return events[-limit:] if limit else events

    #
    # Request logging, called by the adapters around every route
    #
    @staticmethod
    def identity(headers) -> dict:
        def header(name):
            value = headers.get(name)
            return unquote(value) if value else None

        return {
            "session": headers.get("X-Agent-Session"),
            "agent": header("X-Agent-Name") or "agent",
            "tool": header("X-Agent-Tool"),
            "reason": header("X-Agent-Reason"),
        }

    @staticmethod
    def is_agent_request(headers) -> bool:
        return bool(headers.get("X-Agent-Session"))

    def log_call(self, request, status: int, data, is_json: bool, job_dir_of: Callable[[str], str]):
        """Append the call of an agent to the log and tag what it submitted"""
        if not self.is_agent_request(request.headers) or request.route_path.startswith(UNLOGGED_PREFIXES):
            return

        try:
            who = self.identity(request.headers)
            result = response_summary(data, is_json)

            body = request.body if request.method in ("POST", "PUT") else None
            if isinstance(body, dict):
                body = {k: truncate(v) for k, v in body.items()}

            event = self.append_event(
                {
                    **who,
                    "kind": "call",
                    "method": request.method,
                    "path": request.full_path.rstrip("?"),
                    "request": body,
                    # reruns are GET requests: an action is what the agent gave a reason for
                    "write": request.method != "GET" or bool(who["reason"]),
                    "status": status,
                    "ok": status < 400,
                    "result": result,
                    "duration_ms": int((time.time() - request.started) * 1000),
                }
            )

            if status < 400 and isinstance(result, dict):
                tag = {**who, "event": event["id"], "ts": event["ts"]}
                if jr_job_id := result.get("jr_job_id"):
                    tag["job_id"] = result.get("job_id")
                    write_json(os.path.join(job_dir_of(jr_job_id), "meta", "agent.json"), tag)
                if run_id := result.get("run_id"):
                    write_json(os.path.join(self.pipeline_runs, run_id, "agent.json"), tag)
        except Exception as exc:
            # observability must not break the request
            log.warning("[agent] failed to log %s: %s", request.path, exc)

    #
    # Routes
    #
    def note(self, headers, data):
        """What the agent intends to do, found or wants a person to look at"""
        data = data if isinstance(data, dict) else {}
        message = (data.get("message") or "").strip()
        if not message:
            return {"error": "message is required"}, 400

        who = self.identity(headers)
        event = self.append_event(
            {
                **who,
                "session": who["session"] or "anonymous",
                "kind": "note",
                "level": data.get("level", "info"),
                "message": truncate(message, MAX_FIELD),
                "jobs": data.get("jobs") or [],
            }
        )
        return {"success": True, "id": event["id"]}

    def activity(self, session=None, since=None, limit=500, writes=None):
        """?session=&since=<ts>&limit=&writes=1 (only the notes and the requests that changed something)"""
        events = self.read_events(session, since=since, limit=None)
        if writes:
            events = [e for e in events if e.get("kind") == "note" or e.get("write")]
        return events[-limit:]

    def sessions(self):
        """One entry per agent session, most recently active first"""
        sessions = {}
        for event in self.read_events(limit=None):
            sid = event.get("session") or "anonymous"
            s = sessions.setdefault(
                sid,
                {
                    "session": sid,
                    "agent": event.get("agent"),
                    "started": event.get("ts"),
                    "last": event.get("ts"),
                    "calls": 0,
                    "writes": 0,
                    "errors": 0,
                    "notes": 0,
                    "jobs": [],
                    "pipelines": [],
                    "last_note": None,
                },
            )
            s["last"] = event.get("ts")
            if event.get("kind") == "note":
                s["notes"] += 1
                s["last_note"] = event.get("message", "")[:300]
                continue

            s["calls"] += 1
            if event.get("write"):
                s["writes"] += 1
            if not event.get("ok", True):
                s["errors"] += 1
            result = event.get("result") or {}
            if event.get("ok") and result.get("jr_job_id"):
                s["jobs"].append({"jr_job_id": result["jr_job_id"], "job_id": result.get("job_id")})
            if event.get("ok") and result.get("run_id"):
                s["pipelines"].append(result["run_id"])

        return sorted(sessions.values(), key=lambda s: s["last"] or 0, reverse=True)

    def jobs(self, job_slurm_id_of: Callable[[str], str | None]):
        """Slurm jobs submitted by an agent (any session): what an agent is allowed to cancel"""
        jobs = []
        for event in self.read_events(kinds={"call"}, limit=None):
            result = event.get("result") or {}
            if not event.get("ok"):
                continue

            if jr_job_id := result.get("jr_job_id"):
                job_id = result.get("job_id") or job_slurm_id_of(jr_job_id)
                jobs.append({"jr_job_id": jr_job_id, "job_id": job_id, "session": event.get("session")})

            if run_id := result.get("run_id"):
                path = os.path.join(self.pipeline_runs, run_id, "pipeline.json")
                try:
                    with open(path) as fp:
                        run = json.load(fp)
                except (OSError, json.JSONDecodeError):
                    continue
                for step in steps_of(run.get("definition", {})):
                    jobs.append(
                        {
                            "jr_job_id": step.get("job_id"),
                            "job_id": step.get("slurm_jobid"),
                            "session": event.get("session"),
                            "run_id": run_id,
                        }
                    )

        for job in jobs:
            if job["job_id"] is not None:
                job["job_id"] = str(job["job_id"])
        return jobs
