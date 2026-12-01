"""The Sweep dialog of the submit page (ui/src/views/SweepDialog.tsx): what it saves schedules.

It saves the script (`<cluster>/<name>.sh`), the profile (`<name>` on the cluster) and a pipeline
whose parallel jobs name them as `<name>.sh` and `<cluster>/<name>`. KEEP IN SYNC with the dialog.
"""

from test_examples import FakeScheduler, _bujang, _schedule

SCRIPT = """#!/bin/bash
#SBATCH --time=0:10:00
#
# a job to sweep

# ---- Arguments
# learning rate
export LR=0.1
# batch size
export BS=32

# {START}
set -euo pipefail
echo "lr=$LR bs=$BS"
# {END}
"""


def test_sweep_dialog_files_schedule(tmp_path):
    bujang = _bujang(tmp_path, plugins=[], clusters={"alpha": {}})
    name, cluster = "train_sweep", "alpha"
    envs = [{"LR": lr, "BS": "32"} for lr in ("0.1", "0.01")]

    assert bujang.save_template({"name": f"{cluster}/{name}.sh", "content": SCRIPT})["success"]
    assert bujang.save_profile({"name": name, "cluster": cluster, "sbatch_args": ["--cpus-per-task=2"]})["success"]
    pipeline = {
        "name": name,
        "type": "pipeline",
        "definition": {
            "type": "parallel",
            "name": "sweep",
            "label": f"{name} LR={{LR}}",
            "jobs": [
                {"type": "job", "script": f"{name}.sh", "profile": f"{cluster}/{name}", "env": env} for env in envs
            ],
        },
        "job_id": None,
    }
    assert bujang.pipeline_save(pipeline) == {"status": "ok"}

    _, scheduler = _schedule(bujang, name)
    assert isinstance(scheduler, FakeScheduler)
    assert [s["cluster"] for s in scheduler.slurm] == [cluster, cluster]
    assert all("--cpus-per-task=2" in s["sbatch_args"] for s in scheduler.slurm)
    # no dependency between them, each with its own value
    assert [s["dependency"] for s in scheduler.slurm] == [[], []]
    for submitted, env in zip(scheduler.slurm, envs):
        assert f"\nexport LR={env['LR']}\n" in submitted["script"]


def test_sweep_dialog_steps_schedule(tmp_path):
    """Arguments put in steps: a sequential pipeline, step 1 one job (PREPARE=1), step 2 a parallel group of
    the swept values (PREPARE back to its value of the other steps), each job with the profile picked for it"""
    bujang = _bujang(tmp_path, plugins=[], clusters={"alpha": {}})
    name, cluster = "train_sweep", "alpha"
    script = SCRIPT.replace("export BS=32\n", "export BS=32\nexport PREPARE=0\n")

    assert bujang.save_template({"name": f"{cluster}/{name}.sh", "content": script})["success"]
    assert bujang.save_profile({"name": name, "cluster": cluster, "sbatch_args": ["--cpus-per-task=2"]})["success"]
    assert bujang.save_profile({"name": "gpu", "cluster": cluster, "sbatch_args": ["--gres=gpu:1"]})["success"]
    job = {"type": "job", "script": f"{name}.sh"}
    pipeline = {
        "name": name,
        "type": "pipeline",
        "definition": {
            "type": "sequential",
            "name": "main",
            "jobs": [
                {**job, "profile": f"{cluster}/{name}", "env": {"LR": "0.1", "BS": "32", "PREPARE": "1"}},
                {
                    "type": "parallel",
                    "name": "LR_BS",
                    "label": f"{name} LR={{LR}} BS={{BS}}",
                    "jobs": [
                        {**job, "profile": f"{cluster}/gpu", "env": {"LR": lr, "BS": bs, "PREPARE": "0"}}
                        for lr in ("0.1", "0.01")
                        for bs in ("32", "64")
                    ],
                },
            ],
        },
        "job_id": None,
    }
    assert bujang.pipeline_save(pipeline) == {"status": "ok"}

    _, scheduler = _schedule(bujang, name)
    prepare, *train = scheduler.slurm
    assert len(train) == 4
    assert "\nexport PREPARE=1\n" in prepare["script"]
    assert "--cpus-per-task=2" in prepare["sbatch_args"]
    assert prepare["dependency"] == []
    for submitted in train:
        assert "\nexport PREPARE=0\n" in submitted["script"]
        assert "--gres=gpu:1" in submitted["sbatch_args"]
        # every training job waits on the preparation only
        assert len(submitted["dependency"]) == 1
