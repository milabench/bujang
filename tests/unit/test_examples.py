"""The example scripts and pipelines: built-in ones (bujang/defaults) and the bujang-mila ones."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from bujang import Bujang, BujangConfig
from bujang.server.pipeline import Job, JobNode, Pipeline
from bujang.server.service import JSONFile, _JobRunnerScheduler
from bujang.server.sources import DEFAULTS_DIR

ROOT = Path(__file__).resolve().parents[2]
CORE_SCRIPTS = Path(DEFAULTS_DIR) / "scripts"
CORE_EXAMPLES = ["hello_world.sh", "job_array.sh", "pipeline_prepare.sh", "pipeline_use.sh"]
CORE_PIPELINES = ["two_step_pipeline"]


def _bujang(tmp_path, **kwargs) -> Bujang:
    values = dict(local_cache=str(tmp_path / "cache"), user_config_dir=None, book_keeping_interval=0)
    values.update(kwargs)
    return Bujang(BujangConfig(**values))


def _mila_scripts() -> Path | None:
    try:
        import bujang_mila
    except ImportError:
        return None
    return Path(bujang_mila.CONFIG_DIR) / "scripts"


def _all_scripts() -> list[Path]:
    roots = [CORE_SCRIPTS] + ([p] if (p := _mila_scripts()) else [])
    return sorted(path for root in roots for path in root.rglob("*.sh"))


def _all_pipelines() -> list[Path]:
    roots = [CORE_SCRIPTS] + ([p] if (p := _mila_scripts()) else [])
    return sorted(path for root in roots for path in root.rglob("pipeline/*.json"))


class FakeScheduler(_JobRunnerScheduler):
    """Resolves profiles and scripts for real, records the submissions instead of running them"""

    def __init__(self, bujang):
        super().__init__(bujang)
        self.slurm = []
        self.ssh = []

    def submit_slurm(self, data):
        self.slurm.append(data)
        n = len(self.slurm)
        return {"success": True, "job_id": str(1000 + n), "jr_job_id": f"job_{n}"}

    def submit_ssh(self, data):
        self.ssh.append(data)
        return {"success": True}

    def cancel(self, cluster, slurm_ids):
        raise AssertionError(f"cancelled {slurm_ids} on {cluster}")

    def on_submitted(self, pipeline):
        pass


#
# Scripts
#
@pytest.mark.parametrize("path", _all_scripts(), ids=lambda p: p.name)
def test_script_parses(path):
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("path", _all_scripts(), ids=lambda p: p.name)
def test_script_header(path):
    """A shebang, then a header comment saying what it shows and what to change"""
    text = path.read_text()
    assert text.startswith("#!/bin/bash\n")
    header = text.split("\nset -euo pipefail", 1)[0]
    assert "set -euo pipefail" in text
    assert "Change:" in header, f"{path.name}: the header does not say what to change"
    assert re.search(r"Shows:|step \d of", header), f"{path.name}: the header does not say what it shows"


#
# Script arguments: the `# ---- Arguments` section, `export NAME=CONSTANT` lines (README, Script arguments)
#
# Python ports of the UI's regexes: KEEP IN SYNC with parseExportVariables (only_constant=true) and
# updateScriptWithExportVars in ui/src/views/JobSubmit.tsx
UI_CONSTANT_EXPORT = re.compile(r"export\s+([A-Z_][A-Z0-9_]*)\s*=\s*([^$\n\r]*)\n", re.IGNORECASE)
UI_NEEDS_QUOTES = re.compile(r"[|&;<>(){}\[\]$`\"']")
ARGUMENT_LINE = re.compile(r"export ([A-Z_][A-Z0-9_]*)=([^$]*)")


def ui_arguments(script) -> list[tuple[str, str]]:
    """(name, value) of the arguments, as the UI form shows them"""
    found = []
    for m in UI_CONSTANT_EXPORT.finditer(script):
        name, value = m.groups()
        if len(value) >= 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.strip()
        found.append((name, value))
    return found


def ui_set_argument(script, name, value) -> str:
    """The script once `name` is set to `value` in the UI form"""
    if value == "" or re.search(r"\s", value) or UI_NEEDS_QUOTES.search(value):
        value = '"' + value.replace('"', '\\"') + '"'
    return re.sub(rf"(export\s+{name}\s*=\s*)([^\n\r]*)", lambda m: m.group(1) + value, script, flags=re.IGNORECASE)


def _arguments_section(text) -> tuple[int, list[str]]:
    """Index of the first line of the arguments section, and its lines (up to `# {START}`)"""
    lines = text.splitlines()
    assert lines.count("# ---- Arguments") == 1, "no (or several) '# ---- Arguments' line"
    begin = lines.index("# ---- Arguments") + 1
    assert "# {START}" in lines[begin:], "the arguments section is not before '# {START}'"
    return begin, lines[begin : lines.index("# {START}", begin)]


def _script_arguments(text) -> list[str]:
    _, section = _arguments_section(text)
    return [m.group(1) for line in section if (m := ARGUMENT_LINE.fullmatch(line))]


@pytest.mark.parametrize("path", _all_scripts(), ids=lambda p: p.name)
def test_script_arguments(path):
    """Every tunable is an `export NAME=CONSTANT` line of the arguments section, with a comment above it,
    and the UI form shows exactly these"""
    text = path.read_text()
    assert text.endswith("\n"), "the UI only reads an export line that ends with a newline"
    _, section = _arguments_section(text)
    assert "# {START}\nset -euo pipefail\n\n# ---- Script\n" in text

    names = []
    for i, line in enumerate(section):
        if not line.strip() or line.startswith("#"):
            continue
        m = ARGUMENT_LINE.fullmatch(line)
        assert m, f"{path.name}: not an argument (export NAME=CONSTANT, no $): {line!r}"
        assert i > 0 and section[i - 1].startswith("# "), f"{path.name}: no comment above {line!r}"
        names.append(m.group(1))
    if not names:
        assert any("no arguments" in line for line in section), "say that the script has no arguments"

    # no constant export left in the body (or in a comment): the form is the arguments section
    assert [name for name, _ in ui_arguments(text)] == names

    # bash and the UI read the same values (quotes)
    if shutil.which("bash") and names:
        script = "\n".join(section) + "\n" + "".join(f'printf "%s\\0" "${name}"\n' for name in names)
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={"PATH": os.defpath})
        assert result.returncode == 0, result.stderr
        assert result.stdout.split("\0")[:-1] == [value for _, value in ui_arguments(text)]


@pytest.mark.parametrize("path", _all_scripts(), ids=lambda p: p.name)
def test_script_argument_rewrite(path):
    """Setting one argument in the UI form changes its line and nothing else"""
    text = path.read_text()
    begin, section = _arguments_section(text)
    before = dict(ui_arguments(text))
    for name in _script_arguments(text):
        new = ui_set_argument(text, name, "a new value")
        old_lines, new_lines = text.splitlines(), new.splitlines()
        assert len(old_lines) == len(new_lines)
        changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
        assert changed == [begin + section.index(next(s for s in section if s.startswith(f"export {name}=")))]
        assert new_lines[changed[0]] == f'export {name}="a new value"'
        assert dict(ui_arguments(new)) == before | {name: "a new value"}


def _pipeline_jobs(node):
    if node.get("type") == "job":
        yield node
    for child in node.get("jobs", []):
        yield from _pipeline_jobs(child)


@pytest.mark.parametrize("path", _all_pipelines(), ids=lambda p: p.stem)
def test_pipeline_env_names_arguments(path):
    """The "env" of a step overrides arguments of its script: the names exist there"""
    for job in _pipeline_jobs(json.loads(path.read_text())["definition"]):
        script = path.parent.parent / job["script"]
        assert script.exists(), script
        assert set(job.get("env", {})) <= set(_script_arguments(script.read_text())), job["script"]


def test_pipeline_env_sets_arguments():
    """An argument gets the value of "env" in place (the script would overwrite an exported value),
    another name is exported before the script"""
    from bujang.server.pipeline import set_arguments

    script = '#!/bin/bash\nexport A=1\nexport B="$HOME/x"\n  export A=2\r\necho $A\n'
    new, others = set_arguments(script, {"A": "x y", "B": "z", "C": "it's"})
    assert new == "#!/bin/bash\nexport A='x y'\nexport B=\"$HOME/x\"\n  export A='x y'\r\necho $A\n"
    assert others == {"B": "z", "C": "it's"}
    assert dict(ui_arguments(new)) == {"A": "x y"}


def test_core_examples_listed_for_any_cluster(tmp_path):
    bujang = _bujang(tmp_path, plugins=[], clusters={"anything": {"ssh": "anything"}})

    assert set(CORE_EXAMPLES) <= set(bujang.templates_list())
    assert set(CORE_PIPELINES) <= set(bujang.pipeline_list())

    content = bujang.template_content("hello_world.sh")
    assert content["content"].startswith("#!/bin/bash")
    assert bujang.template_content("common/job_array.sh")["name"] == "common/job_array.sh"
    assert any(p["name"] == "example-cpu" and p["cluster"] == "anything" for p in bujang.profiles())


def test_cluster_script_wins_over_common(tmp_path):
    scripts = tmp_path / "scripts"
    (scripts / "anything").mkdir(parents=True)
    (scripts / "anything" / "hello_world.sh").write_text("#!/bin/bash\necho mine\n")
    bujang = _bujang(tmp_path, plugins=[], clusters={"anything": {}}, cluster_scripts=str(scripts))
    assert bujang.template_content("hello_world.sh")["content"] == "#!/bin/bash\necho mine\n"
    assert bujang.templates_list().count("hello_world.sh") == 1


def test_saving_a_common_example_keeps_it_shared(tmp_path):
    bujang = _bujang(tmp_path, plugins=[], clusters={"anything": {}})
    assert bujang.save_template({"name": "hello_world.sh", "content": "#!/bin/bash\necho edited\n"})["success"]
    saved = Path(bujang.config.scripts_path) / "common" / "hello_world.sh"
    assert saved.read_text() == "#!/bin/bash\necho edited\n"
    assert bujang.template_content("hello_world.sh")["content"].endswith("edited\n")


#
# Pipelines
#
@pytest.mark.parametrize("path", _all_pipelines(), ids=lambda p: p.stem)
def test_pipeline_file(path):
    data = json.loads(path.read_text())
    assert data["type"] == "pipeline"
    assert data["name"] == path.stem, "pipelines are found by file name"
    assert data.get("description"), "the description says what it shows and what to change"
    node = JobNode.from_json(data)
    assert isinstance(node, Pipeline)
    assert node.__json__()["description"] == data["description"]


def _schedule(bujang, name):
    response = bujang.pipeline_load(name)
    assert isinstance(response, JSONFile), response
    with open(response.path) as fp:
        pipeline = JobNode.from_json(json.load(fp))
    pipeline.job_id = "run_1"
    scheduler = FakeScheduler(bujang)
    pipeline.schedule(scheduler)
    return pipeline, scheduler


def test_core_pipeline_graph(tmp_path):
    bujang = _bujang(tmp_path, plugins=[], clusters={"anything": {}})
    pipeline, scheduler = _schedule(bujang, "two_step_pipeline")

    assert [s["dependency"] for s in scheduler.slurm] == [[], [("afterok", "1001")]]
    # "env" of step 1 sets the MESSAGE argument of the script, the pipeline block goes before the arguments
    first = scheduler.slurm[0]["script"]
    assert first.count("export MESSAGE=") == 1 and "\nexport MESSAGE='hello from step 1'\n" in first
    assert first.index("# <<< bujang PIPELINE <<<") < first.index("# ---- Arguments")
    assert "export JR_PIPELINE_ID=run_1" in scheduler.slurm[1]["script"]
    assert scheduler.ssh == []


MILA_PIPELINES = sorted(p.stem for p in (_mila_scripts() or Path("/nonexistent")).rglob("pipeline/*.json"))


@pytest.mark.parametrize("name", MILA_PIPELINES)
def test_mila_pipeline_graph(tmp_path, name):
    """Every profile, script and ssh host exists, the steps run in order on one cluster"""
    bujang = _bujang(tmp_path, plugins=["mila"])
    pipeline, scheduler = _schedule(bujang, name)

    steps = [job for _, job in pipeline.step_links()]
    assert len(steps) == 3
    assert len({job.cluster for job in steps}) == 1
    assert steps[1].after == [steps[0].step] and steps[2].after == [steps[1].step]

    gpu = next(s for s in scheduler.slurm if s["script"].count("run_training"))
    assert gpu["proxy"] is False
    assert any("--gpus" in a or "--gres" in a for a in gpu["sbatch_args"])

    if name.endswith("_offline_example"):
        # prepare / collect on the login node or data mover, the GPU job held until step 1 succeeds
        assert [s["pipeline_step"] for s in scheduler.ssh] == [steps[0].step, steps[2].step]
        assert gpu["hold"] is True and gpu["dependency"] == []
        assert scheduler.ssh[0]["release"] == [f"{gpu_id}:" for gpu_id in [scheduler_job_id(scheduler, gpu)]]
        assert scheduler.ssh[1]["slurm_deps"] == [scheduler_job_id(scheduler, gpu)]
        hosts = {h for s in scheduler.ssh for h in [s["host"]]}
        assert hosts <= _ssh_aliases()
    else:
        # only slurm jobs, the first one with the SOCKS proxy
        assert scheduler.ssh == []
        assert [s.get("proxy") for s in scheduler.slurm] == [True, False, False]
        assert [s["dependency"] for s in scheduler.slurm] == [[], [("afterok", "1001")], [("afterok", "1002")]]


def scheduler_job_id(scheduler, data):
    return str(1000 + scheduler.slurm.index(data) + 1)


def _ssh_aliases() -> set[str]:
    import bujang_mila

    hosts = set()
    for line in bujang_mila.SSH_CONFIG.read_text().splitlines():
        if m := re.match(r"\s*Host\s+(.+)", line):
            hosts.update(m.group(1).split())
    return hosts


def test_every_mila_cluster_has_an_example(tmp_path):
    if _mila_scripts() is None:
        pytest.skip("bujang-mila is not installed")
    bujang = _bujang(tmp_path, plugins=["mila"])
    names = bujang.templates_list()
    for cluster in bujang.clusters:
        assert any(n.startswith(f"{cluster}_") and n.endswith("_example.sh") for n in names), cluster
        assert os.path.dirname(
            bujang.templates.find_template(
                f"{cluster}/{cluster}_" + ("cpu" if cluster == "trillium" else "gpu") + "_example.sh"
            )
        ).endswith(cluster)
    for cluster in ("rorqual", "trillium-gpu", "tamia", "lynx"):
        assert {f"{cluster}_offline_example", f"{cluster}_proxy_example"} <= set(bujang.pipeline_list())


def test_pipeline_job_proxy_round_trip():
    job = JobNode.from_json({"type": "job", "script": "a.sh", "profile": "p", "proxy": True})
    assert isinstance(job, Job) and job.proxy is True
    assert job.__json__()["proxy"] is True
    assert "proxy" not in JobNode.from_json({"type": "job", "script": "a.sh", "profile": "p"}).__json__()


#
# The code describes bujang on its own terms
#
def test_no_origin_mentions():
    pattern = re.compile(r"dashboard|milabench|\bported\b", re.IGNORECASE)
    offenders = []
    for folder in (ROOT / "bujang", ROOT / "ui" / "src", ROOT / "ui" / "app", ROOT / "tests"):
        for path in folder.rglob("*"):
            if (
                not path.is_file()
                or "static" in path.parts
                or path.suffix not in (".py", ".sh", ".yaml", ".json", ".ts", ".tsx", ".md", ".css")
            ):
                continue
            for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                # the repository and the npm package names are not origin mentions
                line = line.replace("github.com/milabench/bujang", "").replace("@milabench/bujang", "")
                line = line.replace("milabench-bujang-", "")
                if pattern.search(line) and path.name != "test_examples.py":
                    offenders.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()}")
    assert offenders == []


def test_examples_need_no_secrets():
    """Every shipped example submits with an empty secret store (comments must not look like secrets)."""
    from pathlib import Path

    from bujang.server.secrets import SecretStore, resolve_secrets

    roots = [Path(__file__).parents[2] / "bujang" / "defaults", Path(__file__).parents[2] / "contrib" / "bujang-mila"]
    scripts = [p for root in roots for p in root.rglob("*.sh")]
    assert scripts
    for path in scripts:
        text = path.read_text()
        assert resolve_secrets(text, SecretStore([])) == text, path
