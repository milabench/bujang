"""Built-in organizer: projects/<project>/<job id>, the jobs of a local code repository.

The project of a job is the one given at submission (`project` of /submit, /pipeline/run and the
MCP tools: meta/project.txt), else a script argument (BUJANG_PROJECT, the `project_argument`
setting). bujang mirrors projects/<project>/ into the folder of the registered repository
(bujang.server.projects).
"""

from __future__ import annotations

from .base import PIPELINE_KIND, Organizer, safe_segment

PROJECT_FILE = "project.txt"


class ProjectsOrganizer(Organizer):
    """projects/<project>/<job id>; a pipeline run without a project goes with the projects of its steps"""

    name = "projects"
    # the steps of a run show inside it, not next to it
    nest_steps = True

    def __init__(self, argument: str = "BUJANG_PROJECT"):
        self.argument = argument

    def project(self, job):
        return safe_segment(job.meta(PROJECT_FILE) or job.argument(self.argument))

    def paths(self, job):
        if job.kind == PIPELINE_KIND and not job.meta(PROJECT_FILE):
            names = {self.project(step) for step in job.steps}
        else:
            names = {self.project(job)}
        return [f"{n}/{job.id}" for n in sorted(n for n in names if n)]
