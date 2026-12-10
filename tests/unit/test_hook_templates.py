"""The hook templates (bujang/defaults/hooks): overridden by the hooks/ folder of a config directory."""

from bujang.server import slurm as S
from bujang.server.sources import DEFAULTS_DIR, MergedConfig, load_dir, load_file


def test_defaults_are_found():
    assert "BUJANG_JOB_ID=@JOB_ID@" in S.default_script("hook_start.sh")
    assert '"$BUJANG_TMP_DIR/output"' in S.default_script("hook_start.sh")
    assert "BUJANG_PIPELINE_ID=@PIPELINE_ID@" in S.default_script("hook_pipeline.sh")
    # the templates of bujang/scripts are still found
    assert "@USER_SCRIPT@" in S.default_script("submit_prologue.sh")


def test_render_is_one_pass():
    text = S.render_script("hook_pipeline.sh", PIPELINE_ID="p1", PIPELINE_NAME="'@PIPELINE_STEP@'",
                           PIPELINE_STEP="2", PIPELINE_LOG="log")
    assert "export BUJANG_PIPELINE_NAME='@PIPELINE_STEP@'" in text


def test_config_dir_hooks_override(tmp_path):
    plugin = tmp_path / "plugin"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "hooks" / "hook_end.sh").write_text("echo plugin end @JOB_ID@\n")
    user = tmp_path / "user"
    (user / "hooks").mkdir(parents=True)
    (user / "hooks" / "hook_end.sh").write_text("echo user end @JOB_ID@\n")
    (user / "my.yaml").write_text("hooks: hooks\n")

    sources = [*load_dir(DEFAULTS_DIR, kind="defaults"), *load_dir(plugin, kind="plugin")]
    merged = MergedConfig.merge(sources, [])
    dirs = merged.hook_dirs()
    assert dirs[0] == str(plugin / "hooks") and dirs[-1] == S.HOOKS_DIR
    assert S.render_script("hook_end.sh", dirs, JOB_ID="j1") == "echo plugin end j1\n"
    # the start block keeps the default
    assert "BUJANG_JOB_ID=j1" in S.render_script("hook_start.sh", dirs, JOB_ID="j1")

    merged = MergedConfig.merge([*sources, load_file(user / "my.yaml")], [])
    assert S.render_script("hook_end.sh", merged.hook_dirs(), JOB_ID="j1") == "echo user end j1\n"

    script = S.expand_placeholders("#!/bin/bash\n# {START}\necho hi\n# {END}\n", "j1", "~/x/j1",
                                   scripts_dir=merged.hook_dirs())
    assert "echo user end j1" in script
