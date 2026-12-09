Instrumentation
===============

.. _writing-jsonl-data:

Writing JSONL data
------------------

``bujang.instrumentation`` writes these lines from a job. It uses the standard library only, so a job installs
bujang without the server: ``pip install --no-deps bujang``. One line per call, ``time`` in epoch
seconds, the values in ``data``:

.. code-block:: python

   import logging

   from bujang.instrumentation import event, setup_events

   # one call: the events, the `logging` records and the GPU samples, each kind in its own file
   setup_events(attach_logging=True, instruments=["gpu"])

   event("train", epoch=1, step=100, loss=0.42)  # $BUJANG_OUTPUT_DIR/data.jsonl
   event("test", {"accuracy": 0.98})
   # {"time": 1764597960.123, "type": "train", "data": {"epoch": 1, "step": 100, "loss": 0.42}}
   logging.getLogger("mnist").info("saved")  # log.jsonl (type "log")
   # and gpu.jsonl: a "gpu" event per GPU, every second

- ``setup_events()`` sets the writer of ``event()``; without it, ``event()`` writes to data.jsonl alone.
  ``static={"rank": 0}`` adds values to every line. ``event_writer(...)`` takes the same arguments and gives a
  writer of your own (``log = event_writer(); log.event(...)``), ``JsonlWriter(path)`` a file of your own.
- ``attach_logging=True`` adds a ``logging`` handler to the root logger (a logger or its name: that one
  only). Its lines have ``level``, ``logger``, ``message`` and ``exception`` next to ``data``;
  ``extra={"type": "gpu", "data": {...}}`` sets the type and the values of a record, the other ``extra=``
  fields go in ``data``.
- ``files``: which event types go to a file of their own, by type: by default ``{"log": "log", "gpu": "gpu", "cpu": "cpu", "io": "io", "network": "network"}``; ``files={}`` puts everything in data.jsonl,
  ``files={"log": "log"}`` only the logs apart. A value is relative to the output folder (``"metrics/gpu"``
  is ``$BUJANG_OUTPUT_DIR/metrics/gpu.jsonl``), ``.jsonl`` added when it has no extension; an absolute path is
  used as it is. With several processes the rank goes before the extension: ``gpu.3.jsonl``.
- ``writer.close()`` (or ``with``) detaches the handler and stops the instruments.
- Everything goes to ``$BUJANG_OUTPUT_DIR`` (the current folder outside a job), one file per process:
  ``data.<rank>.jsonl`` when the job has several (``RANK`` / ``WORLD_SIZE``, ``SLURM_PROCID`` / ``SLURM_NTASKS``).
- NaN and infinities, not JSON, are written as the strings ``"nan"``, ``"inf"``, ``"-inf"``.

Other backends (wandb)
----------------------

The events can go elsewhere than (or as well as) the JSON lines file. ``bujang/instrumentation/writer/``
has one module per backend: ``jsonl`` (the default), ``wandb`` and ``null`` (nowhere: a rank that writes nothing). Pick the backend in the code, or with
``BUJANG_EVENT_BACKEND`` when the code does not say:

.. code-block:: python

   from bujang.instrumentation import event_writer, setup_events

   log = event_writer("wandb", project="mnist")  # wandb.init(project="mnist") unless a run is active
   log.event("train", epoch=1, loss=0.42)  # wandb.log({"train/epoch": 1, "train/loss": 0.42})

   setup_events(backend="jsonl,wandb", project="mnist")  # event() writes to both

A backend is an ``EventWriter`` subclass that implements ``write(line)`` and takes the keywords ``path``,
``static`` and its own options. Another package registers one with the entry point group
``bujang.event_writers`` (``mlflow = "my_package.writer:MlflowWriter"``). Backends load inside the job,
without the bujang plugins. The job page only plots the JSON lines files, so keep ``jsonl`` in the list
if you want plots there. wandb does not get the ``logging`` records (it keeps the job's output itself).

.. _validation:

Reading the files as they grow, and validating them
---------------------------------------------------

``JsonlTail(path)`` (``FolderTail(folder)`` for every file of a folder) returns only the records added
since its last ``read()``. Each sync from the cluster replaces the file, so the reader compares a
fingerprint of the file's head to tell a sync apart from a rewrite:

- After a sync, it reads from where it stopped. A half-written last line waits for the next read.
- After a rewrite (the job restarted), it reads the file from the start and sets ``restarted``.

``state()`` returns the reader's position as JSON, so a later process can continue from it.

``bujang.instrumentation.validation`` uses it to check a running job's files with scripts, not an LLM.
The built-in validators:

.. list-table::
   :header-rows: 1

   * - Check
     - Severity
     - Finds
   * - ``log-errors``
     - error
     - log records at error or critical level, or with an exception; the same error on several ranks is one issue naming the rank where it happened first
   * - ``non-finite``
     - error
     - NaN or infinite values in an event's data (a diverged loss)
   * - ``stalled``
     - warning
     - no training event for 20 min, or 3 times the longest gap seen between two (log records and instrument samples do not count)
   * - ``hung``
     - warning
     - the GPUs busy but no training event for as long: a collective waiting forever (NCCL keeps the GPUs at 100%)
   * - ``gpu-idle``
     - warning
     - every GPU idle for 10 min after being busy, or some of them while the others work
   * - ``gpu-imbalance``
     - warning
     - a GPU's mean load over 5 min 40 points under the busiest one
   * - ``gpu-limits``
     - warning
     - a GPU's memory 98% full, or at 87 °C or more
   * - ``dataloader-bound``
     - warning
     - the loop waits for its batches more than 25% of the time (``TimedIterator`` spans)
   * - ``rate-drop``
     - warning
     - the throughput of a window of batches under 70% of the best window
   * - ``straggler``
     - warning
     - a rank waits for its data much more than the others (the ``timing`` events of every rank)
   * - ``restarts``
     - warning
     - the run went back to its first step (no checkpoint resumed), or started over 3 times

The rank of a record is ``data.rank`` (``static={"rank": rank}``), else the ``.<rank>.jsonl`` of its file
(``rank_of``). The progress checks need training events while the run goes: a job writing only at the end
of long epochs should write a ``progress`` event every few minutes.

.. code-block:: python

   from bujang.instrumentation.validation import Validation

   validation = Validation(job_output_folder)
   new_issues = validation.run()  # call again after each sync: only new records, only new issues

.. code-block:: bash

   python -m bujang.instrumentation.validation <folder> --watch 60 --exit-on error   # exit 1 at the first error

A plugin adds validators with ``Plugin.validators()``, which returns ``Validator`` subclasses or
configured objects. Each job gets its own copy, because a validator keeps state about the job it
reads. ``bujang.plugin.validators(plugins)`` lists the built-in validators followed by the plugins'
validators.

.. _gpu-monitoring-and-timings:

GPU monitoring and timings
--------------------------

With `voir <https://github.com/breuleux/voir>`__ installed (``pip install "bujang[instrumentation]"``, or
``pip install "voir[cuda]"`` next to ``pip install --no-deps bujang``), the writer samples the instruments, by
the first process of each node (one module each in ``bujang/instrumentation/instrument/``):

.. code-block:: python

   # gpu.jsonl: device, load (0 to 1), memory_used, memory_total (MB), temperature, power (W)
   setup_events(instruments=["gpu"])
   setup_events(instruments=["gpu", "cpu", "io", "network"], interval=5)  # more of them, less often
   setup_events()  # none

``TimedIterator`` times a training loop. The timings are device events (``torch.cuda.Event``), read and written
at the end of the epoch: nothing is synchronized during it.

.. code-block:: python

   from bujang.instrumentation import TimedDataset, TimedIterator

   loader = DataLoader(TimedDataset(dataset), num_workers=4, ...)  # optional: what the workers do
   loader = TimedIterator(loader, device=device)  # device: for the batch sizes, with torch.distributed
   for epoch in range(epochs):
       for x, y in loader:
           ...
       loader.record_lap("epoch_end")

.. list-table::
   :header-rows: 1

   * - type
     - data
   * - ``span``
     - a bar of a Gantt chart: ``name``, ``task``, ``start``, ``end`` (epoch seconds), ``seconds``, ``batch``. The ``name`` is the lane of the chart (the task is in ``task``): ``dataloader.init``: the iterator and its first batch; ``dataloader.next``: waiting for a batch; ``body``: the body of the loop, on the device; ``dataset.load``: a batch made by a data loader worker (``worker``, a lane per worker, with ``TimedDataset``); the lane is ``<task>.<name>``, ``.w<worker>`` added for the workers
   * - ``rate``
     - the throughput of a batch: ``rate`` (items/s, over every process), ``batch_size``, ``elapsed``, ``start``, ``end``
   * - ``lap``
     - the code went through ``name``: ``at``, ``elapsed`` (since the iterator was made); ``iter_create``, ``iter_start``, ``iter_end`` and those of ``record_lap()``

In the layout editor, **Gantt** draws the spans, **GPU** the load and the power of the GPUs.

The Mila MNIST example (`bujang_example <https://github.com/milabench/bujang_example>`__, ``mnist/train.py``)
writes ``train``, ``test`` and ``epoch`` events this way.
