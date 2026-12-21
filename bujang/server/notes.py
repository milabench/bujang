"""A Markdown note per collection: an experiment, a group, a project, a dashboard.

Why
---
A collection's Overview says what the numbers *are*. It cannot say what the
investigation was for, which arm is the control, what was already ruled out, or
what the reader should conclude -- and that context is exactly what is lost
between the day the jobs run and the day someone comes back to them. Today it
lives in a chat log, a commit message, or nowhere.

So each collection gets one Markdown file it owns, written by whoever is
running the investigation (a person in the UI, an agent through MCP), shown
above its panels.

It is a *file*, deliberately
----------------------------
Notes are not rows in the state database. They are ``.md`` files on disk, so
they can be read with ``cat``, grepped, diffed, and kept when the index is
rebuilt. A project's note goes in the project's own repository
(``<project folder>/notes.md``), next to its ``layouts/overview.yaml``, so it
is versioned with the code it describes -- the same rule the Overview layout
already follows. Every other scope's goes under ``notes/<scope>/`` in the local
cache, beside ``dashboards.json``.

File names
----------
A collection key is free text (up to 200 characters, see
``overview.validate_key``), and most of it is not a legal file name. A key that
is already safe is used as the file name unchanged, so the common case is
findable: experiment ``rot2d_toys`` is ``notes/experiments/rot2d_toys.md``.
Anything else is slugged and given a short hash of the exact key, which keeps
two keys that slug the same from sharing a file.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re

log = logging.getLogger(__name__)

#: Folder under the local cache holding the notes of every non-project scope.
NOTES = "notes"

#: A project's note, relative to the project folder. Versioned with its code.
PROJECT_NOTE = "notes.md"

#: Bigger than any note anyone writes by hand, small enough that a runaway
#: agent cannot fill a disk with one PUT.
MAX_BYTES = 256 * 1024

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def file_name(key: str) -> str:
    """The `.md` file name a collection key is stored under.

    A key that is already a safe file name keeps it, so the file is findable by
    the name shown in the UI. Otherwise it is slugged and tagged with a hash of
    the exact key: the slug is for humans, the hash is what makes it unique.
    """
    key = key.strip()
    if _SAFE.match(key) and len(key) <= 100 and not key.endswith("."):
        return f"{key}.md"
    slug = _UNSAFE.sub("-", key).strip("-.") or "note"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    return f"{slug[:80]}-{digest}.md"


def path_for(root: str, scope: str, key: str) -> str:
    """Path of the note of (scope, key) under `root`, the local cache folder."""
    return os.path.join(root, NOTES, scope, file_name(key))


def read(path: str) -> str | None:
    """The note's text, or None when there is none (an unreadable one logs)."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fp:
            return fp.read()
    except OSError as exc:
        log.warning("bujang: cannot read %s: %s", path, exc)
        return None


def write(path: str, text: str | None) -> bool:
    """Save the note, or delete it when `text` is None or blank.

    Returns whether a note exists afterwards. Written through a temporary file
    in the same folder so a crash mid-write cannot truncate the previous note.
    """
    if text is None or not text.strip():
        if os.path.exists(path):
            os.unlink(path)
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)
    os.replace(tmp, path)
    return True


def validate(text) -> str | None:
    """Check a note coming from a request. None / blank means "delete it"."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError("markdown: expected a string")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"markdown: at most {MAX_BYTES // 1024} KB")
    return text if text.strip() else None
