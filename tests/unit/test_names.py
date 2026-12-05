"""bujang.names: what bujang refuses as a name or an input, and the ids it derives"""

from __future__ import annotations

import pytest

from bujang import names
from bujang.server import slurm as S

JOB = {"type": "job", "script": "train.sh", "profile": "1-gpu"}


@pytest.mark.parametrize("name", ["train.sh", "1x8xB200-24h", "a@b+c=d,e"])
def test_check_name_ok(name):
    assert names.check_name(name) == name


@pytest.mark.parametrize("name", ["", " a", "a/b", "../x", ".hidden", "a b", "a\nb", "x" * 101, None, 3])
def test_check_name_refused(name):
    with pytest.raises(names.InvalidName):
        names.check_name(name)


@pytest.mark.parametrize("ref", ["train.sh", "mila/train.sh", "myrepo:train.sh", "myrepo:mila/train.sh"])
def test_check_ref_ok(ref):
    assert names.check_ref(ref, extensions=(".sh",)) == ref


@pytest.mark.parametrize("ref", ["a/b/c.sh", "a:b:c.sh", "../x.sh", "mila/", ":x.sh", "x.py", "mila/ x.sh"])
def test_check_ref_refused(ref):
    with pytest.raises(names.InvalidName):
        names.check_ref(ref, extensions=(".sh",))


@pytest.mark.parametrize("name", ["sweep", "myrepo:sweep", "mnist.v2"])
def test_pipeline_name_ok(name):
    assert names.check_pipeline_name(name) == name


@pytest.mark.parametrize("name", ["mila/sweep", "a/b", "sweep.json", "../sweep", "my sweep", "a:b:c"])
def test_pipeline_name_is_a_file_name(name):
    with pytest.raises(names.InvalidName):
        names.check_pipeline_name(name)


def test_check_pipeline():
    ok = {"type": "sequential", "name": "train then eval", "jobs": [JOB, {**JOB, "env": {"LR": 0.1}}]}
    assert names.check_pipeline({"type": "pipeline", "name": "p", "definition": ok})
    bad = [
        {"type": "nope"},
        {"type": "sequential", "jobs": []},
        {"type": "job", "script": "a/b/c.sh"},
        {"type": "job", "script": "x.sh", "env": {"A; rm -rf ~": "1"}},
        {"type": "job", "script": "x.sh", "env": {"A": "1\nrm -rf ~"}},
        {"type": "job", "script": "x.sh", "cluster": "mila/x"},
        {"type": "parallel", "jobs": [JOB, "train.sh"]},
    ]
    for node in bad:
        with pytest.raises(names.InvalidName):
            names.check_pipeline(node)


def test_check_job_name_and_args():
    assert names.check_job_name(None) is None and names.check_job_name("mnist.train") == "mnist.train"
    for bad in ("a/b", "a b", "$(x)", "x" * 65):
        with pytest.raises(names.InvalidName):
            names.check_job_name(bad)
    assert names.check_sbatch_args(["--time=1:00:00"]) == ["--time=1:00:00"]
    for bad in ("--time=1", ["time=1"], ["--a\n--b"]):
        with pytest.raises(names.InvalidName):
            names.check_sbatch_args(bad)


@pytest.mark.parametrize(
    "text, part",
    [("mila/mnist", "mila_mnist"), ("myrepo:sweep", "myrepo_sweep"), ("Nightly run!", "Nightly_run"),
     ("../..", "job"), ("", "job"), ("a.b-c_d", "a.b-c_d")],
)  # fmt: skip
def test_id_part(text, part):
    assert names.id_part(text) == part


def test_job_ids_never_hold_a_path():
    for name in ("mila/mnist", "../../etc", "a b;rm", "myrepo:x"):
        job_id = S.generate_unique_job_name({"job_name": name})
        assert names.JOB_NAME.match(job_id), job_id


def test_routes_refuse_bad_names(tmp_path):
    from test_examples import _bujang

    bujang = _bujang(tmp_path, plugins=[], clusters={"alpha": {}})
    definition = {"type": "job", "script": "hello_world.sh", "profile": "example-cpu"}
    for name in ("alpha/p", "a/b/c", "../p", "p.json", "my p"):
        out = bujang.pipeline_save({"name": name, "type": "pipeline", "definition": definition})
        assert isinstance(out, tuple) and out[1] == 400, (name, out)
    assert not {"p", "c", "my p"} & set(bujang.templates.list_pipelines())
    assert bujang.pipeline_save({"name": "p", "type": "pipeline", "definition": definition}) == {"status": "ok"}

    assert bujang.save_template({"name": "x/y/z.sh", "content": "#!/bin/bash\n"})[1] == 400
    assert bujang.save_profile({"name": "a/b", "sbatch_args": ["--time=1:00"]})[1] == 400
    assert bujang.save_profile({"name": "ok", "sbatch_args": ["--time=1:00\n--x"]})[1] == 400
    assert bujang.submit({"cluster": "alpha", "script": "x", "job_name": "a/b"})[1] == 400
    assert bujang.run_pipeline_definition({"type": "job", "script": "a/b/c.sh"})[1] == 400


def test_old_pipeline_with_a_slash_in_its_name_gets_clean_ids(tmp_path):
    """A pipeline saved before the check, its file still named "alpha/mnist": the ids stay flat"""
    from test_examples import FakeScheduler, _bujang

    from bujang.server.pipeline import JobNode

    bujang = _bujang(tmp_path, plugins=[], clusters={"alpha": {}})
    pipeline = JobNode.from_json(
        {
            "type": "pipeline",
            "name": "alpha/mnist run",
            "definition": {"type": "job", "script": "common/hello_world.sh", "profile": "example-cpu"},
        }
    )
    pipeline.job_id = S.generate_unique_job_name({"job_name": names.id_part(pipeline.name)})
    scheduler = FakeScheduler(bujang)
    pipeline.schedule(scheduler)
    assert names.JOB_NAME.match(pipeline.job_id)
    job_name = scheduler.slurm[0]["job_name"]
    assert job_name == "alpha_mnist_run.hello_world"
    assert "export BUJANG_PIPELINE_NAME='alpha/mnist run'" in scheduler.slurm[0]["script"]


def test_profile_refs():
    for ref in ("1-gpu", "mila/1-gpu", "mila/a100/1-gpu", "myrepo:a100"):
        assert names.check_profile_ref(ref) == ref
    for ref in ("a/b/c/d", "../x", "mila//x", "a:b:c"):
        with pytest.raises(names.InvalidName):
            names.check_profile_ref(ref)


def test_shipped_pipelines_pass_the_check():
    import json

    from test_examples import _all_pipelines

    paths = _all_pipelines()
    assert paths
    for path in paths:
        names.check_pipeline(json.loads(path.read_text()), str(path.name))
