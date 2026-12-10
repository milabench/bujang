"""Pipelines: trees of slurm and ssh jobs submitted at once, with their dependencies."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field

from ..constant import AFTER_OK
from ..names import id_part
from .slurm import _after_header, _block, render_script, restore_placeholders

#
# A pipeline is a tree of jobs: sequential nodes chain their children, parallel nodes
# run them side by side. Every job runs with a profile, which picks its cluster and how it runs:
#
#   slurm   submitted with sbatch, chained with --dependency=afterok:<ids>
#   ssh     run outside of Slurm on a node of the cluster (data mover with internet access),
#           by a runner detached on the login node.
#
# Mixing both:
#   slurm -> ssh    the runner waits for the slurm jobs (sacct) before running the script
#   ssh -> slurm    the slurm job is submitted with --hold, the runner releases it on success
#                   and cancels it on failure
#   ssh -> ssh      the runner waits for the state file of the previous step
#
# The whole pipeline is submitted at once, bujang does not need to stay up.
#


@dataclass
class SshStep:
    """An ssh job waiting to be launched, once all the jobs that depend on it are known"""

    job: Job
    cluster: str
    host: str
    script: str
    job_name: str
    jr_job_id: str
    remote_dir: str
    # step label (0.install) and pipeline.log of the run, on the cluster
    step: str = ""
    log: str = ""
    slurm_deps: list = field(default_factory=list)
    ssh_deps: list = field(default_factory=list)
    # held slurm jobs to release when this step succeeds: (slurm id, folders of the other
    # ssh steps that hold the same job). The last step to complete releases it.
    release: list = field(default_factory=list)


@dataclass
class Dep:
    """Something a job has to wait for"""

    cluster: str
    slurm_id: str = None
    step: SshStep = None
    # step label of the job, for the log
    label: str = ""


class Scheduler:
    """What the pipeline needs from the job runner, implemented by bujang.server.service"""

    def profile(self, key) -> dict: ...
    def script(self, name) -> str: ...
    def reserve(self, cluster, job_name) -> tuple[str, str]: ...
    def submit_slurm(self, data) -> dict: ...
    def submit_ssh(self, data) -> dict: ...
    def cancel(self, cluster, slurm_ids): ...
    def pipeline_log(self, cluster, run_id) -> str:
        """pipeline.log of the run on the cluster"""
        ...

    def on_submitted(self, pipeline):
        """Every job is known, the ssh steps are about to start"""
        ...


def _with_pipeline_env(script, pipeline, job, log, scripts_dir=None):
    """Let the steps of a run find each other: they share BUJANG_PIPELINE_ID (e.g. a work folder on scratch).
    The step also logs its start in the pipeline log.

    Inserted after the shebang / #SBATCH header so sbatch directives are still honored, in a
    PIPELINE block (removed again by slurm.template_form). Its content is the hook_pipeline.sh template
    (bujang/defaults/hooks, see slurm.template_dirs).
    """
    env = render_script(
        "hook_pipeline.sh",
        scripts_dir,
        PIPELINE_ID=pipeline.job_id,
        PIPELINE_NAME=shlex.quote(str(pipeline.name)),
        PIPELINE_STEP=job.step,
        PIPELINE_LOG=log,
    )
    if env and not env.endswith("\n"):
        env += "\n"
    for key in job.env or {}:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise RuntimeError(f"Invalid environment variable name: {key}")
    # a PIPELINE block of a script taken from a submitted step is replaced, not repeated
    script = restore_placeholders(script, keep=("START", "END", "HOOKS"))
    # "env" of the job in the pipeline definition: the same script with other settings. An argument
    # of the script (its `export NAME=CONSTANT` line) gets the new value in place, as the UI form does,
    # since the script would overwrite an exported value; the other names are exported before it.
    script, others = set_arguments(script, job.env or {})
    for key, value in others.items():
        env += f"export {key}={shlex.quote(str(value))}\n"
    return _after_header(script, _block("PIPELINE", env))


def _argument_re(name):
    """The `export NAME=CONSTANT` lines of `name`: constant values only, as parseExportVariables in
    ui/src/views/JobSubmit.tsx (a value with `$` is derived, not an argument)"""
    return re.compile(rf"^([ \t]*export[ \t]+{re.escape(name)}[ \t]*=[ \t]*)[^$\n\r]*(?=\r?$)", re.MULTILINE)


def set_arguments(script, values):
    """Set the arguments of `script` (`export NAME=CONSTANT` lines) to `values`.

    Returns the new script and the values that are not arguments of the script.
    """
    others = {}
    for key, value in values.items():
        quoted = shlex.quote(str(value))
        script, count = _argument_re(key).subn(lambda m: m.group(1) + quoted, script)
        if not count:
            others[key] = value
    return script, others


LABEL_VAR = "BUJANG_JOB_LABEL"
_ARGUMENTS_RE = re.compile(
    r"^[ \t]*export[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*([^$\n\r]*?)[ \t]*\r?$", re.MULTILINE
)
_LABEL_FIELD_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
LABEL_MAX = 200


def script_arguments(script) -> dict[str, str]:
    """The arguments of `script` (`export NAME=CONSTANT` lines, see `_argument_re`) read as the UI does
    (parseExportVariables, docs/UserGuide/scripts.rst): trimmed, one pair of outer quotes removed, nothing else
    unquoted. The last line of a name wins, as in the shell."""
    out = {}
    for name, raw in _ARGUMENTS_RE.findall(script or ""):
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[name] = value
    return out


def resolve_label(script, template=None) -> tuple[str, str | None]:
    """The label of a job: `template` (given at submission, or by the pipeline node), else the script's
    `export BUJANG_JOB_LABEL="train lr={LR}"` argument; `{NAME}` is replaced by the value of the argument NAME
    (an unknown name is kept as is). Returns the script with BUJANG_JOB_LABEL set to the resolved label (the
    line replaced, or added after the header), so $BUJANG_JOB_LABEL is the label in the job, and the label
    (None without one)."""
    args = script_arguments(script)
    template = template or args.get(LABEL_VAR)
    if not template:
        return script, None
    label = _LABEL_FIELD_RE.sub(lambda m: args.get(m.group(1), m.group(0)), str(template))
    label = " ".join(label.split())[:LABEL_MAX]
    if not label:
        return script, None
    script, missing = set_arguments(script, {LABEL_VAR: label})
    if missing:
        script = _after_header(script, f"export {LABEL_VAR}={shlex.quote(label)}\n")
    return script, label


def script_label(template) -> str | None:
    """The display name of a job without a label: the name of its script ("myrepo:mila/train.sh" -> "train")"""
    if not isinstance(template, str) or not template.strip():
        return None
    stem = os.path.splitext(template.rpartition(":")[2].rpartition("/")[2])[0].strip()
    return stem[:LABEL_MAX] or None


def inherit_labels(node, label=None):
    """Give the jobs under a node the `label` of their nearest group (parallel / sequential) that has
    one; a job's own label wins. Group labels are templates too, resolved with each job's arguments."""
    own = getattr(node, "label", None)
    if isinstance(node, Job):
        node.parent_label = label
        return
    for child in getattr(node, "jobs", ()):
        inherit_labels(child, own or label)


class JobNode:
    def gen(self, scheduler, pipeline, deps):
        """Submit the jobs of this node after `deps`, returns what the next node has to wait for"""
        raise NotImplementedError()

    @staticmethod
    def from_json(data):
        data = dict(data)

        def make_jobs(data):
            return [JobNode.from_json(job) for job in data.pop("jobs")]

        match data.pop("type"):
            case "job":
                return Job(**data)
            case "parallel":
                return Parallel(*make_jobs(data), **data)
            case "sequential":
                return Sequential(*make_jobs(data), **data)
            case "pipeline":
                return Pipeline(job_definition=JobNode.from_json(data.pop("definition")), **data)
            case unknown_type:
                raise RuntimeError(f"Unknown type: {unknown_type}")


class Pipeline:
    """The job runner define a dependency between jobs and schedule them to slurm.
    It is able to launch a job on the cluster.

    Its most interesting feature is being able to track which job failed and which were successful
    and only trigger the failed one.

    To do so it simply iterate over the job tree and mark the one failed to retry and skip the successful ones.

    The pipeline runs alterate the folder structure to make the output fs reflect the job dependencies

    """

    def __init__(self, name, job_definition, job_id=None, description=None, experiment=None, project=None):
        self.definition: JobNode = job_definition
        self.name = name
        # free text shown with the pipeline (what it does, what to change)
        self.description = description
        # experiment the run and its jobs belong to (experiments/<experiment>/), given when it is run
        self.experiment = experiment
        # registered project of the run and its jobs (projects/<project>/, linked into its repository)
        self.project = project

        # A pipeline run is something only known to the job runner and as such does not have Slurm Job ID
        # But it has a jobs id
        self.job_id = job_id

        # filled while scheduling
        self.ssh_steps: list[SshStep] = []
        self.submitted: list[Dep] = []
        # the label of a group reaches its jobs
        inherit_labels(self.definition)

    def output_dir(self, root):
        return os.path.join(root, self.name)

    def schedule(self, scheduler: Scheduler):
        """Submit every job of the pipeline. On failure, cancel what was already submitted."""
        # label the steps first, the jobs log under their label
        for path, job in self.step_links():
            job.step = "/".join(path)

        try:
            self.definition.gen(scheduler, self, [])
            scheduler.on_submitted(self)

            # ssh steps are launched last, once the held jobs they have to release are known
            for step in self.ssh_steps:
                result = scheduler.submit_ssh(
                    {
                        "cluster": step.cluster,
                        "host": step.host,
                        "script": step.script,
                        "job_name": step.job_name,
                        "jr_job_id": step.jr_job_id,
                        "slurm_deps": step.slurm_deps,
                        "ssh_deps": step.ssh_deps,
                        "release": [f"{job_id}:{','.join(others)}" for job_id, others in step.release],
                        "pipeline_step": step.step,
                        "pipeline_log": step.log,
                        "pipeline_id": self.job_id,
                        "experiment": self.experiment,
                        "project": self.project,
                    }
                )
                if not result.get("success"):
                    raise RuntimeError(f"Failed to start {step.job_name}: {result.get('error')}")
        except Exception:
            by_cluster = {}
            for dep in self.submitted:
                by_cluster.setdefault(dep.cluster, []).append(dep.slurm_id)
            for cluster, ids in by_cluster.items():
                scheduler.cancel(cluster, ids)
            raise

    def step_links(self) -> list[tuple[tuple[str, ...], Job]]:
        """Path of every job inside the pipeline folder, following the job tree.

        Steps are prefixed by their position so `ls` shows them in order:

            0.install
            1.runs/0.runA
            1.runs/1.runB
            2.report
        """

        def label(node, index):
            if isinstance(node, Job):
                name = os.path.splitext(os.path.basename(node.script))[0]
            else:
                name = node.name
            return f"{index}." + re.sub(r"[^A-Za-z0-9._-]", "_", name or "step")

        def walk(node, prefix):
            for i, child in enumerate(node.jobs):
                path = prefix + (label(child, i),)
                if isinstance(child, Job):
                    yield path, child
                else:
                    yield from walk(child, path)

        if isinstance(self.definition, Job):
            return [((label(self.definition, 0),), self.definition)]
        return list(walk(self.definition, ()))

    def rerun(self) -> Pipeline:
        # traverse the job definition and create a new one
        pass

    def __json__(self):
        data = {"type": "pipeline", "definition": self.definition.__json__(), "job_id": self.job_id, "name": self.name}
        if self.description:
            data["description"] = self.description
        if self.experiment:
            data["experiment"] = self.experiment
        if self.project:
            data["project"] = self.project
        return data


class Job(JobNode):
    def __init__(self, script, profile, job_id=None, slurm_jobid=None, **extra):
        self.script = script
        self.profile = profile
        self.job_id = job_id
        self.slurm_jobid = slurm_jobid
        # set when scheduled
        self.cluster = extra.get("cluster")
        self.executor = extra.get("executor")
        self.host = extra.get("host")
        self.step = extra.get("step")
        # labels of the steps it waits on, and whether it is held by an ssh step
        self.after = extra.get("after") or []
        self.held = extra.get("held", False)
        # environment variables exported before the script runs
        self.env = extra.get("env") or {}
        # slurm steps: SOCKS proxy to the login node (internet on the compute node).
        # None: the cluster's `proxy` setting
        self.proxy = extra.get("proxy")
        # label template of the job ("train lr={LR}"), else the one of its nearest group (inherit_labels),
        # else the script's BUJANG_JOB_LABEL
        self.label = extra.get("label")
        self.parent_label = None

    def output_dir(self, root):
        return os.path.join(root, self.job_id)

    def gen(self, scheduler, pipeline, deps):
        profile = scheduler.profile(self.profile)
        self.cluster = profile["cluster"]
        self.executor = profile.get("executor", "slurm")

        for dep in deps:
            if dep.cluster != self.cluster:
                raise RuntimeError(
                    f"{self.script} ({self.cluster}) cannot wait on a job of another cluster ({dep.cluster})"
                )

        slurm_deps = [dep.slurm_id for dep in deps if dep.slurm_id is not None]
        ssh_deps = [dep.step for dep in deps if dep.step is not None]
        self.after = [dep.label for dep in deps]
        self.held = bool(ssh_deps) and self.executor != "ssh"

        log = scheduler.pipeline_log(self.cluster, pipeline.job_id)
        script = _with_pipeline_env(
            scheduler.script(self.script), pipeline, self, log, getattr(scheduler, "scripts_dir", None)
        )
        # the label, resolved with the arguments of this step (its env applied): the submission
        # finds it in the script. The job name (id prefix, Slurm name) is the run and the script
        script, label = resolve_label(script, self.label or self.parent_label)
        # only [A-Za-z0-9._-]: "mila/mnist" or "myrepo:mila/train.sh" would make nested / odd folders
        stem = os.path.splitext(self.script.rpartition(":")[2].rpartition("/")[2])[0]
        job_name = f"{id_part(pipeline.name, 'pipeline', 40)}.{id_part(stem, 'step', 23)}"

        if self.executor == "ssh":
            hosts = profile.get("hosts") or []
            if not hosts:
                raise RuntimeError(f"Profile {self.profile} has no hosts")
            # spread the steps over the available nodes
            self.host = hosts[len(pipeline.ssh_steps) % len(hosts)]

            self.job_id, remote_dir = scheduler.reserve(self.cluster, job_name)
            step = SshStep(
                job=self,
                cluster=self.cluster,
                host=self.host,
                script=script,
                job_name=job_name,
                jr_job_id=self.job_id,
                remote_dir=remote_dir,
                slurm_deps=slurm_deps,
                ssh_deps=[s.remote_dir for s in ssh_deps],
                step=self.step,
                log=log,
            )
            pipeline.ssh_steps.append(step)
            return [Dep(cluster=self.cluster, step=step, label=self.step)]

        data = {
            "cluster": self.cluster,
            "script": script,
            "template": self.script,
            "job_name": job_name,
            "sbatch_args": list(profile.get("sbatch_args", [])),
            "dependency": [(AFTER_OK, job_id) for job_id in slurm_deps],
            "hold": bool(ssh_deps),
            "pipeline_step": self.step,
            "pipeline_id": pipeline.job_id,
            "experiment": pipeline.experiment,
            "project": pipeline.project,
            "pipeline_log": log,
        }
        if self.proxy is not None:
            data["proxy"] = bool(self.proxy)
        result = scheduler.submit_slurm(data)
        if not result.get("success") or not result.get("job_id"):
            raise RuntimeError(f"Failed to submit {job_name}: {result.get('error') or result.get('message')}")

        self.job_id = result["jr_job_id"]
        self.slurm_jobid = result["job_id"]

        dep = Dep(cluster=self.cluster, slurm_id=self.slurm_jobid, label=self.step)
        pipeline.submitted.append(dep)
        for step in ssh_deps:
            others = [s.remote_dir for s in ssh_deps if s is not step]
            step.release.append((self.slurm_jobid, others))
        return [dep]

    def __json__(self):
        return {
            "type": "job",
            "script": self.script,
            "profile": self.profile,
            "job_id": self.job_id,
            "slurm_jobid": self.slurm_jobid,
            "cluster": self.cluster,
            "executor": self.executor,
            "host": self.host,
            "step": self.step,
            "after": self.after,
            "held": self.held,
            "env": self.env,
            **({"proxy": self.proxy} if self.proxy is not None else {}),
            **({"label": self.label} if self.label else {}),
        }


class Sequential(JobNode):
    def __init__(self, *jobs, name="S", label=None):
        self.name = name
        self.job_id = None
        self.jobs = jobs
        # label template of the jobs under it (inherit_labels)
        self.label = label

    def output_dir(self, root):
        return os.path.join(root, self.name)

    def gen(self, scheduler, pipeline, deps):
        for job in self.jobs:
            deps = job.gen(scheduler, pipeline, deps)
        return deps

    def __json__(self):
        data = {"type": "sequential", "name": self.name, "jobs": [job.__json__() for job in self.jobs]}
        if self.label:
            data["label"] = self.label
        return data


class Parallel(JobNode):
    def __init__(self, *jobs, name="P", sweep=None, label=None):
        self.name = name
        self.jobs = jobs
        # label template of the jobs under it (inherit_labels)
        self.label = label
        # display only: the env variable that tells the children apart (ARGS, ...),
        # the UI names each job of the group by its value instead of its script
        self.sweep = sweep

    def output_dir(self, root):
        return os.path.join(root, self.name)

    def gen(self, scheduler, pipeline, deps):
        if not self.jobs:
            return deps

        # the next node waits for all the branches
        out = []
        for job in self.jobs:
            out.extend(job.gen(scheduler, pipeline, deps))
        return out

    def __json__(self):
        data = {"type": "parallel", "name": self.name, "jobs": [job.__json__() for job in self.jobs]}
        if self.sweep:
            data["sweep"] = self.sweep
        if self.label:
            data["label"] = self.label
        return data
