# Notes for coding agents working on bujang

Read `docs/Contributing/design.rst` first (layout, rules, the two database layers). This file is the short list of
what is easy to get wrong.

## Running things

* No `python` on PATH: use `.venv/bin/python`, or `uv run --extra dev pytest tests/unit -q` (pytest is a
  dev extra, not in the venv by default). The whole unit suite takes ~20 s.
* Lint / format: `uvx ruff check bujang tests` and `uvx ruff format bujang tests` (line length 120, CI checks
  both). The tree is kept formatted, so formatting a whole folder only touches what you changed; still look
  at `git status` first, someone else may be editing the same files.
* UI: `cd ui && npx tsc --noEmit` (typecheck), `npm run build` (library in `ui/dist`),
  `npm run build:app` (standalone UI into `bujang/cli/serve/static`, not tracked).
* The user often has `bujang dev` running (API with `--reload` on 127.0.0.1:8765, Vite on 5173). Python
  edits reload it: check new routes with `curl http://127.0.0.1:8765/api/slurm/...` (GETs only). Do not
  kill it. Each reload runs a book keeping pass (`book_keeping_on_start`), which shows in the Janitor history.
* Other sessions edit this repo concurrently (e.g. a default-port change). Do not revert changes you did
  not make; a test failing in an area you did not touch is probably theirs.

## Architecture reminders

* `bujang/server/service.py` (class `Bujang`) has one method per route; `routes.py` is the route table
  shared by the FastAPI and Flask adapters. The `/api/slurm/*` paths and JSON shapes are a contract shared
  with the UI (`ui/src/api.ts`, `ui/src/types.ts`) and the MCP server: change all three together.
* `bujang.server` imports neither flask nor fastapi.
* Two databases, on purpose (`docs/Contributing/design.rst`, "Two database layers"): `models.py` (SQLAlchemy, the
  scheduled jobs, host-owned, `Base.metadata`) and `server/state.py` (SQLAlchemy Core on its own
  `STATE_METADATA`, `<local_cache>/state.db`, local cache state). New local/background state goes in
  `state.py`: a `Table` in `_KEPT_TABLES` (created when missing), or in `_INDEX_TABLES` for what is derived
  from `jobs/` (bump `INDEX_VERSION`: dropped and rebuilt).
* **Database format changes go through the migration package** (`bujang/server/migration/`, one file per
  migration: `mNNN_<what>.py` with `DATABASE` ("state" / "fakeslurm"), `needed(conn)` and `apply(conn)`,
  listed in `MIGRATIONS` of its `__init__.py`). It detects an old format of a database (a missing column, a
  renamed task, an old index version, ...) and migrates it automatically when the file is opened at start
  up, before anything reads it. The detection and the migration code live in that package only:
  `state.py`, `fakeslurm.py` and the rest of bujang declare the current schema and never test for or patch
  an older one. A change to a kept table (column added, renamed, retyped) or to stored values comes with
  its migration file there and a test in `tests/unit/test_migration.py` that opens a file in the old
  format. A server running while the schema changes (`bujang dev --reload`) must not need a restart or a
  manual fix.
* SQLite files shared by threads and processes (state.db, fakeslurm.db) use `state.sqlite_engine()`:
  writes in `with db.write()` (BEGIN IMMEDIATE; re-entrant: a write inside it on the same thread joins it),
  reads in `with db.read()` (a read inside a write does not see that write until it commits). The fake
  slurm's `_locked()` works the same, and its load/save read inside the thread's transaction. Do not open `sqlite3` connections yourself, except to build legacy files in tests.
* Every ssh / rsync / scp goes through `Bujang.remote_command` / `Bujang.local_command`: they are timed
  (`janitor.track` -> `tasks` / `task_runs`), and rsyncs wait for their cluster in the `sync_queue` (one per
  cluster). Give new call sites a `name=` ("rsync attachments") and, when a page waits on it, a short
  `wait=`. A queued rsync that gives up returns `{"busy": True, "returncode": -1}`: callers must treat it
  like a failed rsync and use the local copy. Do not call `self.runner` directly.
* Load on the clusters: `min_refresh_interval` (30 s) caps a full rsync per cluster (`_full_rsync_claim`,
  in state.db, across processes; `force` does not bypass it, `rsync_jobrunner_folder` returns `RSYNC_RECENT`)
  and every call that asks a cluster about jobs (sacct, scontrol, squeue, sinfo, ssh step states, the
  rsync of one job) goes through `bujang/remote` (`refresh(COMMAND, bujang, keys)`): one throttle per
  command and key (in memory, per Bujang instance, shared answer), no connection no call, the answer stored
  in the job folder then reindexed, counted in `remote.stats(bujang)`. A new call the UI polls is a
  `Command` in `bujang/remote/commands.py`.
* No jobs, no sync; no connection, no sync: the full sync and the book keeping use
  `clusters_in_use(fallback=False)` and skip a cluster when `cluster_connection(cluster)` is not ok (open
  ControlMaster, else a BatchMode probe cached `connection_recheck` s). A new periodic job that talks to the
  clusters checks the same; a Connect login calls `forget_connection(host)`.
* Background work is a periodic task (`server/periodic.py`, rows of state.db `periodic`, docs/Contributing/sync.rst):
  register a `PeriodicTask` in `Bujang.start()` (per cluster: `_register_cluster_tasks`); the runner claims
  it across processes and times it as `kind="periodic"`. Set `task.discard` when a run had nothing to do.
  Ask for a run with `periodic.request(ids)`. No APScheduler.
* Job folders can be **archived**: moved out of `jobs/` into `<organizer>/<value>/<id>/` with
  `meta/archived.json`. Never build a job path as `f"{self.local_folder()}/{jr}"`: use `self.job_dir(jr)`
  or `self.safe_job_path(jr, ...)` (both resolve archived folders). Code walking organizer folders must
  not descend into archived folders (`organize._walk`).
* Job environment: `BUJANG_JOB_ID`, `BUJANG_JOB_DIR`, `BUJANG_INPUT_DIR` (attachments, `input/`), `BUJANG_OUTPUT_DIR`
  (`output/`), `BUJANG_TMP_DIR` (`/tmp/$SLURM_JOB_ID`), `BUJANG_WORKSPACE_DIR` (`<remote_folder>/../workspace/<run id>`,
  pipeline id or job id, `slurm.workspace_dir`: outside the synced remote folder; the pipeline sends
  `pipeline_id` with each step), `BUJANG_PIPELINE_*`; they are set in
  `bujang/defaults/hooks/hook_start.sh`, `bujang/scripts/ssh_runner.sh` and `dm_runner.sh`, documented in `docs/UserGuide/scripts.rst`
  ("Environment of a job") and described to the submit page by `Bujang.job_environment` (GET /job/environment).
  Keep the four in sync.

## UI conventions

* Page cards are `LinkableCard` (`ui/src/components/LinkableCard.tsx`): give each an `id`; it becomes the
  URL hash (`/settings#ssh`), and the page calls `useHashScroll(ready)`. `paths.settings(section)` /
  `paths.janitor(section)` build those links.
* A new top-level view needs: `BujangView` + `defaultRoutePatterns` + `createBujangPaths` + `bujangNavItems`
  in `paths.ts`, the element in `routes.tsx`, the export in `index.ts`.
* Colors come from the CSS variables of `theme.css` (`var(--color-...)`), never hard-coded.

## Docs

`docs/` is the Read the Docs site (Sphinx, reStructuredText; the toctrees are in `docs/index.rst`). Describe bujang on its own terms (no
references to the projects it came from). New settings go in the table of `docs/UserGuide/configuration.rst`.

## Breaking changes

* Renaming or removing what job scripts or user code use (a `BUJANG_*` variable, a module or function of
  `bujang.instrumentation`, ...) comes with its rules in `bujang/migrate/versions/unreleased.py`
  (helpers of `bujang/migrate/python.py` and `bash.py`: automatic when a regex rewrite is safe, a hint
  otherwise) and a test in `tests/unit/test_migrate.py`. No compatibility aliases: `bujang migrate code`
  is how users move to the new version. A release turns `unreleased.py` into `v<version>.py`
  (docs/Contributing/development.rst).

## Mistakes made before (do not repeat)

* Saving checkpoints / models to `$BUJANG_OUTPUT_DIR` (`output/`): it is synced back to the user's machine
  with the job folder. Only what the user looks at goes there (JSONL data, plots, reports, small text);
  checkpoints, models and other large files go to `$BUJANG_WORKSPACE_DIR` (e.g. `checkpoints/`), which stays
  on the cluster and is shared by the steps of a pipeline. Applies to examples, bujang_example and docs.

* Patching files with Python `str.replace` scripts: assert each anchor matches exactly once *before*
  writing, and keep anchors unique (a block you just inserted can duplicate the next anchor).
* `os.path.join(self.local_folder(), jr)` for reads broke on archived jobs: see above.
* `safe_path` raises a plain `Exception`, not `ValueError`: validate user paths yourself first.
