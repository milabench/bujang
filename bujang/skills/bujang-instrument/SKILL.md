---
name: bujang-instrument
description: Instrument a training script with bujang.instrumentation so its job page plots it and the bujang validators can catch failures early. Covers the event writer, the logging handler, GPU/CPU sampling, TimedIterator on the data loader, TimedDataset on the dataset, progress events and training metrics. Use when asked to "migrate", "port", "adapt" or "instrument" code for bujang, to add bujang logging or metrics to a training loop, or before submitting an uninstrumented training script through the bujang MCP. For renamed bujang APIs (old bujang to new bujang), run `bujang migrate code` instead.
---

# Instrument a training script for bujang

The goal is a job whose `output/` folder holds JSON lines that bujang reads:

| File | Written by | Used by |
|---|---|---|
| `data.jsonl` | `event(...)`, `TimedIterator` | Overview plots (loss, rate, Gantt of spans), `non-finite` and `stalled` checks |
| `log.jsonl` | `attach_logging=True` | log view, `log-errors` check (wakes an agent on the first exception) |
| `gpu.jsonl` (`cpu`, `io`, `network`) | `instruments=[...]` | GPU plots, `gpu-idle` check (a hung NCCL job) |
| `load.<task>.w<N>.jsonl` | `TimedDataset` | data loader worker lanes in the Gantt chart |

Each line has the shape `{"time": <epoch s>, "type": "<event>", "data": {...}}`. With several
processes, each rank writes its own files (`data.<rank>.jsonl`), so ranks never interleave lines.

`bujang.instrumentation` uses only the standard library: `pip install --no-deps bujang` is enough in the job's
environment. GPU sampling needs `bujang[instrumentation]` (voir) and works without it otherwise.

## Procedure

1. **Read before editing.** Find: the entry point, where the process group is set up (rank and world
   size), every `DataLoader` (or other batch iterable) and its training loop, existing logging
   (`print`, `logging.basicConfig`, wandb, tensorboard, Lightning or HF loggers), and where loss and
   metrics are computed. Note which values are already reduced across ranks.
2. **If the code already imports `bujang`**, run `bujang migrate code <paths>` first (dry run, then
   `--write`). It renames APIs that changed between bujang versions.
3. **Apply the pieces below** that fit. Keep the existing logging and trackers: bujang is added next to
   them, not in place of them (`backend="jsonl,wandb"` sends events to both).
4. **Never add a per-step device sync.** No new `loss.item()`, `.cpu()` or `torch.cuda.synchronize()`
   inside the step loop. Keep values on the device and read them once per epoch, or every N seconds
   (see Training metrics).
5. **Verify with a short run in a job**, never on a login node (see Verify).

## 1. One writer per process: `setup_events`

Call it once, after the rank is known and before the first event. It replaces `logging.basicConfig`
for the files; keep a stream handler if the job's stderr log should still show messages.

```python
import logging, os, sys
from bujang.instrumentation import setup_events

rank = int(os.environ.get("RANK", 0))
world = int(os.environ.get("WORLD_SIZE", 1))
if rank == 0:
    logging.getLogger().addHandler(logging.StreamHandler(sys.stderr))  # the job log keeps its messages
writer = setup_events(
    static={"rank": rank} if world > 1 else None,  # added to every line
    attach_logging=True,  # every logger (third party too) -> log.jsonl, exceptions included
    instruments=["gpu"],  # sampled every `interval` s -> gpu.jsonl ("cpu", "io", "network" too)
    interval=1.0,
)
try:
    main()
finally:
    writer.close()  # stops the samplers, flushes, detaches the logging handler
```

* `mp.spawn` does not set `RANK` / `WORLD_SIZE`: set them in the child before `setup_events`
  (`os.environ.update(RANK=str(rank), WORLD_SIZE=str(world))`) so the files are named per rank.
* To keep most ranks silent: `setup_events(backend="null")` on the ranks that should write nothing.
* `instruments=["gpu"]` can be passed on every rank: one sampler runs per node (in its first process)
  and samples every GPU of the node.
* Outside a bujang job, files go to the current folder (`$BUJANG_OUTPUT_DIR` is unset), so the script
  still runs on a laptop.
* Log failures with `log.exception(...)` (or let them reach the root logger) so the `log-errors` check
  catches them while the job runs.

## 2. The data loader: `TimedIterator`

Wrap the loader the loop iterates over. It records the throughput (`rate`), the wait for each batch and
the body of each step (`span`), and laps. It uses device events, so it adds no sync during the epoch;
everything is written at the end of the epoch.

```python
from bujang.instrumentation import TimedIterator

loader = TimedIterator(loader, device=device, task="train")  # device: required with torch.distributed
for epoch in range(start_epoch, epochs):
    for batch in loader:
        ...
    loader.record_lap("epoch_end")
```

* With torch.distributed, **every rank** wraps and iterates its own loader: batch sizes are reduced
  to rank 0, which alone writes the rates and spans. Each rank writes a `timing` event per pass (its
  time waiting for data), which the `straggler` check compares, so give every rank a writer.
* The batch size is `len()` of the first tensor of a tuple / list / dict batch. Otherwise pass
  `batch_size_fn=lambda b: b["input_ids"].shape[0]` (tokens: `b["input_ids"].numel()`).
* `task="validation"` for an eval loader: a separate lane and rate series.
* `earlystop=N` stops after N batches (a smoke test).
* It forwards attributes (`loader.sampler.set_epoch(e)`, `len(loader)`) to the wrapped loader.
* Frameworks that own the loop (HF `Trainer`, Lightning): skip `TimedIterator` unless the loader can be
  wrapped at the place where the framework builds it (`get_train_dataloader` override,
  `train_dataloader()` hook). Do not monkeypatch the framework.

## 3. The dataset: `TimedDataset` (optional)

Only for a **map-style** dataset whose loading may be the bottleneck. It times each batch made in the
data loader workers (`dataset.load` spans, one lane per worker), and each worker writes its own file.

```python
from bujang.instrumentation import TimedDataset

loader = DataLoader(TimedDataset(dataset, task="train"), batch_size=..., num_workers=...)
loader = TimedIterator(loader, device=device)
```

Do not wrap an `IterableDataset`, or a dataset whose class the code checks with `isinstance` later.

## 4. Training metrics: `event`

One event type per kind of value: `train`, `validation`, `test`. Each field becomes a plotted series.
Include `epoch` and `step`, so plots can use them as the x axis.

```python
from bujang.instrumentation import event

losses.append(loss.detach())  # on the device: no sync per step
...
mean = torch.stack(losses).mean()  # once per epoch (or every log interval)
if world > 1:
    dist.all_reduce(mean)
    mean /= world
event("train", epoch=epoch, step=step, loss=mean.item(), lr=optimizer.param_groups[0]["lr"])
event("validation", epoch=epoch, loss=val_loss, accuracy=acc)
```

* Values: numbers, strings, bools, nested dicts (`{"grad": {"norm": 1.2}}` plots as `grad.norm`).
  NaN and inf are written as `"nan"` / `"inf"`, and the `non-finite` check flags them.
* Write metrics on rank 0, or on every rank with `static={"rank": rank}`, but never one file from
  several processes.
* Where the code already calls `wandb.log(d)` or `writer.add_scalar(k, v, step)`, add an `event` call
  next to it with the same values. Do not replace the existing call.
* Do not use the reserved types for metrics: `log`, `span`, `lap`, `rate`, `gpu`, `cpu`, `io`,
  `network`, `line`, `config`, `meta`, `start`, `end`, `stop`, `error`.
* A `config` event at start records the hyperparameters (not plotted): `event("config", vars(args))`.

## 5. Progress: `progress` event

How far the run is, from counters only (no sync), every N seconds and at the end of each epoch:

```python
now = time.time()
if now - last >= progress_interval:  # e.g. 30 s
    last = now
    event("progress", epoch=epoch, global_current_step=step, global_total_step=total_steps, elapsed=now - started)
```

`total_steps = epochs * len(loader)` (or `max_steps`). Keep these field names: they are the
convention of the bujang examples. These events are also what tells the `stalled` and `hung` checks that the
training moves: without them, a job that writes only at the end of long epochs looks stuck.

## 6. Preemption and resume (check, do not rewrite)

When the script resumes from a checkpoint, start `step` and `epoch` from the checkpoint. The events
then continue the series instead of restarting at 0. The files are appended to, so a requeued job adds
to the same plots.

## Verify

1. Submit a short run through bujang (`earlystop=` / a `--dry-run` style flag, the smallest profile
   with a GPU), never on a login node.
2. When it ends, `job_data(jr_job_id)` (MCP) or the job's Overview tab shows the files. Check that
   these exist: `data.jsonl` with `rate`, `span`, `lap`, and the metric events, then `log.jsonl` and
   `gpu.jsonl`.
3. Run the checks on the synced output folder:
   `python -m bujang.instrumentation.validation <local job folder>/output`
   (`--watch 60 --exit-on error` while a long job runs: exits 1 on the first error).
4. Report what was added, and any loop that could not be instrumented with the reason.
