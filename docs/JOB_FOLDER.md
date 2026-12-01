# Job folder, organizers and reports

## Local layout and organizers (`bujang organize`)

```
<job folder>/
  jobs/<job id>/                        every job of every cluster: the rsync target, the only copy
  jobs/<run id>/                        a pipeline run: pipeline.json, pipeline.log, a link per step
  clusters/<cluster>/<job id>        -> ../../jobs/<job id>
  experiments/<experiment>/<job id>  -> ../../jobs/<job id>
  experiments/<experiment>/<job id>/    an archived job: the folder itself (meta/archived.json)
  state.db                              the index of jobs/, small state, agent activity, background tasks (SQLite)
  scripts/  profiles.yaml  bujang.db
```

The pages read `state.db`, not the job folders: the jobs list, the filters and the cluster lookups
are SQL queries. A background task (every `sync_interval` seconds, 30 by default) rsyncs the
clusters with jobs that are not over and indexes the job folders that changed (from rsync's
`--itemize-changes`); submissions and bujang's own writes update their job right away, and the
hourly book keeping compares every folder with the index (changes made by hand). The Refresh
button of the jobs page syncs now (`POST /api/slurm/sync`; `GET` says when it last ran). The job
folders stay the source of truth: delete `state.db` and the index is rebuilt from `jobs/` (the
agent activity and the local Slurm jobs, which are not derived from the folders, go with it).

`jobs/` is the source of truth. The other folders are views of it kept by **organizers**: each
one maps a job to paths inside its folder, and bujang keeps those paths relative symlinks to the
job (made at submission, refreshed after each book keeping, `bujang organize` rebuilds them all,
`--dry-run` to preview). A pipeline run is a job folder too, placed like any job. bujang only
touches the symlinks that point into `jobs/`: anything else you put in an organizer folder stays.

Built-in organizers:

* `clusters`: `clusters/<cluster>/<job id>`; a run under every cluster it ran on.
* `experiments`: `experiments/<experiment>/<job id>`. The experiment is the optional `experiment`
  of the submission (`POST /submit`, `/pipeline/run`, the MCP `submit_job` / `run_pipeline`
  tools, kept in `meta/experiment.txt`; a run gives it to all its steps), else the `EXPERIMENT`
  argument of the script (the `experiment_argument` setting names another one).
* `groups`: `groups/<group>/<job id>`, the groups set from the job page (`meta/groups.txt`).

A pipeline run shows once in the experiment and group folders, its steps inside it (the run folder
links to each step): a step is left out of a folder its run is in. A step grouped on its own (its
run is not in that group) shows on its own. The filters of the jobs page still list the steps under
the run's experiment or group. `clusters/` keeps every job. An organizer of your own opts in with
`nest_steps = True`.

```
experiments/exp1/run_1  -> ../../jobs/run_1     # 0-prepare -> step_a, 1-train -> step_b inside
experiments/exp1/other  -> ../../jobs/other     # a job that is not a step
```

Your own: subclass `Organizer`, give it a folder `name` and a `paths(job)` method.

```python
# ~/.config/bujang/months.py
import time
from bujang.organizer import Organizer


class ByMonth(Organizer):
    name = "months"

    def paths(self, job):  # job: JobInfo (id, path, kind, cluster, meta(), argument(), steps)
        return [f"{time.strftime('%Y-%m', time.localtime(job.created))}/{job.id}"]
```

```yaml
# ~/.config/bujang/config.yaml
organizers:                        # unset: the built-in ones and the installed ones
  - clusters
  - experiments
  - months.py:ByMonth              # a file (relative to ~/.config/bujang) or module:Class
  - {use: experiments, argument: RUN_GROUP}   # options go to the class
```

An installed package gives its organizers from its plugin (`Plugin.organizers()`, see
`bujang.plugin`); the entry point group `bujang.organizers` is still read.
A host embedding bujang can pass `Organizer` objects: `BujangConfig(organizers=[ByMonth()])`.
Folders of the old layout (job folders at the root, `.pipelines/`) move into `jobs/` the first time
bujang starts.

## Archiving and cleanup (Janitor page)

`jobs/` holds every job, so it grows forever and every full scan (the hourly book keeping, `bujang
organize`) gets slower. The **Cleanup** card of the Janitor page (`/janitor#cleanup`) shrinks it:

* **Archive an experiment or a group** (`POST /api/slurm/janitor/archive {"organizer": "experiments",
  "value": "exp1", "dry_run": false}`): the job folders move from `jobs/` to
  `experiments/exp1/<job id>/`, replacing the link that was there, with `meta/archived.json` saying where they
  came from. The other organizers link to the new place, the pipeline runs that use them as steps follow,
  and every page still finds them. A pipeline run moves with its steps: the run to `experiments/exp1/<run id>/`,
  its steps inside it (`<run id>/<step id>/`, the run's step links point at them). A job that is not over or
  still on its cluster (the next rsync would bring it back into `jobs/`) stays where it is, and so does a run
  with such a step. bujang finds the archived folders again
  by their `meta/archived.json` when `state.db` is deleted.
* **Remove the jobs that never ran** (`POST /api/slurm/janitor/remove-stale {"older_than_days": 7,
  "dry_run": false}`): job folders older than the limit with no log (`log.stdout` / `log.stderr` missing or
  empty) and nothing in the artifact folders. Important jobs, jobs in a group, jobs not over and jobs still on
  their cluster stay.

Both default to `dry_run: true`: the answer lists what would move or go, and what stays and why.

## Reports and artifacts

A job writes its results in `output/` of its job folder (the early sync lands there too). The server
delivers the files of `output/`, and of `runs/` and `results/` for older job folders (the
`artifact_dirs` setting): HTML reports, plots, metrics. The job page lists them, reports first; a
report opens in a new tab at `/api/slurm/jobs/<job id>/artifacts/output/report.html`, so its
relative links (`img/loss.png`, `plot.js`) load next to it. Nothing else of the job folder is
delivered (its `script.sbatch` holds the resolved secrets), nor links out of these folders.

Reports run sandboxed (`Content-Security-Policy: sandbox allow-scripts ...`): their scripts run in
an origin of their own and cannot call the bujang API, so a report cannot submit or cancel jobs.
They also cannot `fetch()` files next to them: embed the data (most plotting libraries do), or
set `artifact_sandbox: false` for reports you trust.

### JSONL data and plots

The JSONL files of these folders (`*.jsonl`, `*.ndjson`, `*.data`) feed the
**Overview** tab of the job logs page, which plots them with Vega-Lite (what Altair produces):

* `GET /api/slurm/jobs/<job id>/data`: the files, each with the processor that read it and its
  events (the `type` of the lines), each with its role and its fields (type, count, min / max or
  the distinct values), cached until the file changes.
* `GET /api/slurm/jobs/<job id>/data/rows?files=output/*.data&event=data&fields=rate,test&limit=50000`:
  the rows as a JSON array, each with `_file` and `_name` (the file name without its suffix).
  `files` takes comma separated paths or glob patterns, all files when absent; `require=rate` keeps
  only the rows that have these fields (the others do not count in `limit`); `role=log` keeps the
  rows of one role (comma separated).

Any JSON object per line works. The lines are grouped by their `type` (`event` when there is no
`type`); the values of `data` are spread next to the other keys, so the line
`{"time": 1764597960.1, "type": "train", "data": {"loss": 0.4}}` becomes the row
`{"time": 1764597960.1, "type": "train", "loss": 0.4}`. Nested values keep their nesting, so a field
reads `gpudata.0.power`. The rows URL is a data source for Altair as is:

```python
alt.Chart(alt.Data(url=".../api/slurm/jobs/<job id>/data/rows?event=train", format=alt.DataFormat(type="json")))
```

Each event has a **role**: `metric` (plotted), `log` (the log view) or `other` (neither). A
`logging` record (a `level` and a `message`, or the type `log`) is a log, the events `line`,
`config`, `meta`, `start`, `end`, `stop` and `error` are `other`, the rest is `metric`.

These are the rules of the generic processor. A plugin reads files of another shape with a
processor of its own (`Plugin.jsonl_processors()`): the first one whose `match()` takes a file
reads it, the generic one reads the others.

```python
from bujang.plugin import LOG, METRIC, OTHER, JsonlProcessor, Plugin


class Bench(JsonlProcessor):
    name = "bench"

    def match(self, path, first):  # first: the first JSON object of the file, or None
        return first is not None and "kind" in first

    def unwrap(self, record):  # (event, row) of a line, None to skip it
        return record["kind"], record.get("values", {})

    def role(self, event, row):  # the schema takes the role of an event's first row
        return LOG if event == "note" else METRIC


class MyPlugin(Plugin):
    def jsonl_processors(self):
        return [Bench]
```

### Overview layout

The Overview tab shows panels: the log view (the rows of role `log`) and charts. Its layout is JSON:

```json
{"panels": [
  {"kind": "logs", "title": "Logs", "levels": ["info", "warning", "error"]},
  {"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"},
  {"kind": "chart", "event": "test", "files": "output/*.jsonl", "spec": {"mark": "bar", "encoding": {}}}
]}
```

A chart draws the rows of its `event` (of its `files`, all when absent) with a Vega-Lite `spec`
(its data is the named dataset `rows`), or with the fields of the chart builder (`mark`, `x`, `y`,
`aggregate`, `color`, `column`, `row`, `log_x`, `log_y`, `zero`); with neither, the page picks the
fields. The layout of a job is the first of:

1. the one saved for its **experiment**
2. the one saved for its **script**: the template it was submitted from (`meta/template.txt`,
   `mila/mnist.sh` is `mnist`), else its job name (its id without the `_<8 characters>` suffix)
3. the one of a **plugin** (`Plugin.overview_layout(job, data)`; None leaves the job to the next)
4. the **`overview_layout` setting** ([Configuration](CONFIGURATION.md))
5. the built-in one: the log view when the job has logs, then a chart per plotted event

On the job page, the Overview tab shows where the layout comes from. **Edit** moves and removes
panels, **Add to layout** (under the chart of the explorer below the panels) adds the chart being
built, and the layout is then saved for the experiment, for the script, or as the default (the
setting); **Reset** removes the layout saved for the experiment or the script.

* `GET /api/slurm/jobs/<job id>/overview/layout`: `{layout, source: {kind, name}, keys: {experiment,
  script}}`; `source` says where it comes from, `keys` what a layout can be saved for.
* `GET /api/slurm/overview/layouts`: the saved ones; `POST /api/slurm/overview/layouts`
  `{"scope": "experiment" | "script", "key": ..., "layout": {...}}` saves one, `"layout": null`
  removes it. They are kept in `state.db` (`overview_layouts`).

### Writing JSONL data

`bujang.logs` writes these lines from a job. It uses the standard library only, so a job installs
bujang without the server: `pip install --no-deps bujang`. One line per call, `time` in epoch
seconds, the values in `data`:

```python
from bujang.logs import event, setup_jsonl

event("train", epoch=1, step=100, loss=0.42)  # $BUJANG_OUTPUT_DIR/data.jsonl
event("test", {"accuracy": 0.98})
# {"time": 1764597960.123, "type": "train", "data": {"epoch": 1, "step": 100, "loss": 0.42}}

setup_jsonl()  # optional: the `logging` records to $BUJANG_OUTPUT_DIR/log.jsonl (type "log")
```

* `event()` does not go through `logging`; `setup_events(path, static={"rank": 0})` chooses its file
  (and values added to every line), `JsonlWriter(path)` writes a file of your own.
* `setup_jsonl()` adds a `logging` handler (on the root logger by default) writing the same shape,
  with `level`, `logger`, `message` and `exception` next to `data`; `extra={"type": "gpu", "data":
  {...}}` sets the type and the values of a record, the other `extra=` fields go in `data`.
* Both write to `$BUJANG_OUTPUT_DIR` (the current folder outside a job), one file per process:
  `data.<rank>.jsonl` when the job has several (`RANK` / `WORLD_SIZE`, `SLURM_PROCID` / `SLURM_NTASKS`).
* NaN and infinities, not JSON, are written as the strings `"nan"`, `"inf"`, `"-inf"`.

The Mila MNIST example ([bujang_example](https://github.com/milabench/bujang_example), `mnist/train.py`)
writes `train`, `test` and `epoch` events this way.
