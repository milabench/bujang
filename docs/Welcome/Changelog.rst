Changelog
=========

2026-12-05 (0.1.22 to 0.1.30)
-----------------------------

* **0.1.30**: rank-aware job checks; tail reader for the plots; latest rows by default; instrumentation guide
* **0.1.29**: check for updates from the settings; one-cluster connection test that logs in (MFA)
* **0.1.28**: compact job list and job page; status colors; clipped pipeline steps; script name as label
* **0.1.27**: names checked on save and submit; flat job ids; clipped id / name columns
* **0.1.26**: macOS service (launchd); bujang migrate code / db; video tutorial script
* **0.1.25**: bujang migrate; no ``JR_`` aliases; no milabench formats; plain span lanes
* **0.1.24**: a Gantt lane per data loader worker; whatever the version of the span names
* **0.1.23**: span names without the task nor the worker; stats rows combinable
* **0.1.22**: event writer backends; job file validation; instrumentation layout

2026-12-04 (0.1.19 to 0.1.21)
-----------------------------

* **0.1.21**: agent secrets; report an issue; debug profiles
* **0.1.20**: project configuration; collection overviews; data processors
* **0.1.19**: projects; self-updating service; mnist pipeline on every cluster

2026-12-02 (0.1.16 to 0.1.18)
-----------------------------

* **0.1.18**: epochs in the Gantt chart; skip the first values of a chart
* **0.1.17**: early sync through the job; rank filter and Gantt stats in the Overview
* **0.1.16**: Overview layouts with columns and YAML files; job instrumentation; ssh config merge

2026-12-01 (0.1.11 to 0.1.15)
-----------------------------

* **0.1.15**: one jobs table with column sort and filters; agent tags on pipeline jobs
* **0.1.14**: pipeline run states from the local index; tree view of a run; compact tables
* **0.1.13**: one Plugin object; JSONL processors; Overview layouts and log view
* **0.1.12**: Mila partition profiles; MNIST split in a CPU and a GPU job
* **0.1.11**: Setup Guide; SSH connection pool; job display names

2026-11-30 (0.1.8 to 0.1.10)
----------------------------

* **0.1.10**: "full sync" periodic task; scheduler job names; Connect button
* **0.1.9**: MFA ssh login from the UI; throttled cluster calls; nested pipeline steps
* **0.1.8**: Janitor page; job attachments; linkable settings; SQLAlchemy Core state

2026-11-29 (0.1.0 to 0.1.7)
---------------------------

* **0.1.7**: Pin setup-uv to v10.4.0 (no floating major tag)
* **0.1.6**: cluster CLI; service CLI entry point; per-cluster profiles
* **0.1.5**: shorter README; architecture overview; Read the Docs
* **0.1.4**: job overview plots; job marks; compute node ssh
* **0.1.3**: fake slurm server; pipeline sweeps
* **0.1.2**: bujang init; bujang secret add; npm package @milabench/bujang
* **0.1.1**: release: publish bujang-mila from its own environment (pypi-mila)
* **0.1.0**: Slurm job management library
