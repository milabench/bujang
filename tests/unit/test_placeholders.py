"""`# {START}` / `# {END}` in job scripts: expansion at submission, marked blocks, template form."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from conftest import make_bujang

from bujang.server import slurm as S
from bujang.server.pipeline import Job, Pipeline, _with_pipeline_env
from bujang.server.sources import DEFAULTS_DIR

ROOT = Path(__file__).resolve().parents[2]
JOB = "train_ab12cd34"
DIR = f"~/scratch/bujang/{JOB}"

BOTH = """#!/bin/bash
#SBATCH --gpus=1

# ---- Arguments
export FOO={{ secrets.FOO }}

# {START}

set -ex
# --- Script
python train.py

# {END}
"""
ONLY_START = "#!/bin/bash\n#SBATCH -N 1\nexport A=1\n  # {START}  \necho run\n"
ONLY_END = "#!/bin/bash\n#SBATCH -N 1\necho run\n# {END}\n"
NEITHER = "#!/bin/bash\n#SBATCH -N 1\necho run\n"


def expand(script, proxy=False, **kwargs):
    return S.inject_epilogue_hook(script, DIR, "login-1", proxy=proxy, jr_job_id=JOB, **kwargs)


def inserted(script):
    """The lines bujang inserted (inside its marked blocks)"""
    lines = script.splitlines(keepends=True)
    return "".join("".join(lines[a : b + 1]) for a, b, *_ in S._find_blocks(lines))


def test_both_placeholders():
    out = expand(BOTH)
    assert "# {START}" not in out and "# {END}" not in out
    start = out.index("# >>> bujang START (inserted at submit) >>>")
    end = out.index("# >>> bujang END (inserted at submit) >>>")
    # what comes before # {START} (arguments, secrets) stays before it, set -x after it
    assert out.index("export FOO=") < start < out.index("# <<< bujang START <<<") < out.index("set -ex") < end
    block = out[start : out.index("# <<< bujang START <<<")]
    assert f"export BUJANG_JOB_ID={JOB}" in block and f'export BUJANG_JOB_DIR="$(eval echo {DIR})"' in block
    assert 'mkdir -p "$BUJANG_JOB_DIR/meta"' in block and "scontrol show job --json" in block
    assert block.index("scontrol") < block.index("trap __jr_epilogue EXIT")
    assert "jobrunner proxy" not in block
    assert "meta/end.txt" in out[end:] and "__jr_job_info" in out[end:]
    assert "bujang HOOKS" not in out
    assert S.template_form(out) == BOTH


def test_only_start_keeps_indent():
    out = expand(ONLY_START)
    assert "  # >>> bujang START" in out and "bujang END" not in out and "bujang HOOKS" not in out
    assert out.index("export A=1") < out.index("bujang START") < out.index("echo run")
    assert S.template_form(out) == ONLY_START.replace("# {START}  ", "# {START}")


def test_only_end_start_content_after_header():
    out = expand(ONLY_END)
    assert out.index("#SBATCH -N 1") < out.index("# >>> bujang HOOKS") < out.index("echo run")
    assert out.index("echo run") < out.index("# >>> bujang END")
    assert "export BUJANG_JOB_ID" in out.split("# <<< bujang HOOKS <<<")[0]
    assert S.template_form(out) == ONLY_END


def test_end_in_the_header_is_not_skipped():
    script = "#!/bin/bash\n#SBATCH -N 1\n# {END}\n"
    out = expand(script)
    assert out.index("bujang HOOKS") < out.index("bujang END")
    assert S.template_form(out) == script


def test_neither_is_the_previous_behaviour():
    out = expand(NEITHER)
    assert out.index("#SBATCH -N 1") < out.index("# >>> bujang HOOKS") < out.index("jobrunner epilogue")
    assert out.index("# <<< bujang HOOKS <<<") < out.index("echo run")
    assert "bujang START" not in out and "bujang END" not in out
    assert S.template_form(out) == NEITHER


@pytest.mark.parametrize("script", [BOTH, ONLY_START, ONLY_END, NEITHER])
@pytest.mark.parametrize("proxy", [False, True])
def test_idempotent(script, proxy):
    once = expand(script, proxy=proxy)
    assert expand(once, proxy=proxy) == once
    # an expanded script submitted as another job: blocks replaced, not repeated
    other = S.inject_epilogue_hook(once, "~/scratch/bujang/other_1", proxy=proxy, jr_job_id="other_1")
    assert other.count("trap __jr_epilogue EXIT") == 1 and JOB not in other
    assert S.template_form(other) == S.template_form(once)


def test_proxy_on_off():
    on, off = expand(BOTH, proxy=True), expand(BOTH, proxy=False)
    assert "# >>> bujang START (inserted at submit, proxy) >>>" in on
    assert on.index("jobrunner proxy") < on.index("trap __jr_epilogue EXIT") < on.index("# <<< bujang START")
    assert "jobrunner proxy" not in off
    assert S.block_options(on, "START") == ["proxy"] and S.block_options(off, "START") == []
    assert S.template_form(on) == S.template_form(off) == BOTH


@pytest.mark.parametrize(
    "script, message",
    [
        ("# {START}\n# {START}\n", "'# {START}' appears more than once"),
        ("echo\n  # {END}\n# {END} \n", "'# {END}' appears more than once"),
        ("# {END}\n# {START}\n", "comes before"),
    ],
)
def test_invalid_placeholders(script, message):
    with pytest.raises(S.PlaceholderError, match=message):
        expand(script)
    with pytest.raises(S.PlaceholderError):
        S.check_placeholders(script)


def test_lookalikes_are_not_placeholders():
    script = "#{START}\n# {START} x\necho '# {START}'\n"
    assert S.find_placeholders(script) == {}


def test_inserted_code_has_no_set_x():
    for proxy in (False, True):
        for script in (BOTH, ONLY_END, NEITHER):
            code = inserted(expand(script, proxy=proxy))
            assert "set -x" not in code and "set -ex" not in code and "set -o xtrace" not in code


#
# Every path that submits or reads back a script
#
def _uploaded(runner):
    return {path.rsplit("/", 1)[1]: text for path, text in runner.uploads}


def test_submit_expands(bujang, runner):
    result = bujang.submit_slurm(
        {"cluster": "beta", "script": BOTH.replace("{{ secrets.FOO }}", "{{ secrets.TOKEN }}")}
    )
    jr = result["jr_job_id"]
    script = _uploaded(runner)["script.sbatch"]
    assert f"export BUJANG_JOB_ID={jr}" in script and f"/scratch/bujang/{jr}" in script
    assert "(inserted at submit, proxy)" in script  # beta has proxy: true
    assert "export FOO=abcdefgh" in script


def test_submit_rejects_duplicates(bujang, runner):
    result = bujang.submit({"cluster": "alpha", "script": "# {START}\n# {START}\n"})
    assert result[1] == 400 and "more than once" in result[0]["error"]
    assert "more than once" in bujang.submit_slurm({"cluster": "alpha", "script": "# {END}\n# {END}\n"})["error"]
    assert runner.uploads == []


def test_ssh_step_expands_without_slurm_hooks(bujang, runner):
    bujang.submit_ssh({"cluster": "alpha", "host": "dm1", "script": ONLY_START, "jr_job_id": "dm_1"})
    script = _uploaded(runner)["script.sbatch"]
    assert "export BUJANG_JOB_ID=dm_1" in script and "trap __jr_epilogue" not in script
    runner.uploads.clear()
    bujang.submit_ssh({"cluster": "alpha", "host": "dm1", "script": NEITHER, "jr_job_id": "dm_2"})
    assert _uploaded(runner)["script.sbatch"] == NEITHER


def _submitted_job(bujang, runner, cluster="alpha", script=BOTH.replace("{{ secrets.FOO }}", "x")):
    """A submitted job whose folder came back to the local mirror"""
    result = bujang.submit_slurm({"cluster": cluster, "script": script, "job_name": "train"})
    jr = result["jr_job_id"]
    local = Path(bujang.jobs_folder) / jr
    for name, text in _uploaded(runner).items():
        (local / name).write_text(text)
    runner.uploads.clear()
    return jr, local


@pytest.mark.parametrize("cluster", ["alpha", "beta"])
def test_rerun_does_not_double_insert(bujang, runner, cluster):
    jr, local = _submitted_job(bujang, runner, cluster)
    with bujang.use_cluster(jr_job_id=jr):
        result = bujang.rerun(jr)
    assert result["success"], result
    new = (Path(bujang.jobs_folder) / result["jr_job_id"] / "script.sbatch").read_text()
    old = (local / "script.sbatch").read_text()
    assert new.count("trap __jr_epilogue EXIT") == 1 and new.count("# >>> bujang END") == 1
    assert f"export BUJANG_JOB_ID={result['jr_job_id']}" in new and jr not in new
    assert ("jobrunner proxy" in new) == (cluster == "beta") == ("jobrunner proxy" in old)
    assert S.template_form(new) == S.template_form(old)


def test_rerun_legacy_script(bujang, runner):
    """Jobs submitted before the marked blocks: the job folder is replaced in the old hooks"""
    jr, local = _submitted_job(bujang, runner)
    legacy = S.template_form((local / "script.sbatch").read_text()).replace("# {START}\n", "")
    legacy = S._after_header(legacy, S.job_hooks(f"~/scratch/bujang/{jr}"))
    (local / "script.sbatch").write_text(legacy)
    with bujang.use_cluster(jr_job_id=jr):
        result = bujang.rerun(jr)
    new = (Path(bujang.jobs_folder) / result["jr_job_id"] / "script.sbatch").read_text()
    assert new.count("trap __jr_epilogue EXIT") == 1 and result["jr_job_id"] in new and jr not in new


def test_job_script_template_and_raw(bujang, runner):
    jr, local = _submitted_job(bujang, runner)
    data = bujang.job_script(jr)
    assert data["raw_script"] == (local / "script.sbatch").read_text()
    assert data["script"] == BOTH.replace("{{ secrets.FOO }}", "x")


def test_save_template_restores_placeholders(bujang, runner):
    jr, local = _submitted_job(bujang, runner)
    raw = (local / "script.sbatch").read_text()
    assert bujang.save_template({"name": "alpha/saved.sh", "content": raw})["success"]
    saved = bujang.template_content("alpha/saved.sh")["content"]
    assert saved == BOTH.replace("{{ secrets.FOO }}", "x")
    result = bujang.save_template({"name": "alpha/bad.sh", "content": "# {END}\n# {END}\n"})
    assert result[1] == 400


def test_pipeline_block_round_trip():
    pipeline = Pipeline("pipe", Job("run.sh", "p"), job_id="run_1")
    job = Job("run.sh", "p", step="0.run", env={"MESSAGE": "hi there"})
    once = _with_pipeline_env(BOTH, pipeline, job, "~/log")
    assert _with_pipeline_env(once, pipeline, job, "~/log") == once
    assert once.index("#SBATCH") < once.index("# >>> bujang PIPELINE") < once.index("export FOO")
    out = expand(once)
    assert out.index("export BUJANG_PIPELINE_ID=run_1") < out.index("export BUJANG_JOB_ID")
    assert expand(out) == out
    assert S.template_form(out) == BOTH
    # without # {START}: the hooks after the header, before the pipeline block (as before)
    plain = expand(_with_pipeline_env(NEITHER, pipeline, job, "~/log"))
    assert plain.index("# <<< bujang HOOKS <<<") < plain.index("# >>> bujang PIPELINE")
    assert S.template_form(plain) == NEITHER


def test_pipeline_run_rejects_duplicates(bujang):
    (Path(bujang.config.cluster_scripts) / "alpha" / "dup.sh").write_text("# {START}\n# {START}\n")
    definition = {
        "type": "pipeline",
        "name": "p",
        "definition": {"type": "job", "script": "dup.sh", "profile": "one-gpu"},
    }
    result = bujang.run_pipeline_definition(definition)
    assert result[1] == 400 and "dup.sh" in result[0]["error"]


def test_scheduled_template_diff_ignores_inserted_blocks(tmp_path):
    bujang = make_bujang(tmp_path)
    template = Path(bujang.config.cluster_scripts) / "alpha" / "nightly.sh"
    template.write_text(BOTH)
    created, status = bujang.scheduled.create(
        {
            "name": "nightly",
            "cron_expression": "0 0 * * *",
            "cluster": "alpha",
            "script": expand(BOTH, proxy=True),
            "source_template": "alpha/nightly.sh",
        }
    )
    assert status == 201 and not created["outdated"]
    diff = bujang.scheduled.template_diff(created["_id"])
    # create() strips the script
    assert diff["current_script"] == BOTH.strip() and diff["latest_script"] == BOTH
    # a template file with inserted blocks (edited by hand) is not a change either
    template.write_text(expand(BOTH))
    assert bujang.scheduled.template_diff(created["_id"])["outdated"] is False
    bad = bujang.scheduled.create({"name": "x", "cron_expression": "0 0 * * *", "script": "# {START}\n# {START}\n"})
    assert bad[1] == 400


#
# The expanded examples are valid bash, and the blocks do what they say
#
def _examples():
    roots = [Path(DEFAULTS_DIR) / "scripts", ROOT / "contrib" / "bujang-mila" / "bujang_mila" / "config" / "scripts"]
    return sorted(p for root in roots for p in root.rglob("*.sh"))


@pytest.mark.parametrize("path", _examples(), ids=lambda p: p.name)
@pytest.mark.parametrize("proxy", [False, True])
def test_expanded_example_parses(path, proxy, tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    text = path.read_text()
    assert "# {START}" in text and "# {END}" in text
    out = expand(text, proxy=proxy)
    target = tmp_path / path.name
    target.write_text(out)
    result = subprocess.run(["bash", "-n", str(target)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert S.template_form(out) == text


def _fake_bin(folder, name, body):
    path = folder / name
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("with_jq", [True, False])
def test_blocks_run(tmp_path, fails, with_jq):
    """START / END under `set -euo pipefail`, with fake scontrol / jq / ssh"""
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_bin(bin_dir, "scontrol", 'echo \'{"jobs": [{"job_id": 7, "job_state": ["RUNNING"]}]}\'\n')
    _fake_bin(bin_dir, "ssh", f'echo "$@" >> {tmp_path}/ssh.log\n')
    if with_jq:
        if shutil.which("python3") is None:
            pytest.skip("no python3")
        _fake_bin(bin_dir, "jq", "python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)[\"jobs\"][0]))'\n")
    job_dir = tmp_path / "job"
    script = "#!/bin/bash\n# {START}\nset -euo pipefail\n" + ("false\n" if fails else "") + "echo body\n# {END}\n"
    out = S.inject_epilogue_hook(script, str(job_dir), "login-1", jr_job_id="job")
    (tmp_path / "script.sh").write_text(out)
    # only our fake tools, plus the basic commands bash needs (no real jq / ssh)
    for tool in ("mkdir", "mv", "rm", "date", "timeout", "cat", "python3"):
        if found := shutil.which(tool):
            os.symlink(found, bin_dir / tool)
    env = {"PATH": str(bin_dir), "SLURM_JOB_ID": "7", "HOME": str(tmp_path)}
    result = subprocess.run(["/bin/bash", str(tmp_path / "script.sh")], capture_output=True, text=True, env=env)
    assert result.returncode == (1 if fails else 0), result.stderr
    meta = job_dir / "meta"
    if with_jq:
        assert '"job_state": ["RUNNING"]' in (meta / "job_info.json").read_text()
        assert not (meta / "job_info.raw.json").exists()
    else:
        assert '"jobs"' in (meta / "job_info.raw.json").read_text()
        assert not (meta / "job_info.json").exists()
    assert (meta / "end.txt").exists() == (not fails)
    # the EXIT trap runs the epilogue in both cases
    assert f"BUJANG_EXIT_CODE={1 if fails else 0}" in (tmp_path / "ssh.log").read_text()
