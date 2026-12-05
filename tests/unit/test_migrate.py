"""bujang migrate: code and scripts written for an older bujang, rewritten."""

from __future__ import annotations

import os
import re

import bujang
from bujang.cli import main
from bujang.migrate import RULES, UNRELEASED, VERSIONS, migrate, migrate_text, select, version_key
from bujang.migrate.bash import drop_line, rename_env
from bujang.migrate.python import rename_module

OLD_SCRIPT = """#!/bin/bash
export JR_JOB_LABEL="train {LR}"
# {START}
export JR_PIPELINE_ID=${JR_PIPELINE_ID:-${BUJANG_PIPELINE_ID-}}
cd "$SCRATCH/runs/${JR_PIPELINE_ID:?run it as a pipeline step}"
cp model.pt "$JR_OUTPUT_DIR/"   # JR_JOB_IDS is not one of them
"""


def test_scripts():
    result = migrate_text(OLD_SCRIPT, "run.sh")
    assert (
        result.new
        == """#!/bin/bash
export BUJANG_JOB_LABEL="train {LR}"
# {START}
cd "$SCRATCH/runs/${BUJANG_PIPELINE_ID:?run it as a pipeline step}"
cp model.pt "$BUJANG_OUTPUT_DIR/"   # JR_JOB_IDS is not one of them
"""
    )
    assert [f.rule.name for f in result.applied] == ["the JR_PIPELINE_ID fallback is not needed"] + 3 * [
        "JR_* names are BUJANG_* names"
    ]
    assert not result.manual


def test_python():
    old = """import bujang.logs
from bujang import data as D
from bujang.data.reader import list_files
from bujang.instrumentation import event, setup_jsonl, setup_events
from bujang.instrumentation import instruments

setup_jsonl()
rows = D.rows(bujang.logs.read_jsonl("x.jsonl"))
"""
    result = migrate_text(old, "train.py")
    assert (
        result.new
        == """import bujang.instrumentation.logs
from bujang.instrumentation import reader as D
from bujang.instrumentation.reader.files import list_files
from bujang.instrumentation import event, setup_events
from bujang.instrumentation import instrument as instruments

setup_events(attach_logging=True, instruments=["gpu"])
rows = D.rows(bujang.instrumentation.logs.read_jsonl("x.jsonl"))
"""
    )
    assert [(f.line, f.rule.name) for f in result.manual] == [(8, "read_jsonl")]
    # the new names are left alone
    assert migrate_text(result.new, "train.py").new == result.new


def test_a_call_left_by_hand_keeps_its_import():
    old = "from bujang.instrumentation import event, setup_jsonl\nsetup_jsonl(static={'rank': 0})\n"
    result = migrate_text(old, "train.py")
    assert result.new == old
    assert [f.rule.name for f in result.manual] == ["setup_jsonl(...) with arguments"]


def test_python_rules_stay_in_python():
    # a shell script mentioning bujang.logs is not rewritten, the JR_ names are, in any text file
    result = migrate_text("echo bujang.logs $JR_JOB_ID\n", "run.sh")
    assert result.new == "echo bujang.logs $BUJANG_JOB_ID\n"


def test_since():
    assert {r.since for r in select(RULES, "0.1.22")} == {"0.1.25"}
    assert select(RULES, "0.1.25") == []
    assert migrate_text("import bujang.logs\n", "a.py", select(RULES, "0.1.22")).changed is False


def test_files_and_cli(tmp_path, capsys):
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "run.sh").write_text(OLD_SCRIPT)
    (tmp_path / "jobs" / "launcher").write_text("#!/bin/sh\necho $JR_JOB_ID\n")  # no suffix, a #! line
    (tmp_path / "jobs" / "data.bin").write_bytes(b"\x00JR_JOB_ID")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "x.py").write_text("import bujang.logs\n")
    (tmp_path / "ok.py").write_text("import bujang.instrumentation\n")

    assert sorted(r.path for r in migrate([str(tmp_path)])) == [
        str(tmp_path / "jobs" / "launcher"),
        str(tmp_path / "jobs" / "run.sh"),
    ]
    # a diff, nothing written
    assert main(["migrate", "code", str(tmp_path), "--check"]) == 1
    out = capsys.readouterr().out
    assert "+export BUJANG_JOB_LABEL" in out and "2 file(s) to rewrite" in out
    assert "JR_JOB_LABEL" in (tmp_path / "jobs" / "run.sh").read_text()

    assert main(["migrate", "code", str(tmp_path), "--write"]) == 0
    assert "JR_" not in (tmp_path / "jobs" / "launcher").read_text()
    assert main(["migrate", "code", str(tmp_path), "--check"]) == 0
    assert (tmp_path / ".venv" / "x.py").read_text() == "import bujang.logs\n"

    assert main(["migrate", "code", "--list"]) == 0
    out = capsys.readouterr().out
    assert "0.1.25: The JR_ names" in out and "    auto    JR_* names are BUJANG_* names" in out
    assert out.rstrip().endswith("(none yet)") or "unreleased:" in out


def test_the_versions():
    """One module per version, oldest first, none newer than bujang; `unreleased` last"""
    released = VERSIONS[:-1]
    assert VERSIONS[-1].SINCE == UNRELEASED
    keys = [version_key(v.SINCE) for v in released]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    for version in released:
        assert os.path.basename(version.__file__) == "v" + version.SINCE.replace(".", "_") + ".py"
        assert version_key(version.SINCE) <= version_key(bujang.__version__), "a version module newer than bujang"
        assert version.__doc__ and all(rule.since == version.SINCE for rule in version.RULES)
    assert sum(len(v.RULES) for v in VERSIONS) == len(RULES)
    # the unreleased rules apply whatever the version the code was written for
    assert select(RULES, bujang.__version__) == list(VERSIONS[-1].RULES)


def test_helpers():
    # a module: every way of importing it; the leaf kept as the name the code uses
    rules = rename_module("pkg.old_mod", "pkg.sub.new_mod", "9.9")
    code = "import pkg.old_mod\nfrom pkg import old_mod\nfrom pkg import old_mod as m\nx = pkg.old_mod.f()\n"
    assert migrate_text(code, "a.py", rules).new == (
        "import pkg.sub.new_mod\nfrom pkg.sub import new_mod as old_mod\nfrom pkg.sub import new_mod as m\n"
        "x = pkg.sub.new_mod.f()\n"
    )
    assert migrate_text("echo pkg.old_mod\n", "run.sh", rules).changed is False
    # the environment: whole names only; a line dropped
    rules = [drop_line("no more", "9.9", r"source[ \t]+old\.sh"), rename_env(["A", "B"], "OLD_", "NEW_", "9.9")]
    script = "  source old.sh\necho $OLD_A ${OLD_B} $OLD_AB\n"
    assert migrate_text(script, "run", rules).new == "echo $NEW_A ${NEW_B} $OLD_AB\n"
    assert all(isinstance(r.pattern, re.Pattern) for r in rules)


def test_db(tmp_path, capsys, monkeypatch):
    """bujang migrate db: what an older state.db needs, applied with --write (the index left to the server)"""
    import sqlite3

    from bujang.server.state import StateDB

    cache = tmp_path / "cache"
    monkeypatch.setenv("BUJANG_LOCAL_CACHE", str(cache))
    StateDB(str(cache / "state.db")).close_all()
    db = sqlite3.connect(cache / "state.db")
    db.execute("ALTER TABLE task_runs DROP COLUMN bytes_in")
    db.execute("INSERT INTO kv (key, value) VALUES ('index_version', '0') ON CONFLICT(key) DO UPDATE SET value='0'")
    db.commit()
    db.close()

    assert main(["migrate", "db", "--check"]) == 1
    out = capsys.readouterr().out
    assert "needs m001_task_runs_bytes" in out and "needs index_version (done by the server" in out

    assert main(["migrate", "db", "--write"]) == 0
    out = capsys.readouterr().out
    assert "migrated (m001_task_runs_bytes)" in out and "m001" not in out.split("migrated")[1].split("\n", 1)[1]
    # the index is the server's: its rebuild is still pending
    assert main(["migrate", "db", "--check"]) == 1
    assert "needs m001" not in capsys.readouterr().out
