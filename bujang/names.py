"""The names bujang accepts, and the ids it derives from them.

Names given by a person or an agent end up in file names (pipelines, scripts), YAML keys (profiles),
job ids (the job folder, here and on the cluster), Slurm job names and shell commands. Two layers keep
a bad one out:

* ``check_*``: refuse a bad input with an error that says what is allowed (the routes, the MCP tools)
* ``id_part``: what a job id / Slurm job name is made of, whatever the text it comes from (a saved
  pipeline of an older bujang, the free text name of a scheduled job): only ``[A-Za-z0-9._-]``

A name is one segment: a letter or a digit, then letters, digits and ``. _ @ + = , -`` (the rule of the
project names). A reference to a script adds an optional ``<project>:`` and an optional ``<cluster>/``
in front: ``train.sh``, ``mila/train.sh``, ``myrepo:mila/train.sh``. A pipeline name is a file name:
``sweep`` or ``myrepo:sweep``, never a folder.
"""

from __future__ import annotations

import re

NAME_MAX = 100
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+=,-]*$")
# a Slurm job name, the prefix of a job id: also a folder name and a word of a shell command
JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
JOB_NAME_MAX = 64
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

ALLOWED = "a letter or a digit, then letters, digits and . _ @ + = , -"


class InvalidName(ValueError):
    """A name or an input bujang refuses (a ValueError: the routes answer 400)"""


def check_name(name, what: str = "name") -> str:
    """One segment (a profile, a pipeline or a script without its cluster / project)"""
    if not isinstance(name, str) or not name.strip():
        raise InvalidName(f"{what}: required (a non empty string)")
    if name != name.strip():
        raise InvalidName(f"{what} {name!r}: no leading or trailing spaces")
    if len(name) > NAME_MAX:
        raise InvalidName(f"{what} {name[:20]!r}...: {NAME_MAX} characters at most")
    if not SEGMENT.match(name):
        hint = " ('/' only separates a cluster: <cluster>/<name>)" if "/" in name else ""
        raise InvalidName(f"{what} {name!r}: {ALLOWED}{hint}")
    return name


def split_ref(ref: str) -> tuple[str | None, str | None, str]:
    """'myrepo:mila/train.sh' -> ('myrepo', 'mila', 'train.sh'); the parts are not checked"""
    project, sep, rest = ref.partition(":")
    if not sep:
        project, rest = None, ref
    cluster, sep, name = rest.partition("/")
    if not sep:
        cluster, name = None, rest
    return project, cluster, name


def check_ref(ref, what: str = "name", extensions: tuple[str, ...] = ()) -> str:
    """A script / pipeline reference: [<project>:][<cluster>/]<name>, each part a valid name"""
    if not isinstance(ref, str) or not ref.strip():
        raise InvalidName(f"{what}: required (a non empty string)")
    if ref.count(":") > 1 or ref.count("/") > 1:
        raise InvalidName(
            f"{what} {ref!r}: expected <name>, <cluster>/<name> or <project>:<name> "
            "(one ':' and one '/' at most, no sub folders)"
        )
    project, cluster, name = split_ref(ref)
    if project is not None:
        check_name(project, f"{what} {ref!r}: the project")
    if cluster is not None:
        check_name(cluster, f"{what} {ref!r}: the cluster")
    check_name(name, what if (project, cluster) == (None, None) else f"{what} {ref!r}: the name")
    if extensions and not name.endswith(extensions):
        raise InvalidName(f"{what} {ref!r}: must end in {', '.join(extensions)}")
    return ref


def check_profile_ref(ref, what: str = "profile") -> str:
    """A profile reference: [<project>:][<cluster>/[<group>/]]<name>, each part a valid name"""
    if not isinstance(ref, str) or not ref.strip():
        raise InvalidName(f"{what}: required (a non empty string)")
    project, sep, rest = ref.partition(":")
    if not sep:
        project, rest = None, ref
    parts = rest.split("/")
    if ":" in rest or len(parts) > 3:
        raise InvalidName(f"{what} {ref!r}: expected <name>, <cluster>/<name> or <cluster>/<group>/<name>")
    if project is not None:
        check_name(project, f"{what} {ref!r}: the project")
    for part in parts:
        check_name(part, f"{what} {ref!r}: a part")
    return ref


def check_pipeline_name(ref, what: str = "pipeline name") -> str:
    """A pipeline is saved as a file: [<project>:]<name>, no folder (no '/'), no .json"""
    if isinstance(ref, str) and "/" in ref:
        raise InvalidName(
            f"{what} {ref!r}: a file name, not a path (no '/'): the folder is the default cluster's, "
            "the steps say which cluster they run on"
        )
    if isinstance(ref, str) and ref.endswith(".json"):
        raise InvalidName(f"{what} {ref!r}: without .json")
    return check_ref(ref, what)


def check_job_name(name, what: str = "job_name") -> str | None:
    """A job name given at submission (None: bujang picks one)"""
    if name is None or name == "":
        return None
    if not isinstance(name, str) or len(name) > JOB_NAME_MAX or not JOB_NAME.match(name):
        raise InvalidName(
            f"{what} {name!r}: a letter or a digit, then letters, digits and . _ - "
            f"({JOB_NAME_MAX} characters at most; it names the job folder)"
        )
    return name


def check_line(text, what: str, max_len: int = 200) -> str | None:
    """Free text on one line (a label, a description line): None or a string without control characters"""
    if text is None:
        return None
    if not isinstance(text, str):
        raise InvalidName(f"{what}: expected a string")
    if len(text) > max_len or _CONTROL.search(text):
        raise InvalidName(f"{what}: one line, {max_len} characters at most")
    return text


def check_env(env, what: str = "env") -> dict:
    """Environment variables set in a script: valid names, string / number values on one line"""
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise InvalidName(f"{what}: expected a mapping NAME -> value")
    for key, value in env.items():
        if not isinstance(key, str) or not ENV_NAME.match(key):
            raise InvalidName(
                f"{what}: invalid variable name {key!r} (letters, digits and _, not starting with a digit)"
            )
        if not isinstance(value, (str, int, float, bool)):
            raise InvalidName(f"{what}.{key}: expected a string or a number")
        if isinstance(value, str) and ("\n" in value or "\x00" in value):
            raise InvalidName(f"{what}.{key}: one line")
    return env


def check_sbatch_args(args, what: str = "sbatch_args") -> list[str]:
    """sbatch options: a list of strings each starting with '-', on one line"""
    if args is None:
        return []
    if not isinstance(args, (list, tuple)):
        raise InvalidName(f'{what}: expected a list of strings (["--time=1:00:00", ...])')
    for arg in args:
        if not isinstance(arg, str) or not arg.startswith("-") or _CONTROL.search(arg):
            raise InvalidName(f'{what}: {arg!r} is not an sbatch option ("--name=value", one line)')
    return list(args)


PIPELINE_TYPES = ("pipeline", "sequential", "parallel", "job")


def check_pipeline(node, what: str = "definition", _depth: int = 0) -> dict:
    """A pipeline definition: the node types, the scripts and profiles referenced, the env, the labels"""
    if _depth > 50:
        raise InvalidName(f"{what}: nested too deep")
    if not isinstance(node, dict):
        raise InvalidName(f"{what}: expected an object with a `type`")
    kind = node.get("type")
    if kind not in PIPELINE_TYPES:
        raise InvalidName(f"{what}.type: {kind!r}, expected one of {', '.join(PIPELINE_TYPES)}")
    check_line(node.get("label"), f"{what}.label")
    if kind == "pipeline":
        if node.get("name") is not None:
            check_line(node["name"], f"{what}.name", NAME_MAX)
        check_pipeline(node.get("definition"), f"{what}.definition", _depth + 1)
    elif kind == "job":
        check_ref(node.get("script"), f"{what}.script")
        if node.get("profile") is not None:
            check_profile_ref(node["profile"], f"{what}.profile")
        if node.get("cluster") is not None:
            check_name(node["cluster"], f"{what}.cluster")
        check_env(node.get("env"), f"{what}.env")
    else:
        if node.get("name") is not None:
            check_line(node["name"], f"{what}.name", NAME_MAX)
        jobs = node.get("jobs")
        if not isinstance(jobs, list) or not jobs:
            raise InvalidName(f"{what}.jobs: a {kind} group needs a non empty list of steps")
        for i, child in enumerate(jobs):
            check_pipeline(child, f"{what}.jobs[{i}]", _depth + 1)
    return node


def id_part(text, default: str = "job", max_len: int = JOB_NAME_MAX) -> str:
    """`text` as a piece of a job id / Slurm job name: runs of other characters become '_'"""
    part = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "")).strip("._-")
    return part[:max_len].rstrip("._-") or default
