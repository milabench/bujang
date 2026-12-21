Reports and plots
=================

A job writes its results in ``output/`` of its job folder (the early sync lands there too). The server
delivers the files of ``output/`` (the ``artifact_dirs`` setting adds other folders of the job folder): HTML reports, plots, metrics. The job page lists them, reports first; a
report opens in a new tab at ``/api/slurm/jobs/<job id>/artifacts/output/report.html``, so its
relative links (``img/loss.png``, ``plot.js``) load next to it. Nothing else of the job folder is
delivered (its ``script.sbatch`` holds the resolved secrets), nor links out of these folders.

Reports run sandboxed (``Content-Security-Policy: sandbox allow-scripts ...``): their scripts run in
an origin of their own and cannot call the bujang API, so a report cannot submit or cancel jobs.
They also cannot ``fetch()`` files next to them: embed the data (most plotting libraries do), or
set ``artifact_sandbox: false`` for reports you trust.

Data files and plots
--------------------

The data files of these folders feed the **Overview** tab of the job logs page, which plots them
with Vega-Lite (what Altair produces). By default they are the JSONL files (``*.jsonl``, ``*.ndjson``);
a plugin reads other formats with a data processor of its own (see below).

- ``GET /api/slurm/jobs/<job id>/data``: the files, each with the processor that read it and its
  events (the ``type`` of the lines), each with its role and its fields (type, count, min / max or
  the distinct values), cached until the file changes.
- ``GET /api/slurm/jobs/<job id>/data/rows?files=output/*.data&event=data&fields=rate,test&limit=50000``:
  the rows as a JSON array, each with ``_file`` and ``_name`` (the file name without its suffix).
  ``files`` takes comma separated paths or glob patterns, all files when absent; ``require=rate`` keeps
  only the rows that have these fields (the others do not count in ``limit``); ``role=log`` keeps the
  rows of one role (comma separated).

Any JSON object per line works. The lines are grouped by their ``type``; the values of ``data`` are spread next to the other keys, so the line
``{"time": 1764597960.1, "type": "train", "data": {"loss": 0.4}}`` becomes the row
``{"time": 1764597960.1, "type": "train", "loss": 0.4}``. Nested values keep their nesting, so a field
reads ``gpudata.0.power``. The rows URL is a data source for Altair as is:

.. code-block:: python

   alt.Chart(alt.Data(url=".../api/slurm/jobs/<job id>/data/rows?event=train", format=alt.DataFormat(type="json")))

Each event has a **role**: ``metric`` (plotted), ``log`` (the log view) or ``other`` (neither). A
``logging`` record (a ``level`` and a ``message``, or the type ``log``) is a log, the events ``line``,
``config``, ``meta``, ``start``, ``end``, ``stop`` and ``error`` are ``other``, the rest is ``metric``.

These are the generic rules. A file is read by a **data processor** (``bujang.plugin.DataProcessor``):
``match(path)`` says whether it takes the file, ``read(path)`` gives its rows with their event,
``role(event, row)`` the role of an event. bujang reads the JSONL files with ``JsonlProcessor``; a plugin
gives processors of its own from ``data_processors()``, tried before it: the first one whose ``match()``
takes a file reads it. Each file of ``GET .../data`` says its ``processor``.

The file can be anything. A file of records (JSON lines, CSV rows, ...) subclasses
``RecordProcessor``: a ``name``, the ``suffixes`` of its files and ``records(path)``, the generic rules make
the rows (``unwrap``, to override for records of another shape). ``bujang/instrumentation/reader/jsonl.py`` is the
template. bujang also ships ``CsvProcessor`` (``*.csv``, ``*.tsv`` with a header line, numbers parsed,
empty cells left out; a ``type`` column names the event), off by default.

.. code-block:: python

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

The job side does not change: ``bujang.instrumentation`` writes JSONL, and a job writes any format
a processor of the server reads.

.. _overview-layout:

Overview layout
---------------

.. figure:: /_static/screenshots/overview.png
   :alt: The Overview tab of a job
   :width: 100%

   The Overview tab of an 8-GPU job, with a layout file: progress, losses, throughput, GPUs, Gantt chart and time per lane.

The Overview tab shows panels: the log view (the rows of role ``log``), charts, and the media of the job. Its layout is JSON:

.. code-block:: json

   {"panels": [
     {"kind": "columns", "columns": [
       [{"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"}],
       [{"kind": "chart", "event": "train,test", "files": "output/*.jsonl", "spec": {"mark": "bar", "encoding": {}}}]
     ]},
     {"kind": "logs", "title": "Logs", "levels": ["info", "warning", "error"]}
   ]}

A chart draws the rows of its ``event`` (of its ``files``, all when absent) with a Vega-Lite ``spec``
(its data is the named dataset ``rows``), or with the fields of the chart builder (``mark``, ``x``, ``y``,
``aggregate``, ``color``, ``column``, ``row``, ``log_x``, ``log_y``, ``zero``); with neither, the page picks the
fields. ``skip`` leaves out the first x values of each event of each file (a warm-up), as the **skip** box next to its
title does: what is typed there is kept in the layout while it is edited. ``event`` takes several comma separated events; the spec tells their rows apart by ``type``
(``"filter": "datum.type === 'test'"``). The select of a param can list the values of a field of the rows, after "all"
(null): ``"bind": {"input": "select", "options": {"field": "epoch"}}``; what is picked stays when the rows change. The
inputs are on the line of the title. The Gantt chart has one, to zoom on an epoch (the ``span`` events with the name ``epoch`` and an ``epoch``). An ``artifacts`` panel shows the images, sounds and videos of the artifact
folders (``{"kind": "artifacts", "files": "output/samples/*.png"}``, all of them without ``files``). A
``files`` panel shows the tree of these folders, each file a download. A ``stats`` panel is a table of the
count, mean, std (of a sample, n - 1), min, median, p95, p99 and max of number fields, over all their rows
(``{"kind": "stats", "metrics": [{"event": "rate", "field": "rate", "title": "items/s"}]}``); its gear picks them.
``by`` of a metric, comma separated fields, makes a row per value of them, the largest total first, and ``show``
picks the statistics, ``total`` and ``busy`` too: ``{"kind": "stats", "metrics": [{"event": "span", "field": "seconds", "by": "task,name,worker"}], "show": ["total", "busy", "mean", "p95"]}`` says what each lane of the Gantt chart takes.
``busy`` is the total over the time from the first ``start`` to the last ``end`` of these rows. A
``columns`` panel puts up to 6 columns side by side, each a list of the other panels (one above the other on a
narrow page), of the same width or of the relative ``widths`` (``"widths": [2, 1]``: two thirds and one third; in
**Edit**, the width of each column).

The layout of a job is the first of:

1. the one saved for its **experiment**
2. the one saved for its **script**: the template it was submitted from (``meta/template.txt``,
   ``mila/mnist.sh`` is ``mnist``), else its job name (its id without the ``_<8 characters>`` suffix)
3. the first **layout file** for it in your config folders, ``~/.config/bujang/layouts/*.yaml`` (see below)
4. the one of a **plugin**: ``Plugin.overview_layout(job, data)`` (None leaves the job to the next), or a
   layout file ``layouts/*.yaml`` in its config folder
   (`bujang-mila <https://github.com/milabench/bujang/tree/main/plugins/bujang-mila>`__ has one for its MNIST
   example)
5. the **``overview_layout`` setting** (:doc:`Configuration </UserGuide/configuration>`)
6. the built-in one, ``bujang/defaults/layouts/default.yaml``: the progress bar (for a job with ``progress``
   events), the train loss (left axis) and the validation loss (right axis) over the steps next to the
   samples per second over the epochs, the GPU load and power next to the GPU memory, and the Gantt chart on
   two thirds of the width next to the time each of its lanes takes (for a job with the :ref:`GPU monitoring and timings <gpu-monitoring-and-timings>`), the log view next to the files

The built-in layout finds its fields by name: a ``loss`` (or ``train_loss``) with a ``step`` (or
``global_step``, ``iteration``, ``iter``, else ``epoch``), a ``val_loss`` (or the ``loss`` of an event ``val``,
``valid``, ``eval``, ``test``, ...), ``samples_per_second`` (or ``throughput``, ...) with an ``epoch`` (else a
step). A validation loss without step is drawn at the last step of its epoch. A job with only one of
the two charts gets it on the whole width, a job with neither a chart per plotted event.

A job of several processes, each writing its files (``data.<rank>.jsonl``, with a ``rank`` in their data:
``setup_events(static={"rank": 0})``), has a **Rank** list above the panels: they show the files of one rank, the
first by default, or all of them. A file without ``rank`` is told by its name, ``<name>.<rank>.jsonl``; the others are
always shown. What only one rank writes (the GPUs, the timings) is seen with that rank.

On the job page, the Overview tab shows where the layout comes from, and the list of the layout bar switches
to the others: those that come after it, and the layout files of other jobs. While the job runs it follows its data
(read every 30 s). The gear of a chart opens its
Vega-Lite editor (the title, the events, the files and the spec, with a preview). The **events** button of a log view adds the events of
the job to the messages, by type. **Edit** moves and
removes panels, splits a panel into columns, and adds Vega-Lite charts, progress bars, log views, artifacts,
file trees, stats and columns, to the layout or to a column. The progress bar is a Vega-Lite chart of the last ``progress``
event (``global_current_step``, ``global_total_step``, ``elapsed``), green at 100%. The **Explore data** layout (picked in the layout bar) plots the files, events
and fields of the job with a chart builder; its **Add to job layout** adds the chart being built to the
layout, or to one of its columns. The layout is then saved for the experiment, for the script, or as the default (the
setting); **Reset** removes the layout saved for the experiment or the script.

- ``GET /api/slurm/jobs/<job id>/overview/layout``: ``{layout, source: {kind, name}, keys: {experiment, script}, layouts, blocks}``; ``source`` says where it comes from, ``keys`` what a layout can be saved for,
  ``layouts`` the others (``{layout, source}``), ``blocks`` the charts of the built-in one.
- ``GET /api/slurm/overview/layouts``: the saved ones; ``POST /api/slurm/overview/layouts``
  ``{"scope": "experiment" | "script", "key": ..., "layout": {...}}`` saves one, ``"layout": null``
  removes it. They are kept in ``state.db`` (``overview_layouts``).

Overview of an experiment, a group, a project
---------------------------------------------

.. figure:: /_static/screenshots/experiment.png
   :alt: The Overview of an experiment
   :width: 100%

   The Overview of an experiment: the compare table of its jobs (arguments, state, step), and the loss and throughput of every job.

The page of an experiment, a group or a project (``/experiments/<name>``, ``/groups/<name>``,
``/projects/<name>``) has an **Overview \| Jobs** switch, on the Overview first (``?view=jobs``: the list of its
jobs). The Overview is the one of a job, on the data of all
its jobs (the most recent 200; pipeline runs through their steps): ``GET /api/slurm/collections/<organizer>/<value>/data``
lists their data files as ``<job id>/<file>`` with ``jobs`` (id, label, state, script arguments), and
``.../data/rows`` gives every row ``_job`` (the job id), ``_label`` and ``args`` (the script arguments of its job). A
chart colored by ``_job`` draws a line per job, by ``args.LR`` a color per learning rate.

A ``compare`` panel is a table of the jobs: a row each, with its short id (the ``_<8 characters>`` suffix of its
id, a link to the job), its label (``BUJANG_JOB_LABEL``), its state, its pipeline step (``BUJANG_PIPELINE_STEP``,
when a job has one), the arguments of its script (``args``: their names; absent, the ones that differ between
the jobs, the ``BUJANG_*`` ones left out) and a statistic of each metric. A click on a header sorts the rows;
the inputs under it filter them: a text the cell contains (``!text``: does not), or on numbers ``>0.9``, ``<=3``,
``=64``, ``!=0``, ``1..5``.

A metric has a conditional formatting: ``scale`` (``higher`` or ``lower``: the better end) colors the column from
red to green, the best value in bold; ``rules`` (``op``: ``<`` ``<=`` ``>`` ``>=`` ``==`` ``!=``, ``color``: ``good`` ``bad``
``warn`` ``info``) color a cell, the first rule it matches winning over the scale:

.. code-block:: yaml

   - kind: compare
     title: Jobs
     args: [LR, BATCH_SIZE]
     metrics:
       - {event: train, field: loss, stat: last}           # last, first, min, max, mean, count
       - {event: val, field: loss, stat: min, title: best val loss, scale: lower}
       - event: val
         field: accuracy
         rules: [{op: "<", value: 0.5, color: bad}, {op: ">=", value: 0.98, color: good}]

Without a saved layout the page shows the built-in comparison: that table (the last and best train and
validation loss, the mean throughput) and the loss and throughput charts colored by job. The layout is saved
for the experiment or the group (``POST /api/slurm/overview/layouts {"scope": "experiments", "key": "<name>", "layout": ...}``, in ``state.db``), and for a project in its repository: ``<project folder>/layouts/overview.yaml``,
versioned with its code. The MCP tools ``get_collection_overview_layout`` and ``save_overview_layout`` do the same.

Text between the panels
-----------------------

A ``text`` panel is a Markdown block in the layout itself, between the charts:

.. code-block:: yaml

   - kind: text
     title: 1. Is the label observable at all?
     text: |
       The net can only observe `theta + eta`, so no architecture beats a mean error of `S/2`.

       **What we wanted to see:** the points lying *on* the dashed line, not under it.
   - {kind: chart, event: result, x: bayes_floor, y: mean}

It renders without a card or a kind badge, so a run of them reads as prose rather than as a column
of boxes, and it fetches nothing. Use it to say what a chart is for and what the reader should look
for; that turns an Overview into a report someone can follow months later. At most 8 KiB each --
anything longer belongs in the collection's note below. Raw HTML is escaped, as it is in a note.

A ``text`` panel works in a column too, as a caption beside its chart. ``section`` remains the plain
header with an optional one-line ``subtitle``; ``text`` is for the paragraphs.

The note of a collection
------------------------

The panels say what the numbers are. They cannot say what the investigation was for, which arm is the
control, what has already been ruled out, or what a reader should conclude -- and that is what goes
missing between the day the jobs run and the day someone comes back to them.

So each collection has one **Markdown note**, shown above its panels, folded away when it is long. A
person writes it in the UI (*Add a note*, then *Edit*); an agent writes it with the MCP tools
``get_collection_notes`` and ``save_collection_notes``. Saving a blank note removes it.

It is a file, not a row in ``state.db``, so it survives an index rebuild and can be read, grepped and
diffed outside bujang:

- a project's is ``<project folder>/notes.md``, in its own repository, versioned with the code it
  describes -- the rule its Overview layout already follows;
- every other scope's is ``notes/<scope>/<key>.md`` in the local cache, next to ``dashboards.json``.
  A key that is already a legal file name keeps it (experiment ``lr-sweep`` is
  ``notes/experiments/lr-sweep.md``); anything else is slugged and tagged with a short hash of the
  exact key, so two keys that slug the same keep separate files.

``GET`` and ``POST /api/slurm/collections/<organizer>/<value>/notes`` (``{"markdown": ...}``) read and
write it; at most 256 KB. Raw HTML in a note is **not** rendered -- it is escaped before the Markdown
is parsed, since a note written by one person (or one agent) is shown to everyone who opens the page.

Layout files
------------

A layout file is the same layout in YAML, the Vega-Lite specs in it:

.. code-block:: yaml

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

(Quote the ``"y"`` keys: YAML 1.1 reads a bare ``y`` as a boolean in some tools.)

The specs of the built-in layout use fields found in the data: ``${loss.event}``, ``${loss.field}``, ``${loss.x}``,
``${loss.filter}``, the same for ``val.``, ``${val.groupby}``, and ``${throughput.event}``, ``${throughput.field}``,
``${throughput.x}``, ``${throughput.title}``. Without one, the list item it is in (a panel, a layer, a transform)
is left out (``needs: [loss.event]`` leaves out the panel). Columns left with one column of panels take the whole width. ``kind: events`` is a chart per
plotted event the other panels do not draw, for a job with neither loss nor throughput. A file that is not
valid is skipped with a warning in the log.
