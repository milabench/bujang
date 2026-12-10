"""The job model organizers read (JobInfo) and the base class they extend (Organizer)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from functools import cached_property

PIPELINE_KIND = "pipeline"

_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+=,-]*$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._@+=,-]")


def safe_segment(value: str | None) -> str | None:
    """A value usable as one folder name (unsafe characters as _), None when empty"""
    if value is None:
        return None
    value = _UNSAFE.sub("_", str(value).strip()).strip("._")
    return value or None


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fp:
            return fp.read()
    except OSError:
        return None


_EXPORT = re.compile(r"^\s*export\s+([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


class JobInfo:
    """What an organizer knows of a job: its folder and what bujang wrote in it (read when asked)"""

    def __init__(self, job_id: str, path: str, index: dict[str, JobInfo] | None = None):
        self.id = job_id
        self.path = path
        self._index = index if index is not None else {}

    def __repr__(self):
        return f"JobInfo({self.id!r})"

    def meta(self, name: str) -> str | None:
        """meta/<name> stripped, None when missing"""
        text = _read(os.path.join(self.path, "meta", name))
        return text.strip() if text is not None else None

    @cached_property
    def kind(self) -> str:
        """'pipeline' for a pipeline run, 'job' otherwise"""
        if self.meta("kind.txt") == PIPELINE_KIND or os.path.exists(os.path.join(self.path, "pipeline.json")):
            return PIPELINE_KIND
        return "job"

    @cached_property
    def cluster(self) -> str | None:
        return self.meta("cluster.txt") or None

    @cached_property
    def slurm_id(self) -> str | None:
        from ..server.slurm import meta_slurm_id

        return meta_slurm_id(os.path.join(self.path, "meta"), self.id)

    @cached_property
    def created(self) -> float:
        """When the job folder was made (its meta folder, else the folder)"""
        for path in (os.path.join(self.path, "meta"), self.path):
            try:
                return os.stat(path).st_mtime
            except OSError:
                continue
        return 0.0

    @cached_property
    def script(self) -> str:
        """The script as submitted (meta/script.sh, script.sbatch), empty when there is none"""
        for name in (os.path.join("meta", "script.sh"), "script.sbatch"):
            text = _read(os.path.join(self.path, name))
            if text:
                return text
        return ""

    def argument(self, name: str) -> str | None:
        """Value of `export NAME=...` in the submitted script (the last one), unquoted"""
        value = None
        for line in self.script.splitlines():
            m = _EXPORT.match(line)
            if not m or m.group(1) != name:
                continue
            raw = m.group(2).strip()
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
                raw = raw[1:-1]
            value = raw
        return value

    @cached_property
    def pipeline(self) -> dict | None:
        """pipeline.json of a pipeline run"""
        text = _read(os.path.join(self.path, "pipeline.json"))
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    @cached_property
    def steps(self) -> list[JobInfo]:
        """The jobs of a pipeline run (the ones in the local cache)"""
        if not self.pipeline:
            return []

        def walk(node):
            if node.get("type") == "job":
                yield node
            for child in node.get("jobs", []) or []:
                yield from walk(child)

        out = []
        for step in walk(self.pipeline.get("definition") or {}):
            job = self._index.get(step.get("job_id") or "")
            if job is not None:
                out.append(job)
        return out


class Organizer:
    """A view of the jobs: subclass it, set `name` (its folder) and implement `paths`"""

    name: str = ""
    # True: a step of a pipeline run is left out of a folder its run is in (<value>/<run id> shows it,
    # through the step links of the run); it is still recorded there, for the filters of the UI
    nest_steps: bool = False

    def paths(self, job: JobInfo) -> Iterable[str]:
        """Paths of `job` inside the organizer folder ("a/b/<job id>"), none to leave it out"""
        raise NotImplementedError

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"
