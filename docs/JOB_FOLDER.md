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
* `projects`: `projects/<project>/<job id>`, the registered project of the submission (`project`,
  kept in `meta/project.txt`), else the `BUJANG_PROJECT` argument of the script (the `project_argument`
  setting). bujang mirrors each project folder into its repository, see [Projects](#projects-jobs-linked-into-a-code-repository).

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

## Projects: jobs linked into a code repository

The **Projects** section (`/projects`, `/projects/<name>`; opt-in for a host embedding the UI) registers a code
repository of this machine as a project: a name, the repository path and a folder inside it
(`project_folder`, `bujang` by default). Everything bujang keeps for the project is in that folder:

```
~/work/my-repo/bujang/README.md                    what the folder is, for people and coding agents
~/work/my-repo/bujang/jobs/train_ab12  -> <local cache>/jobs/train_ab12   (absolute: unrelated folders)
~/work/my-repo/bujang/jobs/run_cd34    -> <local cache>/jobs/run_cd34     a pipeline run, its steps inside
~/work/my-repo/bujang/experiments/lr-sweep/train_ab12 -> ../../jobs/train_ab12
~/work/my-repo/bujang/groups/baselines/train_ab12     -> ../../jobs/train_ab12
~/work/my-repo/bujang/profiles.yaml                <name>: [sbatch args] | {cluster, args, description}
~/work/my-repo/bujang/clusters.yaml                <cluster>: {profiles: {...}, scripts: dir | [dirs]}
~/work/my-repo/bujang/scripts/<cluster>/*.sh       scripts of one cluster, pipeline/*.json its pipelines
~/work/my-repo/bujang/scripts/common/              the ones of every cluster
```

What git keeps of it is up to the repository: the `jobs/` links only make sense on this machine, the
configuration is meant to be versioned with the code.

**Jobs.** A job belongs to a project when it is submitted with `project=<name>` (`POST /submit`,
`/pipeline/run`, `/pipeline/run/<name>`, the MCP `submit_job` / `run_pipeline` tools, the project picker of the
Submit page), when its script has `export BUJANG_PROJECT=<name>`, or when it uses a script or pipeline of the
project. An unknown project is refused at submission. A pipeline run gives its project to its steps; a rerun
keeps it. The links follow the `projects/` organizer folder of the local cache: made at submission, refreshed
after each sync and book keeping, the stale ones removed. Only the links that point into the local cache are
touched.

**The project comes first.** The experiments and groups of a project's jobs (`project_organizers`) are made
in the project folder, as links relative to its `jobs/`, and not in the local cache's `experiments/` and
`groups/` (the jobs page filters still list them). Archiving a project's jobs replaces `jobs/<id>` with the job
folder itself: the experiment and group links keep working as they are. A project job archived through its
experiment or group goes into the project's `jobs/` too. Registering a project moves the views of its jobs
into it, removing it brings them back into the local cache.

**Scripts, pipelines, profiles.** The configuration of the project is read on every use (edit the files, no
reload). Its items are named `<project>:<name>`: `myrepo:train.sh`, `myrepo:mila/train.sh` (one cluster's),
`myrepo:sweep` (a pipeline), `myrepo:a100` (a profile, `myrepo:mila/a100` to pick the cluster). They are listed
with the global ones (`GET /templates`, `/pipeline/template/list`, `/profiles`) and saved into the project
folder by the usual routes and MCP tools (a `<project>:` name, or `project=` on `save_template` /
`save_pipeline` / `save_profile`). In a project (a pipeline of the project, or a run tagged for it) a bare name
is looked up in the project first, then in the global ones: a project pipeline says `"script": "train.sh",
"profile": "a100"`. `clusters.yaml` adds profiles and script folders to the clusters bujang knows; the clusters
themselves (ssh, folders) stay in the bujang configuration.

Coding agents: the MCP server tells them to call `list_projects` (name, repository path, folders, its scripts,
pipelines and profiles) and, when their working directory is inside a project, to pass `project=<name>`.

The registry is `<local cache>/projects.yaml` (not `state.db`: deleting the index keeps it). Registering
and removing need a server that allows edits (`settings_writable`, on with `bujang serve`):
`GET /api/slurm/projects`, `POST /api/slurm/projects {"name", "path", "folder"?}` (registering again
changes the folder, the links move), `DELETE /api/slurm/projects/<name>` (its links leave the
repository, its configuration stays, the jobs keep their tag), `POST /api/slurm/projects/sync {"name"?}`
(relink now).

## Archiving and cleanup (Janitor page)

`jobs/` holds every job, so it grows forever and every full scan (the hourly book keeping, `bujang
organize`) gets slower. The **Cleanup** card of the Janitor page (`/janitor#cleanup`) shrinks it:

* **Archive an experiment, a group or a project** (`POST /api/slurm/janitor/archive {"organizer": "experiments",
  "value": "exp1", "dry_run": false}`): the job folders move from `jobs/` to
  `experiments/exp1/<job id>/`, replacing the link that was there, with `meta/archived.json` saying where they
  came from. A registered project's jobs go into its repository instead, `<repo>/<folder>/jobs/<job id>/`
  where their link was (the Archive button of the project, or `"organizer": "projects"`): they live there from
  then on, deleting them deletes the jobs; forgetting the project keeps them. The other organizers link to the new place, the pipeline runs that use them as steps follow,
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
delivers the files of `output/` (the `artifact_dirs` setting adds other folders of the job folder): HTML reports, plots, metrics. The job page lists them, reports first; a
report opens in a new tab at `/api/slurm/jobs/<job id>/artifacts/output/report.html`, so its
relative links (`img/loss.png`, `plot.js`) load next to it. Nothing else of the job folder is
delivered (its `script.sbatch` holds the resolved secrets), nor links out of these folders.

Reports run sandboxed (`Content-Security-Policy: sandbox allow-scripts ...`): their scripts run in
an origin of their own and cannot call the bujang API, so a report cannot submit or cancel jobs.
They also cannot `fetch()` files next to them: embed the data (most plotting libraries do), or
set `artifact_sandbox: false` for reports you trust.

### Data files and plots

The data files of these folders feed the **Overview** tab of the job logs page, which plots them
with Vega-Lite (what Altair produces). By default they are the JSONL files (`*.jsonl`, `*.ndjson`);
a plugin reads other formats with a data processor of its own (see below).

* `GET /api/slurm/jobs/<job id>/data`: the files, each with the processor that read it and its
  events (the `type` of the lines), each with its role and its fields (type, count, min / max or
  the distinct values), cached until the file changes.
* `GET /api/slurm/jobs/<job id>/data/rows?files=output/*.data&event=data&fields=rate,test&limit=50000`:
  the rows as a JSON array, each with `_file` and `_name` (the file name without its suffix).
  `files` takes comma separated paths or glob patterns, all files when absent; `require=rate` keeps
  only the rows that have these fields (the others do not count in `limit`); `role=log` keeps the
  rows of one role (comma separated).

Any JSON object per line works. The lines are grouped by their `type`; the values of `data` are spread next to the other keys, so the line
`{"time": 1764597960.1, "type": "train", "data": {"loss": 0.4}}` becomes the row
`{"time": 1764597960.1, "type": "train", "loss": 0.4}`. Nested values keep their nesting, so a field
reads `gpudata.0.power`. The rows URL is a data source for Altair as is:

```python
alt.Chart(alt.Data(url=".../api/slurm/jobs/<job id>/data/rows?event=train", format=alt.DataFormat(type="json")))
```

Each event has a **role**: `metric` (plotted), `log` (the log view) or `other` (neither). A
`logging` record (a `level` and a `message`, or the type `log`) is a log, the events `line`,
`config`, `meta`, `start`, `end`, `stop` and `error` are `other`, the rest is `metric`.

These are the generic rules. A file is read by a **data processor** (`bujang.plugin.DataProcessor`):
`match(path)` says whether it takes the file, `read(path)` gives its rows with their event,
`role(event, row)` the role of an event. bujang reads the JSONL files with `JsonlProcessor`; a plugin
gives processors of its own from `data_processors()`, tried before it: the first one whose `match()`
takes a file reads it. Each file of `GET .../data` says its `processor`.

The file can be anything. A file of records (JSON lines, CSV rows, ...) subclasses
`RecordProcessor`: a `name`, the `suffixes` of its files and `records(path)`, the generic rules make
the rows (`unwrap`, to override for records of another shape). `bujang/instrumentation/reader/jsonl.py` is the
template. bujang also ships `CsvProcessor` (`*.csv`, `*.tsv` with a header line, numbers parsed,
empty cells left out; a `type` column names the event), off by default.

```python
import json

from bujang.plugin import LOG, METRIC, CsvProcessor, DataProcessor, JsonlProcessor, Plugin, RecordProcessor


class Bench(JsonlProcessor):  # JSONL files of another shape
    name = "bench"

    def match(self, path):  # first(): the first object of the file, or None
        return super().match(path) and "kind" in (self.first(path) or {})

    def unwrap(self, record):  # (event, row) of a record, None to skip it
        return record["kind"], record.get("values", {})

    def role(self, event, row):  # the schema takes the role of an event's first row
        return LOG if event == "note" else METRIC


class KeyValue(RecordProcessor):  # another file of records: step=1 loss=0.5
    name = "kv"
    suffixes = (".kv",)  # match() takes these names; stem() removes them for `_name`

    def records(self, path):  # any Python value per record; skip what cannot be read
        with open(path) as fp:
            for line in fp:
                yield dict(item.split("=", 1) for item in line.split() if "=" in item)


class Summary(DataProcessor):  # not records: the rows themselves
    name = "summary"

    def match(self, path):  # called on every file of the artifact folders: keep it cheap
        return path.endswith(".summary.json")

    def read(self, path):  # (event, row) pairs, lazily
        with open(path) as fp:
            yield "summary", json.load(fp)


class MyPlugin(Plugin):
    def data_processors(self):
        return [Bench, KeyValue, Summary, CsvProcessor]
```

The job side does not change: `bujang.instrumentation` writes JSONL, and a job writes any format
a processor of the server reads.

### Overview layout

The Overview tab shows panels: the log view (the rows of role `log`), charts, and the media of the job. Its layout is JSON:

```json
{"panels": [
  {"kind": "columns", "columns": [
    [{"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"}],
    [{"kind": "chart", "event": "train,test", "files": "output/*.jsonl", "spec": {"mark": "bar", "encoding": {}}}]
  ]},
  {"kind": "logs", "title": "Logs", "levels": ["info", "warning", "error"]}
]}
```

A chart draws the rows of its `event` (of its `files`, all when absent) with a Vega-Lite `spec`
(its data is the named dataset `rows`), or with the fields of the chart builder (`mark`, `x`, `y`,
`aggregate`, `color`, `column`, `row`, `log_x`, `log_y`, `zero`); with neither, the page picks the
fields. `skip` leaves out the first x values of each event of each file (a warm-up), as the **skip** box next to its
title does: what is typed there is kept in the layout while it is edited. `event` takes several comma separated events; the spec tells their rows apart by `type`
(`"filter": "datum.type === 'test'"`). The select of a param can list the values of a field of the rows, after "all"
(null): `"bind": {"input": "select", "options": {"field": "epoch"}}`; what is picked stays when the rows change. The
inputs are on the line of the title. The Gantt chart has one, to zoom on an epoch (the `span` events with the name `epoch` and an `epoch`). An `artifacts` panel shows the images, sounds and videos of the artifact
folders (`{"kind": "artifacts", "files": "output/samples/*.png"}`, all of them without `files`). A
`files` panel shows the tree of these folders, each file a download. A `stats` panel is a table of the
count, mean, std (of a sample, n - 1), min, median, p95, p99 and max of number fields, over all their rows
(`{"kind": "stats", "metrics": [{"event": "rate", "field": "rate", "title": "items/s"}]}`); its gear picks them.
`by` of a metric, comma separated fields, makes a row per value of them, the largest total first, and `show`
picks the statistics, `total` and `busy` too: `{"kind": "stats", "metrics": [{"event": "span", "field": "seconds",
"by": "task,name,worker"}], "show": ["total", "busy", "mean", "p95"]}` says what each lane of the Gantt chart takes.
`busy` is the total over the time from the first `start` to the last `end` of these rows. A
`columns` panel puts up to 6 columns side by side, each a list of the other panels (one above the other on a
narrow page), of the same width or of the relative `widths` (`"widths": [2, 1]`: two thirds and one third; in
**Edit**, the width of each column).

The layout of a job is the first of:

1. the one saved for its **experiment**
2. the one saved for its **script**: the template it was submitted from (`meta/template.txt`,
   `mila/mnist.sh` is `mnist`), else its job name (its id without the `_<8 characters>` suffix)
3. the first **layout file** for it in your config folders, `~/.config/bujang/layouts/*.yaml` (see below)
4. the one of a **plugin**: `Plugin.overview_layout(job, data)` (None leaves the job to the next), or a
   layout file `layouts/*.yaml` in its config folder
   ([bujang-mila](https://github.com/milabench/bujang/tree/main/contrib/bujang-mila) has one for its MNIST
   example)
5. the **`overview_layout` setting** ([Configuration](CONFIGURATION.md))
6. the built-in one, `bujang/defaults/layouts/default.yaml`: the progress bar (for a job with `progress`
   events), the train loss (left axis) and the validation loss (right axis) over the steps next to the
   samples per second over the epochs, the GPU load and power next to the GPU memory, and the Gantt chart on
   two thirds of the width next to the time each of its lanes takes (for a job with the [GPU monitoring and timings](#gpu-monitoring-and-timings)), the log view next to the files

The built-in layout finds its fields by name: a `loss` (or `train_loss`) with a `step` (or
`global_step`, `iteration`, `iter`, else `epoch`), a `val_loss` (or the `loss` of an event `val`,
`valid`, `eval`, `test`, ...), `samples_per_second` (or `throughput`, ...) with an `epoch` (else a
step). A validation loss without step is drawn at the last step of its epoch. A job with only one of
the two charts gets it on the whole width, a job with neither a chart per plotted event.

A job of several processes, each writing its files (`data.<rank>.jsonl`, with a `rank` in their data:
`setup_events(static={"rank": 0})`), has a **Rank** list above the panels: they show the files of one rank, the
first by default, or all of them. A file without `rank` is told by its name, `<name>.<rank>.jsonl`; the others are
always shown. What only one rank writes (the GPUs, the timings) is seen with that rank.

On the job page, the Overview tab shows where the layout comes from, and the list of the layout bar switches
to the others: those that come after it, and the layout files of other jobs. While the job runs it follows its data
(read every 30 s). The gear of a chart opens its
Vega-Lite editor (the title, the events, the files and the spec, with a preview). The **events** button of a log view adds the events of
the job to the messages, by type. **Edit** moves and
removes panels, splits a panel into columns, and adds Vega-Lite charts, progress bars, log views, artifacts,
file trees, stats and columns, to the layout or to a column. The progress bar is a Vega-Lite chart of the last `progress`
event (`global_current_step`, `global_total_step`, `elapsed`), green at 100%. The **Explore data** layout (picked in the layout bar) plots the files, events
and fields of the job with a chart builder; its **Add to job layout** adds the chart being built to the
layout, or to one of its columns. The layout is then saved for the experiment, for the script, or as the default (the
setting); **Reset** removes the layout saved for the experiment or the script.

* `GET /api/slurm/jobs/<job id>/overview/layout`: `{layout, source: {kind, name}, keys: {experiment,
  script}, layouts, blocks}`; `source` says where it comes from, `keys` what a layout can be saved for,
  `layouts` the others (`{layout, source}`), `blocks` the charts of the built-in one.
* `GET /api/slurm/overview/layouts`: the saved ones; `POST /api/slurm/overview/layouts`
  `{"scope": "experiment" | "script", "key": ..., "layout": {...}}` saves one, `"layout": null`
  removes it. They are kept in `state.db` (`overview_layouts`).

### Overview of an experiment, a group, a project

The page of an experiment, a group or a project (`/experiments/<name>`, `/groups/<name>`,
`/projects/<name>`) has an **Overview | Jobs** switch, on the Overview first (`?view=jobs`: the list of its
jobs). The Overview is the one of a job, on the data of all
its jobs (the most recent 200; pipeline runs through their steps): `GET /api/slurm/collections/<organizer>/<value>/data`
lists their data files as `<job id>/<file>` with `jobs` (id, label, state, script arguments), and
`.../data/rows` gives every row `_job` (the job id), `_label` and `args` (the script arguments of its job). A
chart colored by `_job` draws a line per job, by `args.LR` a color per learning rate.

A `compare` panel is a table of the jobs: a row each, with its short id (the `_<8 characters>` suffix of its
id, a link to the job), its label (`BUJANG_JOB_LABEL`), its state, its pipeline step (`BUJANG_PIPELINE_STEP`,
when a job has one), the arguments of its script (`args`: their names; absent, the ones that differ between
the jobs, the `BUJANG_*` ones left out) and a statistic of each metric. A click on a header sorts the rows;
the inputs under it filter them: a text the cell contains (`!text`: does not), or on numbers `>0.9`, `<=3`,
`=64`, `!=0`, `1..5`.

A metric has a conditional formatting: `scale` (`higher` or `lower`: the better end) colors the column from
red to green, the best value in bold; `rules` (`op`: `<` `<=` `>` `>=` `==` `!=`, `color`: `good` `bad`
`warn` `info`) color a cell, the first rule it matches winning over the scale:

```yaml
- kind: compare
  title: Jobs
  args: [LR, BATCH_SIZE]
  metrics:
    - {event: train, field: loss, stat: last}           # last, first, min, max, mean, count
    - {event: val, field: loss, stat: min, title: best val loss, scale: lower}
    - event: val
      field: accuracy
      rules: [{op: "<", value: 0.5, color: bad}, {op: ">=", value: 0.98, color: good}]
```

Without a saved layout the page shows the built-in comparison: that table (the last and best train and
validation loss, the mean throughput) and the loss and throughput charts colored by job. The layout is saved
for the experiment or the group (`POST /api/slurm/overview/layouts {"scope": "experiments", "key": "<name>",
"layout": ...}`, in `state.db`), and for a project in its repository: `<project folder>/layouts/overview.yaml`,
versioned with its code. The MCP tools `get_collection_overview_layout` and `save_overview_layout` do the same.

### Layout files

A layout file is the same layout in YAML, the Vega-Lite specs in it:

```yaml
# ~/.config/bujang/layouts/mnist.yaml
name: MNIST                  # in the list of the page (else the name of the file)
jobs: mnist_*                # or a list: patterns of scripts or job ids (else the script the file is named after)
panels:
  - use: progress            # a panel of the built-in layout: progress, loss, throughput, gpu, gpu_memory, gantt, span_stats, events, logs, files
  - kind: columns
    columns:
      - - use: loss
          title: Cross entropy   # its other keys win over the built-in ones
      - - kind: chart
          title: Accuracy
          event: test
          needs: {test: [epoch, accuracy]}   # left out when the job has no such event and fields
          spec:
            mark: {type: line, point: true}
            encoding:
              x: {field: epoch, type: quantitative}
              "y": {field: accuracy, type: quantitative}
            width: container
            height: 320
  - kind: artifacts
    files: output/samples/*.png
  - use: logs
```

(Quote the `"y"` keys: YAML 1.1 reads a bare `y` as a boolean in some tools.)

The specs of the built-in layout use fields found in the data: `${loss.event}`, `${loss.field}`, `${loss.x}`,
`${loss.filter}`, the same for `val.`, `${val.groupby}`, and `${throughput.event}`, `${throughput.field}`,
`${throughput.x}`, `${throughput.title}`. Without one, the list item it is in (a panel, a layer, a transform)
is left out (`needs: [loss.event]` leaves out the panel). Columns left with one column of panels take the whole width. `kind: events` is a chart per
plotted event the other panels do not draw, for a job with neither loss nor throughput. A file that is not
valid is skipped with a warning in the log.

### Writing JSONL data

`bujang.instrumentation` writes these lines from a job. It uses the standard library only, so a job installs
bujang without the server: `pip install --no-deps bujang`. One line per call, `time` in epoch
seconds, the values in `data`:

```python
import logging

from bujang.instrumentation import event, setup_events

# one call: the events, the `logging` records and the GPU samples, each kind in its own file
setup_events(attach_logging=True, instruments=["gpu"])

event("train", epoch=1, step=100, loss=0.42)  # $BUJANG_OUTPUT_DIR/data.jsonl
event("test", {"accuracy": 0.98})
# {"time": 1764597960.123, "type": "train", "data": {"epoch": 1, "step": 100, "loss": 0.42}}
logging.getLogger("mnist").info("saved")  # log.jsonl (type "log")
# and gpu.jsonl: a "gpu" event per GPU, every second
```

* `setup_events()` sets the writer of `event()`; without it, `event()` writes to data.jsonl alone.
  `static={"rank": 0}` adds values to every line. `event_writer(...)` takes the same arguments and gives a
  writer of your own (`log = event_writer(); log.event(...)`), `JsonlWriter(path)` a file of your own.
* `attach_logging=True` adds a `logging` handler to the root logger (a logger or its name: that one
  only). Its lines have `level`, `logger`, `message` and `exception` next to `data`;
  `extra={"type": "gpu", "data": {...}}` sets the type and the values of a record, the other `extra=`
  fields go in `data`.
* `files`: which event types go to a file of their own, by type: by default `{"log": "log", "gpu": "gpu",
  "cpu": "cpu", "io": "io", "network": "network"}`; `files={}` puts everything in data.jsonl,
  `files={"log": "log"}` only the logs apart. A value is relative to the output folder (`"metrics/gpu"`
is `$BUJANG_OUTPUT_DIR/metrics/gpu.jsonl`), `.jsonl` added when it has no extension; an absolute path is
used as it is. With several processes the rank goes before the extension: `gpu.3.jsonl`.
* `writer.close()` (or `with`) detaches the handler and stops the instruments.
* Everything goes to `$BUJANG_OUTPUT_DIR` (the current folder outside a job), one file per process:
  `data.<rank>.jsonl` when the job has several (`RANK` / `WORLD_SIZE`, `SLURM_PROCID` / `SLURM_NTASKS`).
* NaN and infinities, not JSON, are written as the strings `"nan"`, `"inf"`, `"-inf"`.

### Other backends (wandb)

The events can go elsewhere than (or as well as) the JSON lines file. `bujang/instrumentation/writer/`
has one module per backend: `jsonl` (the default), `wandb` and `null` (nowhere: a rank that writes nothing). Pick the backend in the code, or with
`BUJANG_EVENT_BACKEND` when the code does not say:

```python
from bujang.instrumentation import event_writer, setup_events

log = event_writer("wandb", project="mnist")  # wandb.init(project="mnist") unless a run is active
log.event("train", epoch=1, loss=0.42)  # wandb.log({"train/epoch": 1, "train/loss": 0.42})

setup_events(backend="jsonl,wandb", project="mnist")  # event() writes to both
```

A backend is an `EventWriter` subclass that implements `write(line)` and takes the keywords `path`,
`static` and its own options. Another package registers one with the entry point group
`bujang.event_writers` (`mlflow = "my_package.writer:MlflowWriter"`). Backends load inside the job,
without the bujang plugins. The job page only plots the JSON lines files, so keep `jsonl` in the list
if you want plots there. wandb does not get the `logging` records (it keeps the job's output itself).

### Reading the files as they grow, and validating them

`JsonlTail(path)` (`FolderTail(folder)` for every file of a folder) returns only the records added
since its last `read()`. Each sync from the cluster replaces the file, so the reader compares a
fingerprint of the file's head to tell a sync apart from a rewrite:

* After a sync, it reads from where it stopped. A half-written last line waits for the next read.
* After a rewrite (the job restarted), it reads the file from the start and sets `restarted`.

`state()` returns the reader's position as JSON, so a later process can continue from it.

`bujang.instrumentation.validation` uses it to check a running job's files with scripts, not an LLM.
The built-in validators:

| Check | Severity | Finds |
| --- | --- | --- |
| `log-errors` | error | log records at error or critical level, or with an exception; the same error on several ranks is one issue naming the rank where it happened first |
| `non-finite` | error | NaN or infinite values in an event's data (a diverged loss) |
| `stalled` | warning | no training event for 20 min, or 3 times the longest gap seen between two (log records and instrument samples do not count) |
| `hung` | warning | the GPUs busy but no training event for as long: a collective waiting forever (NCCL keeps the GPUs at 100%) |
| `gpu-idle` | warning | every GPU idle for 10 min after being busy, or some of them while the others work |
| `gpu-imbalance` | warning | a GPU's mean load over 5 min 40 points under the busiest one |
| `gpu-limits` | warning | a GPU's memory 98% full, or at 87 °C or more |
| `dataloader-bound` | warning | the loop waits for its batches more than 25% of the time (`TimedIterator` spans) |
| `rate-drop` | warning | the throughput of a window of batches under 70% of the best window |
| `straggler` | warning | a rank waits for its data much more than the others (the `timing` events of every rank) |
| `restarts` | warning | the run went back to its first step (no checkpoint resumed), or started over 3 times |

The rank of a record is `data.rank` (`static={"rank": rank}`), else the `.<rank>.jsonl` of its file
(`rank_of`). The progress checks need training events while the run goes: a job writing only at the end
of long epochs should write a `progress` event every few minutes.

```python
from bujang.instrumentation.validation import Validation

validation = Validation(job_output_folder)
new_issues = validation.run()  # call again after each sync: only new records, only new issues
```

```bash
python -m bujang.instrumentation.validation <folder> --watch 60 --exit-on error   # exit 1 at the first error
```

A plugin adds validators with `Plugin.validators()`, which returns `Validator` subclasses or
configured objects. Each job gets its own copy, because a validator keeps state about the job it
reads. `bujang.plugin.validators(plugins)` lists the built-in validators followed by the plugins'
validators.

### GPU monitoring and timings

With [voir](https://github.com/breuleux/voir) installed (`pip install "bujang[instrumentation]"`, or
`pip install "voir[cuda]"` next to `pip install --no-deps bujang`), the writer samples the instruments, by
the first process of each node (one module each in `bujang/instrumentation/instrument/`):

```python
# gpu.jsonl: device, load (0 to 1), memory_used, memory_total (MB), temperature, power (W)
setup_events(instruments=["gpu"])
setup_events(instruments=["gpu", "cpu", "io", "network"], interval=5)  # more of them, less often
setup_events()  # none
```

`TimedIterator` times a training loop. The timings are device events (`torch.cuda.Event`), read and written
at the end of the epoch: nothing is synchronized during it.

```python
from bujang.instrumentation import TimedDataset, TimedIterator

loader = DataLoader(TimedDataset(dataset), num_workers=4, ...)  # optional: what the workers do
loader = TimedIterator(loader, device=device)  # device: for the batch sizes, with torch.distributed
for epoch in range(epochs):
    for x, y in loader:
        ...
    loader.record_lap("epoch_end")
```

| type | data |
|---|---|
| `span` | a bar of a Gantt chart: `name`, `task`, `start`, `end` (epoch seconds), `seconds`, `batch`. The `name` is the lane of the chart (the task is in `task`): `dataloader.init`: the iterator and its first batch; `dataloader.next`: waiting for a batch; `body`: the body of the loop, on the device; `dataset.load`: a batch made by a data loader worker (`worker`, a lane per worker, with `TimedDataset`); the lane is `<task>.<name>`, `.w<worker>` added for the workers |
| `rate` | the throughput of a batch: `rate` (items/s, over every process), `batch_size`, `elapsed`, `start`, `end` |
| `lap` | the code went through `name`: `at`, `elapsed` (since the iterator was made); `iter_create`, `iter_start`, `iter_end` and those of `record_lap()` |

In the layout editor, **Gantt** draws the spans, **GPU** the load and the power of the GPUs.

The Mila MNIST example ([bujang_example](https://github.com/milabench/bujang_example), `mnist/train.py`)
writes `train`, `test` and `epoch` events this way.
