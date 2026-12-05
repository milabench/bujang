"""The label of a job: BUJANG_JOB_LABEL of its script, the `label` given at submission, or the one of its
pipeline group; resolved with the script arguments at submission."""

import json
import os

from bujang.server.pipeline import JobNode, resolve_label, script_arguments

SCRIPT = """#!/bin/bash
#SBATCH -N 1
# learning rate
export LR=0.01
export BATCH_SIZE="64"
export DATA=$HOME/data
export BUJANG_JOB_LABEL="train lr={LR} bs={BATCH_SIZE} {DATA} {NOPE}"
# {START}
echo "$BUJANG_JOB_LABEL"
"""


def test_script_arguments():
    args = script_arguments(SCRIPT)
    # constants only, one pair of outer quotes removed
    assert args["LR"] == "0.01" and args["BATCH_SIZE"] == "64"
    assert "DATA" not in args
    # as the UI reads them: a trailing comment is part of the value
    assert script_arguments("export A='x' # c\nexport B=\"run #1\"\n") == {"A": "'x' # c", "B": "run #1"}


def test_resolve_label_from_the_script():
    script, label = resolve_label(SCRIPT)
    # a derived or unknown name is kept as is
    assert label == "train lr=0.01 bs=64 {DATA} {NOPE}"
    # the job sees the resolved label
    assert "export BUJANG_JOB_LABEL='train lr=0.01 bs=64 {DATA} {NOPE}'" in script
    # resolving again changes nothing (rerun)
    assert resolve_label(script) == (script, label)


def test_resolve_label_given():
    script, label = resolve_label(SCRIPT, "lr {LR}")
    assert label == "lr 0.01" and "export BUJANG_JOB_LABEL='lr 0.01'" in script
    # no BUJANG_JOB_LABEL line: added after the #SBATCH header
    script, label = resolve_label("#!/bin/bash\n#SBATCH -N 1\nexport LR=1\n", "run\n{LR}")
    assert label == "run 1"
    assert script.splitlines()[2] == "export BUJANG_JOB_LABEL='run 1'"


def test_no_label():
    assert resolve_label("echo\n") == ("echo\n", None)
    assert resolve_label("export BUJANG_JOB_LABEL=\n")[1] is None


def test_group_labels_reach_their_jobs():
    node = JobNode.from_json(
        {
            "type": "pipeline",
            "name": "p",
            "definition": {
                "type": "parallel",
                "label": "train {LR}",
                "jobs": [
                    {"type": "job", "script": "a.sh", "profile": "x"},
                    {
                        "type": "sequential",
                        "label": "seq {LR}",
                        "jobs": [{"type": "job", "script": "b.sh", "profile": "x", "label": "own"}],
                    },
                ],
            },
        }
    )
    a, seq = node.definition.jobs
    b = seq.jobs[0]
    assert a.parent_label == "train {LR}"
    assert (b.label, b.parent_label) == ("own", "seq {LR}")
    # kept in pipeline.json
    assert node.definition.__json__()["label"] == "train {LR}"
    assert b.__json__()["label"] == "own"


def test_submit_names_the_job(bujang, runner):
    result = bujang.submit_slurm({"cluster": "alpha", "script": SCRIPT, "job_name": "train"})
    jr = result["jr_job_id"]
    # the job name names the job (id, Slurm name), the label is what the job list shows
    assert jr.startswith("train_") and len(jr) == len("train_") + 8
    uploads = {path.rsplit("/", 1)[1]: text for path, text in runner.uploads}
    assert "--job-name=train " in uploads["cmd.sh"]
    assert "export BUJANG_JOB_LABEL='train lr=0.01 bs=64 {DATA} {NOPE}'" in uploads["script.sbatch"]

    meta = os.path.join(bujang.jobs_folder, jr, "meta")
    assert open(os.path.join(meta, "label.txt")).read() == "train lr=0.01 bs=64 {DATA} {NOPE}\n"
    bujang.index_jobs(ids=[jr])
    listed = {j["name"]: j for j in bujang.persisted_limited()}
    assert listed[jr]["label"] == "train lr=0.01 bs=64 {DATA} {NOPE}"


def test_submit_with_a_label(bujang, runner):
    result = bujang.submit_slurm({"cluster": "alpha", "script": SCRIPT, "label": "given {BATCH_SIZE}", "job_name": "j"})
    assert result["jr_job_id"].startswith("j_")
    meta = os.path.join(bujang.jobs_folder, result["jr_job_id"], "meta")
    assert open(os.path.join(meta, "label.txt")).read() == "given 64\n"


def test_submit_without_a_label(bujang, runner):
    result = bujang.submit_slurm({"cluster": "alpha", "script": "echo\n", "job_name": "plain"})
    jr = result["jr_job_id"]
    assert jr.startswith("plain_")
    assert not os.path.exists(os.path.join(bujang.jobs_folder, jr, "meta", "label.txt"))


def test_submit_without_a_label_shows_the_script_name(bujang, runner):
    """No label given nor in the script: the job list shows the name of its script"""
    result = bujang.submit_slurm(
        {"cluster": "alpha", "script": "echo\n", "job_name": "plain", "template": "mila/train.sh"}
    )
    meta = os.path.join(bujang.jobs_folder, result["jr_job_id"], "meta")
    assert open(os.path.join(meta, "label.txt")).read() == "train\n"
    # a label still wins
    result = bujang.submit_slurm({"cluster": "alpha", "script": SCRIPT, "job_name": "j", "template": "mila/train.sh"})
    meta = os.path.join(bujang.jobs_folder, result["jr_job_id"], "meta")
    assert open(os.path.join(meta, "label.txt")).read().startswith("train lr=0.01")


def test_script_label():
    from bujang.server.pipeline import script_label

    assert script_label("train.sh") == "train"
    assert script_label("myrepo:mila/prepare_data.sbatch") == "prepare_data"
    assert script_label(None) is None and script_label("") is None


def test_ssh_step_label(bujang, runner):
    result = bujang.submit_ssh({"cluster": "alpha", "host": "dm1", "script": SCRIPT, "job_name": "mover"})
    assert result["jr_job_id"].startswith("mover_")
    meta = os.path.join(bujang.jobs_folder, result["jr_job_id"], "meta")
    assert open(os.path.join(meta, "label.txt")).read().startswith("train lr=0.01")


def test_pipeline_sweep_labels(bujang, runner):
    definition = {
        "type": "pipeline",
        "name": "pipe",
        "definition": {
            "type": "parallel",
            "name": "sweep",
            "label": "run lr={LR}",
            "jobs": [
                {"type": "job", "script": "run.sh", "profile": "one-gpu", "env": {"LR": "0.1"}},
                {"type": "job", "script": "run.sh", "profile": "one-gpu", "env": {"LR": "0.2"}},
            ],
        },
    }
    result = bujang.run_pipeline_definition(definition, wait=True)
    run_id = result["run_id"]
    assert bujang._pipeline_submissions[run_id]["status"] == "submitted", bujang._pipeline_submissions[run_id]
    run = json.load(open(os.path.join(bujang.run_folder(run_id), "pipeline.json")))
    ids = [s["job_id"] for s in run["definition"]["jobs"]]
    # named after the run and the script, the label tells them apart
    assert all(i.startswith("pipe.run_") for i in ids)
    labels = [open(os.path.join(bujang.jobs_folder, jr, "meta", "label.txt")).read().strip() for jr in ids]
    assert labels == ["run lr=0.1", "run lr=0.2"]
    # the steps of the run have them, next to the template
    steps = bujang.pipeline_run_status(run_id)["steps"]
    assert [s["job_label"] for s in steps] == labels
    # read again from the cache, and a job without a label has none
    assert [s["job_label"] for s in bujang.pipeline_run_status(run_id)["steps"]] == labels
    os.remove(os.path.join(bujang.jobs_folder, ids[0], "meta", "label.txt"))
    bujang._pipeline_status_cache.clear()
    assert ["job_label" in s for s in bujang.pipeline_run_status(run_id)["steps"]] == [False, True]
