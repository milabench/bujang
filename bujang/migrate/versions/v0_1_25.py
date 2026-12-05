"""The JR_ names of the job environment are gone (BUJANG_ only)."""

from __future__ import annotations

from ..bash import drop_line, rename_env

SINCE = "0.1.25"

RULES = [
    # the fallback some scripts had: without JR_ it says BUJANG_PIPELINE_ID=$BUJANG_PIPELINE_ID
    drop_line(
        "the JR_PIPELINE_ID fallback is not needed",
        SINCE,
        r"export[ \t]+JR_PIPELINE_ID=\$\{JR_PIPELINE_ID:-\$\{BUJANG_PIPELINE_ID-?\}\}",
    ),
    rename_env(["JOB_ID", "JOB_DIR", "JOB_LABEL", "OUTPUT_DIR", "INPUT_DIR", "PIPELINE_ID"], "JR_", "BUJANG_", SINCE),
]
