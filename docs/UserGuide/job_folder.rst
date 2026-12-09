Job folder
==========

Local layout and organizers (``bujang organize``)
-------------------------------------------------

.. code-block:: text

   <job folder>/
     jobs/<job id>/                        every job of every cluster: the rsync target, the only copy
     jobs/<run id>/                        a pipeline run: pipeline.json, pipeline.log, a link per step
     clusters/<cluster>/<job id>        -> ../../jobs/<job id>
     experiments/<experiment>/<job id>  -> ../../jobs/<job id>
     experiments/<experiment>/<job id>/    an archived job: the folder itself (meta/archived.json)
     state.db                              the index of jobs/, small state, agent activity, background tasks (SQLite)
     scripts/  profiles.yaml  bujang.db

The pages read ``state.db``, not the job folders: the jobs list, the filters and the cluster lookups
are SQL queries. A background task (every ``sync_interval`` seconds, 30 by default) rsyncs the
clusters with jobs that are not over and indexes the job folders that changed (from rsync's
``--itemize-changes``); submissions and bujang's own writes update their job right away, and the
hourly book keeping compares every folder with the index (changes made by hand). The Refresh
button of the jobs page syncs now (``POST /api/slurm/sync``; ``GET`` says when it last ran). The job
folders stay the source of truth: delete ``state.db`` and the index is rebuilt from ``jobs/`` (the
agent activity and the local Slurm jobs, which are not derived from the folders, go with it).

``jobs/`` is the source of truth. The other folders are views of it kept by **organizers**: each
one maps a job to paths inside its folder, and bujang keeps those paths relative symlinks to the
job (made at submission, refreshed after each book keeping, ``bujang organize`` rebuilds them all,
``--dry-run`` to preview). A pipeline run is a job folder too, placed like any job. bujang only
touches the symlinks that point into ``jobs/``: anything else you put in an organizer folder stays.

Built-in organizers:

- ``clusters``: ``clusters/<cluster>/<job id>``; a run under every cluster it ran on.
- ``experiments``: ``experiments/<experiment>/<job id>``. The experiment is the optional ``experiment``
  of the submission (``POST /submit``, ``/pipeline/run``, the MCP ``submit_job`` / ``run_pipeline``
  tools, kept in ``meta/experiment.txt``; a run gives it to all its steps), else the ``EXPERIMENT``
  argument of the script (the ``experiment_argument`` setting names another one).
- ``groups``: ``groups/<group>/<job id>``, the groups set from the job page (``meta/groups.txt``).
- ``projects``: ``projects/<project>/<job id>``, the registered project of the submission (``project``,
  kept in ``meta/project.txt``), else the ``BUJANG_PROJECT`` argument of the script (the ``project_argument``
  setting). bujang mirrors each project folder into its repository, see :ref:`Projects <projects>`.

A pipeline run shows once in the experiment and group folders, its steps inside it (the run folder
links to each step): a step is left out of a folder its run is in. A step grouped on its own (its
run is not in that group) shows on its own. The filters of the jobs page still list the steps under
the run's experiment or group. ``clusters/`` keeps every job. An organizer of your own opts in with
``nest_steps = True``.

.. code-block:: text

   experiments/exp1/run_1  -> ../../jobs/run_1     # 0-prepare -> step_a, 1-train -> step_b inside
   experiments/exp1/other  -> ../../jobs/other     # a job that is not a step

Your own: subclass ``Organizer``, give it a folder ``name`` and a ``paths(job)`` method.

.. code-block:: python

   # ~/.config/bujang/months.py
   import time
   from bujang.organizer import Organizer


   class ByMonth(Organizer):
       name = "months"

       def paths(self, job):  # job: JobInfo (id, path, kind, cluster, meta(), argument(), steps)
           return [f"{time.strftime('%Y-%m', time.localtime(job.created))}/{job.id}"]

.. code-block:: yaml

   # ~/.config/bujang/config.yaml
   organizers:                        # unset: the built-in ones and the installed ones
     - clusters
     - experiments
     - months.py:ByMonth              # a file (relative to ~/.config/bujang) or module:Class
     - {use: experiments, argument: RUN_GROUP}   # options go to the class

An installed package gives its organizers from its plugin (``Plugin.organizers()``, see
``bujang.plugin``); the entry point group ``bujang.organizers`` is still read.
A host embedding bujang can pass ``Organizer`` objects: ``BujangConfig(organizers=[ByMonth()])``.
Folders of the old layout (job folders at the root, ``.pipelines/``) move into ``jobs/`` the first time
bujang starts.

.. _projects:

Projects: jobs linked into a code repository
--------------------------------------------

The **Projects** section (``/projects``, ``/projects/<name>``; opt-in for a host embedding the UI) registers a code
repository of this machine as a project: a name, the repository path and a folder inside it
(``project_folder``, ``bujang`` by default). Everything bujang keeps for the project is in that folder:

.. code-block:: text

   ~/work/my-repo/bujang/README.md                    what the folder is, for people and coding agents
   ~/work/my-repo/bujang/jobs/train_ab12  -> <local cache>/jobs/train_ab12   (absolute: unrelated folders)
   ~/work/my-repo/bujang/jobs/run_cd34    -> <local cache>/jobs/run_cd34     a pipeline run, its steps inside
   ~/work/my-repo/bujang/experiments/lr-sweep/train_ab12 -> ../../jobs/train_ab12
   ~/work/my-repo/bujang/groups/baselines/train_ab12     -> ../../jobs/train_ab12
   ~/work/my-repo/bujang/profiles.yaml                <name>: [sbatch args] | {cluster, args, description}
   ~/work/my-repo/bujang/clusters.yaml                <cluster>: {profiles: {...}, scripts: dir | [dirs]}
   ~/work/my-repo/bujang/scripts/<cluster>/*.sh       scripts of one cluster, pipeline/*.json its pipelines
   ~/work/my-repo/bujang/scripts/common/              the ones of every cluster

What git keeps of it is up to the repository: the ``jobs/`` links only make sense on this machine, the
configuration is meant to be versioned with the code.

**Jobs.** A job belongs to a project when it is submitted with ``project=<name>`` (``POST /submit``,
``/pipeline/run``, ``/pipeline/run/<name>``, the MCP ``submit_job`` / ``run_pipeline`` tools, the project picker of the
Submit page), when its script has ``export BUJANG_PROJECT=<name>``, or when it uses a script or pipeline of the
project. An unknown project is refused at submission. A pipeline run gives its project to its steps; a rerun
keeps it. The links follow the ``projects/`` organizer folder of the local cache: made at submission, refreshed
after each sync and book keeping, the stale ones removed. Only the links that point into the local cache are
touched.

**The project comes first.** The experiments and groups of a project's jobs (``project_organizers``) are made
in the project folder, as links relative to its ``jobs/``, and not in the local cache's ``experiments/`` and
``groups/`` (the jobs page filters still list them). Archiving a project's jobs replaces ``jobs/<id>`` with the job
folder itself: the experiment and group links keep working as they are. A project job archived through its
experiment or group goes into the project's ``jobs/`` too. Registering a project moves the views of its jobs
into it, removing it brings them back into the local cache.

**Scripts, pipelines, profiles.** The configuration of the project is read on every use (edit the files, no
reload). Its items are named ``<project>:<name>``: ``myrepo:train.sh``, ``myrepo:mila/train.sh`` (one cluster's),
``myrepo:sweep`` (a pipeline), ``myrepo:a100`` (a profile, ``myrepo:mila/a100`` to pick the cluster). They are listed
with the global ones (``GET /templates``, ``/pipeline/template/list``, ``/profiles``) and saved into the project
folder by the usual routes and MCP tools (a ``<project>:`` name, or ``project=`` on ``save_template`` /
``save_pipeline`` / ``save_profile``). In a project (a pipeline of the project, or a run tagged for it) a bare name
is looked up in the project first, then in the global ones: a project pipeline says ``"script": "train.sh", "profile": "a100"``. ``clusters.yaml`` adds profiles and script folders to the clusters bujang knows; the clusters
themselves (ssh, folders) stay in the bujang configuration.

Coding agents: the MCP server tells them to call ``list_projects`` (name, repository path, folders, its scripts,
pipelines and profiles) and, when their working directory is inside a project, to pass ``project=<name>``.

The registry is ``<local cache>/projects.yaml`` (not ``state.db``: deleting the index keeps it). Registering
and removing need a server that allows edits (``settings_writable``, on with ``bujang serve``):
``GET /api/slurm/projects``, ``POST /api/slurm/projects {"name", "path", "folder"?}`` (registering again
changes the folder, the links move), ``DELETE /api/slurm/projects/<name>`` (its links leave the
repository, its configuration stays, the jobs keep their tag), ``POST /api/slurm/projects/sync {"name"?}``
(relink now).

.. _archiving:

Archiving and cleanup (Janitor page)
------------------------------------

``jobs/`` holds every job, so it grows forever and every full scan (the hourly book keeping, ``bujang organize``) gets slower. The **Cleanup** card of the Janitor page (``/janitor#cleanup``) shrinks it:

- **Archive an experiment, a group or a project** (``POST /api/slurm/janitor/archive {"organizer": "experiments", "value": "exp1", "dry_run": false}``): the job folders move from ``jobs/`` to
  ``experiments/exp1/<job id>/``, replacing the link that was there, with ``meta/archived.json`` saying where they
  came from. A registered project's jobs go into its repository instead, ``<repo>/<folder>/jobs/<job id>/``
  where their link was (the Archive button of the project, or ``"organizer": "projects"``): they live there from
  then on, deleting them deletes the jobs; forgetting the project keeps them. The other organizers link to the new place, the pipeline runs that use them as steps follow,
  and every page still finds them. A pipeline run moves with its steps: the run to ``experiments/exp1/<run id>/``,
  its steps inside it (``<run id>/<step id>/``, the run's step links point at them). A job that is not over or
  still on its cluster (the next rsync would bring it back into ``jobs/``) stays where it is, and so does a run
  with such a step. bujang finds the archived folders again
  by their ``meta/archived.json`` when ``state.db`` is deleted.
- **Remove the jobs that never ran** (``POST /api/slurm/janitor/remove-stale {"older_than_days": 7, "dry_run": false}``): job folders older than the limit with no log (``log.stdout`` / ``log.stderr`` missing or
  empty) and nothing in the artifact folders. Important jobs, jobs in a group, jobs not over and jobs still on
  their cluster stay.

Both default to ``dry_run: true``: the answer lists what would move or go, and what stays and why.
