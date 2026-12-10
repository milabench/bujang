"""Clusters, Slurm states and the stateless helpers of the job runner.

bujang reaches the SLURM clusters through SSH only (the user's own ``~/.ssh/config``), it has no
other access to them. It copies files over to the cluster in a known folder structure, the
cluster's ``remote_folder`` (default: ``BujangConfig.workdir``); this folder has all the job data
that matters:

    <remote_folder>/<jr_job_id>/log.stdout
    <remote_folder>/<jr_job_id>/log.stderr
    <remote_folder>/<jr_job_id>/meta/acc.json    <= cached accounting information
    <remote_folder>/<jr_job_id>/meta/info.json   <= cached scontrol | squeue information
    <remote_folder>/<jr_job_id>/script.sbatch
    <remote_folder>/<jr_job_id>/cmd.sh
    <remote_folder>/<jr_job_id>/output/...

This folder is periodically synced locally (``local_cache``/<local_folder>) and used as cache:
no database needed, all the information is saved on the filesystem. The local copy also gets
meta/cluster.txt, meta/job_id.txt, meta/executor.txt (ssh steps) and cached sacct / scontrol output.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass

import yaml

from ..names import id_part

# `ssh` of a cluster that is this machine (no ssh, the fake slurm)
LOCAL = "local"


@dataclass
class ClusterContext:
    """A cluster bujang drives. `ssh: local` is this machine: commands run in a local shell and the
    jobs on the fake slurm (bujang.server.fakeslurm)"""

    name: str
    ssh: str
    remote_folder: str
    local_folder: str = "."
    config: dict = None
    # Hostname the compute nodes use to ssh back to the login node (epilogue).
    # Defaults to $SLURM_SUBMIT_HOST, i.e. the node the job was submitted from.
    login_host: str = None
    # Give the compute nodes internet through an ssh SOCKS proxy to the login node
    proxy: bool = False
    # Whether the compute nodes reach the internet by themselves (None: not stated). Without it, a
    # job that downloads (pip install, datasets, git clone) needs a step on `datamover` before it
    # (or `proxy`)
    internet: bool = None
    # Profile (<cluster>/<group>/<profile>, an ssh step) for the steps that need the internet when
    # the compute nodes have none: install, download, dataset prep
    datamover: str = None
    # Public hostname of the login node, informational
    login: str = None
    # {name: profile | group}, see cluster_profiles
    profiles: dict = None
    # Early sync of its jobs, instead of the settings of the same name
    early_sync_host: str = None
    early_sync_source: str = None

    @property
    def is_local(self) -> bool:
        return self.ssh == LOCAL


def clusters_from_dict(
    definitions: dict, base_dir: str | None = None, workdir: str | None = None
) -> dict[str, ClusterContext]:
    """Build the cluster registry from {name: spec}; `nodes` is a dict or a yaml file relative to base_dir.

    A cluster without `remote_folder` keeps its job folders in `workdir`.
    """
    clusters = {}
    for name, spec in (definitions or {}).items():
        spec = dict(spec)

        loaded = {}
        for key in ("nodes", "profiles"):
            value = spec.pop(key, None) or {}
            if isinstance(value, str):
                path = value if os.path.isabs(value) or base_dir is None else os.path.join(base_dir, value)
                with open(os.path.expanduser(path)) as fp:
                    value = yaml.safe_load(fp) or {}
            loaded[key] = value
        nodes = loaded["nodes"]

        local = spec.get("ssh", name) == LOCAL
        clusters[name] = ClusterContext(
            name=name,
            ssh=spec.get("ssh", name),
            remote_folder=spec.get("remote_folder") or workdir or "~/scratch/bujang",
            local_folder=spec.get("local_folder", "."),
            config=nodes,
            profiles=loaded["profiles"],
            login=spec.get("login"),
            # a local job runs its epilogue here, it has the internet of this machine
            login_host=LOCAL if local else spec.get("login_host"),
            proxy=False if local else bool(spec.get("proxy", False)),
            internet=spec.get("internet"),
            datamover=spec.get("datamover"),
            early_sync_host=spec.get("early_sync_host"),
            early_sync_source=spec.get("early_sync_source"),
        )
    return clusters


def load_clusters(path, workdir=None) -> dict[str, ClusterContext]:
    """Build the cluster registry from a clusters.yaml"""
    with open(path) as fp:
        definitions = yaml.safe_load(fp) or {}
    return clusters_from_dict(definitions, os.path.dirname(path), workdir)


# final states of the ssh steps (meta/state written by their runner)
# LOST: its runner died before it ended (bujang found its process gone, see check_cluster_status)
SSH_FINAL_STATES = ("COMPLETED", "FAILED", "DEPENDENCY_FAILED", "LOST")

# a slurm job folder without job id is a submission in progress, or one that failed
SUBMISSION_GRACE = 24 * 3600


def is_state_terminal(state):
    return state in ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "OUT_OF_MEMORY")


def get_acc_state(acc):
    states = acc.get("state", {}).get("current", [])

    if len(states) > 0:
        return states[0]
    return None


def get_info_state(acc):
    states = acc.get("job_state", [])

    if len(states) > 0:
        return states[0]
    return None


def is_acc_terminal(acc):
    if type(acc) is list:
        return False
    state = get_acc_state(acc)
    return (state is not None) and is_state_terminal(state)


def owner_of_meta_file(filename):
    """jr_job_id of a <job>/meta/<file>"""
    return os.path.basename(os.path.dirname(os.path.dirname(filename)))


def generate_unique_job_name(job_data=None, from_job_id=None):
    """Try to generate a meaningful name from the job configuration"""
    unique_id = str(uuid.uuid4())[:8]

    if from_job_id is not None:
        return f"{id_part(from_job_id[:-9])}_{unique_id}"

    if job_data is not None:
        # If a job name is provided, use that and add a unique identifier. The id names folders (here and
        # on the cluster) and goes in shell commands: whatever the name, only [A-Za-z0-9._-]
        if job_name := job_data.get("job_name", None):
            return f"{id_part(job_name)}_{unique_id}"

    return unique_id


def make_comment(dictionary):
    return ";".join(f"{k}={v}" for k, v in dictionary.items())


def parse_comment(comment, results=None):
    if results is None:
        results = {}

    for kv in comment.split(";"):
        try:
            k, v = kv.split("=")
            results[k] = v
        except ValueError:
            pass
    return results


def validate_slurm_job_id(s_job_id):
    return int(s_job_id)


# squeue reasons of a held job (scontrol release lifts JobHeldUser, JobHeldAdmin needs an admin)
HELD_REASONS = ("JobHeldUser", "JobHeldAdmin")


def meta_slurm_id(meta_dir: str, jr_job_id: str | None = None) -> str | None:
    """The Slurm id of a job from its meta folder, None when none says it:

    1. ``job_id.txt``: written at submission, from the output of sbatch
    2. ``info.json``: the squeue / scontrol row synced since
    3. ``job_info.json``: the snapshot the job takes of itself when it starts (the START hook), which
       comes back with the job folder: the only one there when the submission output did not show the
       id and the job was over before a sync saw it, or when another bujang (another machine, another
       server) submitted it into the same remote folder. Its ``comment`` names the job it belongs to.
    4. ``acc.json``: the accounting, which has the id too: the only one left for a job submitted before
       ``job_id.txt`` was written, once squeue no longer lists it (no ``info.json`` either).
    """

    def read(name):
        try:
            with open(os.path.join(meta_dir, name)) as fp:
                return fp.read()
        except OSError:
            return None

    text = (read("job_id.txt") or "").strip()
    if text:
        return text
    for name in ("info.json", "job_info.json", "acc.json"):
        try:
            data = json.loads(read(name) or "null")
        except ValueError:
            continue
        if not isinstance(data, dict) or not data.get("job_id"):
            continue
        comment = data.get("comment")
        if isinstance(comment, dict):
            comment = comment.get("job")
        # another job's (a rerun copies the meta folder of the job it reruns): not this one
        if jr_job_id and isinstance(comment, str) and "jr_job_id=" in comment:
            if f"jr_job_id={jr_job_id}" not in comment.split(";"):
                continue
        return str(data["job_id"])
    return None


_SUBMITTED = re.compile(r"Submitted batch job (\d+)")
# sbatch --parsable: "<id>" or "<id>;<cluster>" on a line of its own
_PARSABLE = re.compile(r"^(\d+)(;\S+)?$")


def sbatch_job_id(stdout: str | None) -> str | None:
    """The Slurm job id in the output of a submission (the prologue, which runs sbatch): "Submitted batch
    job <id>", or the line `sbatch --parsable` prints; the last one wins (a user prologue may print first)"""
    if not stdout:
        return None
    found = _SUBMITTED.findall(stdout)
    if found:
        return found[-1]
    for line in reversed(stdout.splitlines()):
        m = _PARSABLE.match(line.strip())
        if m:
            return m.group(1)
    return None


def strip_hold(cmd: str) -> str:
    """`cmd` (an sbatch command line) without --hold / -H"""
    return re.sub(r"(?<!\S)(?:--hold|-H)(?!\S)", "", cmd)


def parse_sbatch_args(sbatch_args):
    """Parse sbatch arguments into a structured format"""
    parsed = {}

    for arg in sbatch_args:
        if arg.startswith("--"):
            # Handle --key=value or --key value
            if "=" in arg:
                key, value = arg.split("=", 1)
                key = key[2:]
            else:
                key = arg[2:]
                value = None

            # Map to form-friendly names
            if key == "job-name":
                parsed["job_name"] = value
            elif key == "partition":
                parsed["partition"] = value
            elif key == "nodes":
                parsed["nodes"] = int(value) if value else 1
            elif key == "ntasks":
                parsed["ntasks"] = int(value) if value else 1
            elif key == "cpus-per-task":
                parsed["cpus_per_task"] = int(value) if value else 1
            elif key == "mem":
                parsed["mem"] = value if value else "8G"
            elif key == "time":
                parsed["time_limit"] = value if value else "02:00:00"
            elif key == "gpus-per-task":
                parsed["gpus_per_task"] = value if value else "1"
            elif key == "ntasks-per-node":
                parsed["ntasks_per_node"] = int(value) if value else 1
            elif key == "exclusive":
                parsed["exclusive"] = True
            elif key == "export":
                parsed["export"] = value if value else "ALL"
            else:
                # Not a form field (--gpus, --gpus-per-node, --tmp, ...), carried as is
                parsed.setdefault("extra", []).append(arg)
        elif arg.startswith("-w"):
            # Handle nodelist (-w option)
            parsed["nodelist"] = arg[3:] if len(arg) > 3 else ""

    return parsed


def _sbatch_args(args) -> list[str]:
    """ "--key value" -> "--key=value" so the arguments parse like the others"""
    return ["=".join(a.split(None, 1)) if a.startswith("--") and " " in a else a for a in args or []]


def _profile(cluster, name, value, group=None, description=None) -> dict:
    options = value if isinstance(value, dict) else {}
    args = _sbatch_args(options.get("args", options.get("slurm")) if options else value)
    return {
        "name": name,
        "cluster": cluster,
        # the group of the profile ("<cluster>/<group>/<name>"); `node` for the former node types
        "node": group,
        "description": options.get("description") or description,
        "sbatch_args": args,
        "parsed_args": parse_sbatch_args(args),
        # "slurm" (sbatch) or "ssh" (run over ssh on one of `hosts`, outside of slurm)
        "executor": options.get("executor", "slurm"),
        "hosts": list(options.get("hosts", [])),
    }


def _is_group(value) -> bool:
    return isinstance(value, dict) and "profiles" in value


def cluster_profiles(cluster_name: str, ctx: ClusterContext) -> list[dict]:
    """The profiles of a cluster: its `profiles`, then the chunks of its former `nodes`.

    profiles:
      short-gpu: [--gpus=1, --time=1:00:00]          # a profile: sbatch arguments
      login: {executor: ssh, hosts: [login-1]}        # with options: args, executor, hosts, description
      h100:                                           # a group: <cluster>/h100/<name>
        description: 4x H100 80GB
        profiles: {1-gpu: [...], full-node: [...]}
    """
    profiles = profiles_from_spec(cluster_name, ctx.profiles)

    # the former layout: node types, each chunk a profile
    for node in (ctx.config or {}).get("nodes", []):
        gpus = ", ".join(
            f"{g.get('count', 1)}x {g['name']} {g['ram']}GB" if "ram" in g else f"{g.get('count', 1)}x {g['name']}"
            for g in node.get("gpu", [])
        )
        description = " - ".join(x for x in (node["name"], gpus, node.get("notes")) if x)
        for chunk in node.get("chunks", []):
            profiles.append(_profile(cluster_name, chunk["name"], chunk, group=node["name"], description=description))
    return profiles


def profiles_from_spec(cluster_name: str, spec: dict | None) -> list[dict]:
    """The profiles of a `profiles` mapping of a cluster (profiles and groups, see cluster_profiles)"""
    profiles = []
    for name, value in (spec or {}).items():
        if _is_group(value):
            for sub, item in (value.get("profiles") or {}).items():
                profiles.append(_profile(cluster_name, sub, item, group=name, description=value.get("description")))
        else:
            profiles.append(_profile(cluster_name, name, value))
    return profiles


def cluster_chunk_profiles(clusters: dict[str, ClusterContext]):
    """The profiles of every cluster (see cluster_profiles)"""
    return [profile for name, ctx in clusters.items() for profile in cluster_profiles(name, ctx)]


# ssh steps of a pipeline (data mover, not slurm jobs): their runner state as a slurm state,
# so the job views can show them like the other jobs
SSH_STATE_AS_SLURM = {
    "PENDING": "PENDING",
    "STARTING": "PENDING",
    "RUNNING": "RUNNING",
    "COMPLETED": "COMPLETED",
    "FAILED": "FAILED",
    # a step it waited on failed: it never ran
    "DEPENDENCY_FAILED": "CANCELLED",
    # its runner died: it will not run
    "LOST": "FAILED",
}


def ssh_state_as_slurm(state):
    return SSH_STATE_AS_SLURM.get((state or "").strip(), "PENDING")


def ssh_step_info(dir_path):
    """Job info of an ssh step from its (synced) job folder, None for slurm jobs"""
    meta = os.path.join(dir_path, "meta")
    try:
        with open(os.path.join(meta, "executor.txt")) as fp:
            executor = fp.read().strip()
    except OSError:
        return None

    state = None
    try:
        with open(os.path.join(meta, "state")) as fp:
            state = fp.read().strip()
    except OSError:
        pass

    return {
        "name": os.path.basename(dir_path),
        "job_state": [ssh_state_as_slurm(state)],
        "ssh_state": state or "STARTING",
        "partition": executor,  # "ssh <host>"
        "executor": "ssh",
    }


#
# Script templates, filled with @KEY@ values. Looked up in order: the folders given (scripts_dir:
# BujangConfig.scripts_dir, then the hooks/ folders of the plugins and config directories, highest
# priority first), bujang/scripts (prologue, epilogue, runners), bujang/defaults/hooks (the blocks
# inserted at `# {START}` / `# {END}` and the PIPELINE block of a pipeline step).
#
SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts")
HOOKS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "defaults", "hooks")
_TEMPLATE_KEY_RE = re.compile(r"@([A-Z][A-Z0-9_]*)@")


def template_dirs(scripts_dir=None) -> list[str]:
    """Folders searched for a script template, first found wins"""
    if not scripts_dir:
        dirs = []
    elif isinstance(scripts_dir, str | os.PathLike):
        dirs = [os.fspath(scripts_dir)]
    else:
        dirs = [os.fspath(d) for d in scripts_dir if d]
    return [*dirs, SCRIPTS_DIR, HOOKS_DIR]


def default_script(name, scripts_dir=None):
    """Read a script template (see template_dirs), empty if missing"""
    for folder in template_dirs(scripts_dir):
        try:
            with open(os.path.join(folder, name)) as fp:
                return fp.read()
        except OSError:
            continue
    return ""


def render_script(name, scripts_dir=None, **values):
    """Fill the @KEY@ placeholders of a script template (one pass: a value is never filled again)"""
    text = default_script(name, scripts_dir)
    return _TEMPLATE_KEY_RE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


#
# Job hooks and the `# {START}` / `# {END}` placeholders of the job scripts
#
# A script may contain a line `# {START}` and/or `# {END}` (each at most once, surrounding
# whitespace allowed). At submission bujang replaces them with its blocks, wrapped in markers:
#
#   # >>> bujang START (inserted at submit) >>>     BUJANG_JOB_ID / BUJANG_JOB_DIR, meta/, scontrol
#   ...                                             snapshot, proxy hook, EXIT trap (epilogue)
#   # <<< bujang START <<<
#   # >>> bujang END (inserted at submit) >>>       snapshot again, meta/end.txt
#   ...
#   # <<< bujang END <<<
#
# Without `# {START}` the START content goes after the shebang / #SBATCH header, in a HOOKS
# block. Pipeline steps also get a PIPELINE block (their BUJANG_PIPELINE_* environment).
# `template_form` turns a submitted script back into what the user wrote (START / END blocks
# become the placeholders again, HOOKS / PIPELINE blocks are removed), so templates never
# collect inserted code and a submitted script can be submitted again.
#
PLACEHOLDERS = ("START", "END")
BLOCK_NAMES = ("START", "END", "HOOKS", "PIPELINE")

_PLACEHOLDER_RE = re.compile(r"^([ \t]*)# \{(START|END)\}[ \t]*$")
# the arguments section of a script (README, Script arguments)
_ARGUMENTS_RE = re.compile(r"^#\s*-+\s*Arguments\s*$")
_OPEN_RE = re.compile(r"^([ \t]*)# >>> bujang (START|END|HOOKS|PIPELINE)\b(.*)>>>[ \t]*$")


class PlaceholderError(ValueError):
    """A script with an invalid use of the `# {START}` / `# {END}` placeholders (HTTP 400)"""


def _line(line):
    return line.rstrip("\r\n")


def _block_open(name, indent="", options=()):
    extra = "".join(f", {o}" for o in options)
    return f"{indent}# >>> bujang {name} (inserted at submit{extra}) >>>\n"


def _block_close(name, indent=""):
    return f"{indent}# <<< bujang {name} <<<\n"


def _block(name, body, indent="", options=()):
    if body and not body.endswith("\n"):
        body += "\n"
    return _block_open(name, indent, options) + body + _block_close(name, indent)


def _find_blocks(lines):
    """(start, end, name, indent, options) of the marked blocks, end inclusive"""
    blocks = []
    i = 0
    while i < len(lines):
        m = _OPEN_RE.match(_line(lines[i]))
        if m:
            indent, name, rest = m.group(1), m.group(2), m.group(3)
            close = f"# <<< bujang {name} <<<"
            for j in range(i + 1, len(lines)):
                if _line(lines[j]).strip() == close:
                    options = rest.strip().strip("()").split(",")[1:]
                    blocks.append((i, j, name, indent, [o.strip() for o in options]))
                    i = j
                    break
        i += 1
    return blocks


def has_bujang_blocks(script):
    return bool(_find_blocks((script or "").splitlines(keepends=True)))


def block_options(script, name):
    """Options written in the opening marker of a block (e.g. ["proxy"]), None without the block"""
    for _, _, block_name, _, options in _find_blocks((script or "").splitlines(keepends=True)):
        if block_name == name:
            return options
    return None


def restore_placeholders(script, keep=()):
    """START / END blocks back to their placeholder, the other blocks (HOOKS, PIPELINE) removed
    unless their name is in `keep`"""
    lines = (script or "").splitlines(keepends=True)
    out = []
    pos = 0
    for start, end, name, indent, _ in _find_blocks(lines):
        out.extend(lines[pos:start])
        if name in keep:
            out.extend(lines[start : end + 1])
        elif name in PLACEHOLDERS:
            eol = "\r\n" if lines[end].endswith("\r\n") else ("\n" if lines[end].endswith("\n") else "")
            out.append(f"{indent}# {{{name}}}{eol}")
        pos = end + 1
    out.extend(lines[pos:])
    return "".join(out)


def template_form(script):
    """The script as the user wrote it, without anything bujang inserted at submission"""
    return restore_placeholders(script)


def find_placeholders(script):
    """{name: line index} of the placeholders; PlaceholderError if one is repeated or out of order"""
    found = {}
    for i, line in enumerate((script or "").splitlines()):
        m = _PLACEHOLDER_RE.match(line)
        if not m:
            continue
        name = m.group(2)
        if name in found:
            raise PlaceholderError(
                f"'# {{{name}}}' appears more than once in the script (lines {found[name] + 1} and {i + 1}),"
                " it can be used at most once"
            )
        found[name] = i
    if "START" in found and "END" in found and found["END"] < found["START"]:
        raise PlaceholderError(
            f"'# {{END}}' (line {found['END'] + 1}) comes before '# {{START}}' (line {found['START'] + 1})"
        )
    return found


def check_placeholders(script):
    """Raise PlaceholderError for an invalid use of the placeholders (also in already expanded scripts)"""
    find_placeholders(restore_placeholders(script, keep=("PIPELINE",)))


def _header_end(lines):
    """Index of the first line after the leading shebang / #SBATCH header (comments and blank lines).

    It stops at a placeholder or a bujang block, so what is inserted after the header goes before them,
    and at the `# ---- Arguments` line, so it does not come between an argument and its comment.
    """
    idx = 0
    for i, line in enumerate(lines):
        text = _line(line)
        if _PLACEHOLDER_RE.match(text) or _OPEN_RE.match(text) or _ARGUMENTS_RE.match(text):
            break
        if text.strip() == "" or text.startswith("#"):
            idx = i + 1
        else:
            break
    return idx


def _after_header(script, text):
    """Insert `text` after the leading shebang / #SBATCH header so sbatch directives are still honored"""
    lines = script.splitlines(keepends=True)
    idx = _header_end(lines)
    head = "".join(lines[:idx])
    if head and not head.endswith("\n"):
        head += "\n"
    return head + text + "".join(lines[idx:])


def job_hooks(remote_dir, login_host=None, proxy=False, scripts_dir=None):
    """hook_proxy.sh (if `proxy`) and hook_epilogue.sh: the compute node runs epilogue.sh on the login
    node when the job exits (EXIT trap). The epilogue is best effort: it never changes the exit code."""
    values = dict(LOGIN_HOST=login_host or "${SLURM_SUBMIT_HOST}", JOB_DIR=remote_dir)
    if login_host == LOCAL:
        return render_script("hook_epilogue_local.sh", scripts_dir, **values)
    hook = ""
    if proxy:
        hook += render_script("hook_proxy.sh", scripts_dir, **values)
    hook += render_script("hook_epilogue.sh", scripts_dir, **values)
    return hook


# $BUJANG_WORKSPACE_DIR: <remote_folder>/../workspace/<run id>, next to the job folders (outside the
# synced remote folder): the files a run keeps on the cluster (code, data, environments), never synced
# back. The run id is the pipeline id for a pipeline step (its steps share it), the job id otherwise.
WORKSPACE = "workspace"
_PIPELINE_ID_RE = re.compile(r"^export BUJANG_PIPELINE_ID=(\S+)$", re.MULTILINE)


def workspace_dir(remote_dir, run_id):
    """The workspace of a run, from the folder of one of its jobs (<remote_folder>/<job id>)"""
    remote_folder = os.path.dirname(remote_dir.rstrip("/"))
    return f"{os.path.dirname(remote_folder.rstrip('/'))}/{WORKSPACE}/{run_id}"


def pipeline_id(script) -> str | None:
    """The pipeline id of a submitted pipeline step (its PIPELINE block), None for a job of its own"""
    m = _PIPELINE_ID_RE.search(script or "")
    return m.group(1) if m else None


def expand_placeholders(
    script, jr_job_id, remote_dir, hooks="", options=(), scripts_dir=None, fallback=True, run_id=None
):
    """Replace `# {START}` / `# {END}` with bujang's blocks (see above), idempotent.

    `hooks`: inserted at the end of the START content (proxy, EXIT trap). Without `# {START}`, the
    START content goes after the header in a HOOKS block when `fallback` or when there is an `# {END}`.
    `run_id`: names the workspace (the pipeline id of a step); None: the pipeline id of the script's
    PIPELINE block, else the job id.
    """
    script = restore_placeholders(script or "", keep=("PIPELINE",))
    found = find_placeholders(script)

    run_id = run_id or pipeline_id(script) or jr_job_id
    values = dict(JOB_ID=jr_job_id, JOB_DIR=remote_dir, WORKSPACE_DIR=workspace_dir(remote_dir, run_id))
    start = render_script("hook_start.sh", scripts_dir, **values) + hooks
    end = render_script("hook_end.sh", scripts_dir, **values)

    lines = script.splitlines(keepends=True)
    for name, body in (("END", end), ("START", start)):
        if name in found:
            i = found[name]
            indent = _PLACEHOLDER_RE.match(_line(lines[i])).group(1)
            text = _block(name, body, indent, options if name == "START" else ())
            if not lines[i].endswith("\n"):
                text = text[:-1]
            lines[i] = text
    script = "".join(lines)

    if "START" not in found and (fallback or "END" in found):
        script = _after_header(script, _block("HOOKS", start, options=options))
    return script


def inject_epilogue_hook(
    script, remote_dir, login_host=None, proxy=False, scripts_dir=None, jr_job_id=None, run_id=None
):
    """The final script of a slurm job: placeholders expanded, hooks at `# {START}` or after the header"""
    hooks = job_hooks(remote_dir, login_host, proxy, scripts_dir)
    return expand_placeholders(
        script,
        jr_job_id or os.path.basename(remote_dir.rstrip("/")),
        remote_dir,
        hooks=hooks,
        options=("proxy",) if proxy else (),
        scripts_dir=scripts_dir,
        run_id=run_id,
    )


def make_prologue(jr_job_id, remote_dir, user_prologue="", scripts_dir=None):
    """Script run on the login node (through ssh) that does setup then submits the job."""
    return render_script(
        "submit_prologue.sh", scripts_dir, JOB_ID=jr_job_id, JOB_DIR=remote_dir, USER_SCRIPT=user_prologue or ""
    )


def make_epilogue(jr_job_id, remote_dir, user_epilogue="", scripts_dir=None):
    """Script run on the login node, triggered from the compute node when the job ends."""
    return render_script(
        "submit_epilogue.sh", scripts_dir, JOB_ID=jr_job_id, JOB_DIR=remote_dir, USER_SCRIPT=user_epilogue or ""
    )


def pipeline_epilogue(step, log):
    """Appended to the epilogue of the slurm steps of a pipeline: log the end of the job in the
    pipeline log, with the end of stderr when it failed. Runs on the login node, in the job folder."""
    return f"""
# --- jobrunner pipeline log ---
__jr_log="$(eval echo {log})"
mkdir -p "$(dirname "$__jr_log")"
echo "$(date -Is) [{step}] slurm $BUJANG_SLURM_JOB_ID ended with exit code $BUJANG_EXIT_CODE" >> "$__jr_log"
if [ "$BUJANG_EXIT_CODE" != "0" ]; then
    tail -n 20 log.stderr 2>/dev/null | sed 's/^/    | /' >> "$__jr_log"
fi
"""
