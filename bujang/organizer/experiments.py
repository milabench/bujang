"""Built-in organizer: experiments/<experiment>/<job id>."""

from __future__ import annotations

from .base import PIPELINE_KIND, Organizer, safe_segment


class ExperimentsOrganizer(Organizer):
    """experiments/<experiment>/<job id>.

    The experiment is the one given at submission (`experiment` of /submit, /pipeline/run and the
    MCP tools: meta/experiment.txt), else a script argument (EXPERIMENT, the `experiment_argument`
    setting). A pipeline run without one goes with the experiments of its steps.
    """

    name = "experiments"
    # the steps of a run show inside it, not next to it
    nest_steps = True

    def __init__(self, argument: str = "EXPERIMENT"):
        self.argument = argument

    def experiment(self, job):
        return safe_segment(job.meta("experiment.txt") or job.argument(self.argument))

    def paths(self, job):
        if job.kind == PIPELINE_KIND and not job.meta("experiment.txt"):
            names = {self.experiment(step) for step in job.steps}
        else:
            names = {self.experiment(job)}
        return [f"{n}/{job.id}" for n in sorted(n for n in names if n)]
