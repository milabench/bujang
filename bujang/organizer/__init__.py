"""Organizers: views of the job folders, made of symlinks.

``<local_cache>/jobs/<job id>/`` is the only copy of a job (the rsync target of every cluster). An
organizer maps a job to zero or more paths inside its own folder, and bujang keeps
``<local_cache>/<organizer>/<path>`` a relative symlink to the job folder::

    jobs/train_ab12/                         the job
    clusters/mila/train_ab12        -> ../../jobs/train_ab12
    experiments/lr-sweep/train_ab12 -> ../../jobs/train_ab12
    groups/baselines/train_ab12     -> ../../jobs/train_ab12  (chosen by the user)
    projects/myrepo/train_ab12      -> ../../jobs/train_ab12  (mirrored into the repository)

A pipeline run is a job too (``jobs/<run id>/``: pipeline.json and a link to each step), placed by
the organizers like any other job.

Write one::

    from bujang.organizer import Organizer

    class ByMonth(Organizer):
        name = "months"                      # its folder in the local cache

        def paths(self, job):
            return [f"{time.strftime('%Y-%m', time.localtime(job.created))}/{job.id}"]  # import time

and plug it in with a plugin (``Plugin.organizers()``, see `bujang.plugin`), the entry point group
``bujang.organizers`` (an installed package) or the
``organizers`` setting of the user config (``module:Class``, ``path/to/file.py:Class`` or
``path/to/file.py``: every Organizer subclass in it). bujang only adds and removes symlinks that
point into ``jobs/``: other files in an organizer folder are left alone.
"""

from .base import PIPELINE_KIND, JobInfo, Organizer, safe_segment
from .clusters import ClustersOrganizer
from .experiments import ExperimentsOrganizer
from .groups import GroupsOrganizer
from .projects import ProjectsOrganizer

# the organizers bujang ships, by the name the `organizers` setting uses
BUILTIN = {
    "clusters": ClustersOrganizer,
    "experiments": ExperimentsOrganizer,
    "groups": GroupsOrganizer,
    "projects": ProjectsOrganizer,
}

__all__ = [
    "BUILTIN",
    "PIPELINE_KIND",
    "ClustersOrganizer",
    "ExperimentsOrganizer",
    "GroupsOrganizer",
    "JobInfo",
    "Organizer",
    "ProjectsOrganizer",
    "safe_segment",
]
