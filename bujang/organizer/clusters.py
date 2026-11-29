"""Built-in organizer: clusters/<cluster>/<job id>."""

from __future__ import annotations

from .base import PIPELINE_KIND, Organizer, safe_segment


class ClustersOrganizer(Organizer):
    """clusters/<cluster>/<job id>; a pipeline run is under every cluster it ran on"""

    name = "clusters"

    def paths(self, job):
        if job.kind == PIPELINE_KIND:
            clusters = {step.cluster for step in job.steps if step.cluster} or {job.cluster}
        else:
            clusters = {job.cluster}
        return [f"{c}/{job.id}" for c in sorted(safe_segment(c) for c in clusters if c) if c]
