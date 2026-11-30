"""`sweep` on a parallel group: kept through the run file, each job of the group gets its value"""

from bujang.server.pipeline import JobNode, Parallel
from bujang.server.service import _guess_sweep, _run_steps


def job(select, **env):
    return {"type": "job", "script": "run.sh", "profile": "p", "env": {"ARGS": select, **env}}


DEFINITION = {
    "type": "sequential",
    "name": "main",
    "jobs": [
        {"type": "job", "script": "prepare.sh", "profile": "p"},
        {
            "type": "parallel",
            "name": "Runs",
            "sweep": "ARGS",
            "jobs": [
                job("--select bert-fp16"),
                {"type": "sequential", "name": "pair", "jobs": [job("--select llama"), job("")]},
            ],
        },
    ],
}


def test_parallel_keeps_sweep():
    node = JobNode.from_json(DEFINITION)
    runs = node.jobs[1]
    assert isinstance(runs, Parallel) and runs.sweep == "ARGS"
    assert runs.__json__()["sweep"] == "ARGS"
    assert "sweep" not in Parallel(name="x").__json__()


def test_run_steps_sweep_values():
    steps = _run_steps(DEFINITION)
    # the job outside the group has none, nested jobs use the nearest sweep, an empty value is none
    assert [s.get("sweep") for s in steps] == [None, "--select bert-fp16", "--select llama", None]
    # the definition itself is left untouched
    assert "sweep" not in DEFINITION["jobs"][1]["jobs"][0]


def test_guess_sweep_without_key():
    group = {"type": "parallel", "name": "g", "jobs": [job("--select a", SAME="1"), job("--select b", SAME="1")]}
    assert _guess_sweep(group) == "ARGS"
    assert [s.get("sweep") for s in _run_steps(group)] == ["--select a", "--select b"]
    assert {s["sweep_key"] for s in _run_steps(group)} == {"ARGS"}
    # a value repeats, a job lacks it, a single job, a nested group: no guess
    assert _guess_sweep({"type": "parallel", "name": "g", "jobs": [job("x"), job("x")]}) is None
    assert _guess_sweep({"type": "parallel", "name": "g", "jobs": [job("x"), job("")]}) is None
    assert _guess_sweep({"type": "parallel", "name": "g", "jobs": [job("x")]}) is None
    assert _guess_sweep(DEFINITION["jobs"][1]) is None
    # an explicit sweep wins over the guess
    explicit = {**group, "sweep": "SAME"}
    assert [s.get("sweep") for s in _run_steps(explicit)] == ["1", "1"]
