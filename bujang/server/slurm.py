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

import os
import uuid
from dataclasses import dataclass

import yaml


@dataclass
class ClusterContext:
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
    # Public hostname of the login node, informational
    login: str = None


def clusters_from_dict(
    definitions: dict, base_dir: str | None = None, workdir: str | None = None
) -> dict[str, ClusterContext]:
    """Build the cluster registry from {name: spec}; `nodes` is a dict or a yaml file relative to base_dir.

    A cluster without `remote_folder` keeps its job folders in `workdir`.
    """
    clusters = {}
    for name, spec in (definitions or {}).items():
        spec = dict(spec)

        nodes = spec.pop("nodes", None) or {}
        if isinstance(nodes, str):
            path = nodes if os.path.isabs(nodes) or base_dir is None else os.path.join(base_dir, nodes)
            with open(path) as fp:
                nodes = yaml.safe_load(fp) or {}

        clusters[name] = ClusterContext(
            name=name,
            ssh=spec.get("ssh", name),
            remote_folder=spec.get("remote_folder") or workdir or "~/scratch/bujang",
            local_folder=spec.get("local_folder", "."),
            config=nodes,
            login=spec.get("login"),
            login_host=spec.get("login_host"),
            proxy=bool(spec.get("proxy", False)),
        )
    return clusters


def load_clusters(path, workdir=None) -> dict[str, ClusterContext]:
    """Build the cluster registry from a clusters.yaml"""
    with open(path) as fp:
        definitions = yaml.safe_load(fp) or {}
    return clusters_from_dict(definitions, os.path.dirname(path), workdir)


# final states of the ssh steps (meta/state written by their runner)
SSH_FINAL_STATES = ("COMPLETED", "FAILED", "DEPENDENCY_FAILED")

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
        return f"{from_job_id[:-9]}_{unique_id}"

    if job_data is not None:
        # If a job name is provided, use that and add a unique identifier
        if job_name := job_data.get("job_name", None):
            return f"{job_name}_{unique_id}"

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


def cluster_chunk_profiles(clusters: dict[str, ClusterContext]):
    """Profiles built from the node types of the clusters (the `nodes` of each cluster).

    Each chunk is a preconfigured slurm request for one node type of a cluster.
    """
    profiles = []
    for cluster_name, ctx in clusters.items():
        for node in (ctx.config or {}).get("nodes", []):
            gpus = ", ".join(
                f"{g.get('count', 1)}x {g['name']} {g['ram']}GB" if "ram" in g else f"{g.get('count', 1)}x {g['name']}"
                for g in node.get("gpu", [])
            )
            description = " - ".join(x for x in (node["name"], gpus, node.get("notes")) if x)

            for chunk in node.get("chunks", []):
                # "--key value" -> "--key=value" so the arguments parse like the others
                args = [
                    "=".join(a.split(None, 1)) if a.startswith("--") and " " in a else a for a in chunk.get("slurm", [])
                ]
                profiles.append(
                    {
                        "name": chunk["name"],
                        "cluster": cluster_name,
                        "node": node["name"],
                        "description": description,
                        "sbatch_args": args,
                        "parsed_args": parse_sbatch_args(args),
                        # "slurm" (sbatch) or "ssh" (run over ssh on one of `hosts`, outside of slurm)
                        "executor": chunk.get("executor", "slurm"),
                        "hosts": chunk.get("hosts", []),
                    }
                )
    return profiles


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
# Scripts shipped with bujang (bujang/scripts), filled with @KEY@ values
#
SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts")


def default_script(name, scripts_dir=None):
    """Read a script template, empty if missing"""
    try:
        with open(os.path.join(scripts_dir or SCRIPTS_DIR, name)) as fp:
            return fp.read()
    except OSError:
        return ""


def render_script(name, scripts_dir=None, **values):
    """Fill the @KEY@ placeholders of a script template"""
    text = default_script(name, scripts_dir)
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    return text


def _after_header(script, text):
    """Insert `text` after the leading shebang / #SBATCH header so sbatch directives are still honored"""
    lines = script.splitlines(keepends=True)
    idx = 0
    for i, line in enumerate(lines):
        if line.strip() == "" or line.startswith("#"):
            idx = i + 1
        else:
            break
    return "".join(lines[:idx]) + text + "".join(lines[idx:])


def inject_epilogue_hook(script, remote_dir, login_host=None, proxy=False, scripts_dir=None):
    """Make the compute node ssh back to the login node to run epilogue.sh on exit.

    The hooks (hook_proxy.sh, hook_epilogue.sh) are inserted after the leading
    shebang/#SBATCH header so sbatch directives are still honored. The epilogue
    is best effort: it never changes the job exit code.
    """
    values = dict(
        LOGIN_HOST=login_host or "${SLURM_SUBMIT_HOST}",
        JOB_DIR=remote_dir,
    )
    hook = ""
    if proxy:
        hook += render_script("hook_proxy.sh", scripts_dir, **values)
    hook += render_script("hook_epilogue.sh", scripts_dir, **values)
    return _after_header(script, hook)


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
echo "$(date -Is) [{step}] slurm $JR_SLURM_JOB_ID ended with exit code $JR_EXIT_CODE" >> "$__jr_log"
if [ "$JR_EXIT_CODE" != "0" ]; then
    tail -n 20 log.stderr 2>/dev/null | sed 's/^/    | /' >> "$__jr_log"
fi
"""
