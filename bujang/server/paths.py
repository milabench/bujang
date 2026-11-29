"""Path helpers that keep user supplied fragments inside a base folder."""

from __future__ import annotations

import os


def safe_path(base, *frags):
    """os.path.join(base, *frags), refusing paths that escape `base`"""
    job_path = os.path.normpath(os.path.join(base, *frags))

    if not job_path.startswith(os.path.abspath(base)):
        raise Exception("Invalid fragements")

    return job_path


def inside(base, name):
    """base/name, None if name escapes base"""
    path = os.path.normpath(os.path.join(base, name))
    if os.path.commonpath([os.path.abspath(base), os.path.abspath(path)]) != os.path.abspath(base):
        return None
    return path
