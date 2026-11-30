"""Built-in organizer: groups/<group>/<job id>, the groups the user put the job in."""

from __future__ import annotations

from .base import Organizer, safe_segment

GROUPS_FILE = "groups.txt"
IMPORTANT_FILE = "important"


def read_groups(job) -> list[str]:
    """The groups of a job (meta/groups.txt, one per line)"""
    text = job.meta(GROUPS_FILE) or ""
    out = []
    for line in text.splitlines():
        name = safe_segment(line)
        if name and name not in out:
            out.append(name)
    return out


class GroupsOrganizer(Organizer):
    """groups/<group>/<job id>: manual groups, set from the job page (POST /jobs/<jr>/marks).

    Unlike the clusters and experiments, nothing in the job decides them: the user adds a job to an
    existing group or a new one. They are kept in the job folder (meta/groups.txt), with the jobs.
    """

    name = "groups"
    # a run in a group brings its steps, inside it; a step grouped alone shows on its own
    nest_steps = True

    def paths(self, job):
        return [f"{g}/{job.id}" for g in read_groups(job)]
