"""The early sync says why it failed: the toast of the job page shows its `error`"""

import json
import os

from test_examples import _bujang

JOB = "train_aaaa1111"


def _job(bujang, batch_host="cn-a001"):
    meta = os.path.join(bujang.local_folder(), JOB, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "info.json"), "w") as fp:
        json.dump({"batch_host": batch_host}, fp)


def _failing(bujang, **result):
    calls = []

    def local_command(*args, **kwargs):
        calls.append(args)
        return {"success": False, "stdout": "", "stderr": "", "returncode": 1, "timed_out": False, **result}

    bujang.local_command = local_command
    return calls


def test_default_source_is_the_output_of_the_tmp_dir(tmp_path):
    bujang = _bujang(tmp_path, clusters={"alpha": {"ssh": "alpha"}})
    with bujang.use_cluster("alpha"):
        _job(bujang)
        calls = _failing(bujang)
        bujang.early_sync(JOB, "101")
    assert "alpha:/tmp/101/output/" in calls[0]


def test_not_configured(tmp_path):
    bujang = _bujang(tmp_path, clusters={"alpha": {"ssh": "alpha"}}, early_sync_source=None)
    with bujang.use_cluster("alpha"):
        result = bujang.early_sync(JOB, "101")
    assert result["status"] == "notok"
    assert "early_sync_source" in result["error"] and "alpha" in result["error"]


def test_rsync_error_says_what_was_tried(tmp_path):
    bujang = _bujang(tmp_path, clusters={"alpha": {"ssh": "alpha", "early_sync_source": "/tmp/{job_id}/output/"}})
    with bujang.use_cluster("alpha"):
        _job(bujang)
        _failing(bujang, returncode=255, stderr="")
        result = bujang.early_sync(JOB, "101")
    assert result["status"] == "notok"
    error = result["error"]
    assert "alpha:/tmp/101/output/" in error and "cn-a001" in error and "255" in error
    assert "no error output" in error


def test_timeout(tmp_path):
    bujang = _bujang(
        tmp_path,
        clusters={"alpha": {"ssh": "alpha", "early_sync_source": "/tmp/{job_id}/", "early_sync_host": "{batch_host}"}},
    )
    with bujang.use_cluster("alpha"):
        _job(bujang)
        _failing(bujang, returncode=-1, timed_out=True, stderr="Command timed out")
        result = bujang.early_sync(JOB, "101")
    assert "timed out after" in result["error"] and "cn-a001" in result["error"]
