Local cluster and fake Slurm
============================

A cluster with ``ssh: local`` is this machine: bujang runs its commands in a local shell instead of
over ssh, and its jobs on a fake Slurm that runs them here. Everything else works as on a real
cluster (job folders, prologue / epilogue, pipelines and their dependencies, book keeping, the UI):
handy to try bujang, to run small jobs, and in tests.

.. code-block:: yaml

   # ~/.config/bujang/config.yaml
   clusters:
     here: {ssh: local}               # job folders in <job folder>/.cluster/, unless remote_folder is set
   profiles:
     local-cpu: {cluster: here, args: ["--time=1:00:00"]}

The fake Slurm (``bujang/server/fakeslurm.py``) has ``sbatch``, ``squeue``, ``sacct``,
``scontrol`` (show job, hold, release, update, top), ``scancel`` and ``sinfo``, with the options bujang and most
scripts use: ``#SBATCH`` lines, ``--dependency`` (afterok, afterany, afternotok, after), ``--hold``,
``--time`` (TIMEOUT), ``--priority`` / ``--nice``, ``--wrap``, ``--parsable``, ``--wait``, output patterns, and
the ``--json``, ``-o`` and ``-P`` outputs. Resources (GPUs, memory, ...) are recorded, not enforced: instead
the machine runs one job at a time, and the others wait as soon as their dependencies allow, highest
priority first (``priority - nice``; 1000 without ``--priority``), then in the order of their ids: the next
one with reason ``Resources``, the ones behind it ``Priority``.

The priority of a pending job can change: ``scontrol update JobId=<ids> Priority=<n> Nice=<n>`` (squeue
shows it with ``%Q``, the nice with ``%y``), ``scontrol top <ids>`` puts jobs before every other pending
one. The job page has a Priority button for a pending job, and agents the ``set_job_priority`` MCP tool
(both run ``scontrol update``, ``POST /priority/<slurm id>``; on a real cluster raising a priority needs a
Slurm operator). No job arrays, no srun / salloc. The job runs with the folder and
environment of its ``sbatch``.

The server does all the work: it keeps the jobs in a database of their own (``<job folder>/fakeslurm.db``
for a local cluster, ``$BUJANG_FAKE_SLURM_DB`` for ``bujang slurm serve``), and a scheduler thread starts
them when their dependencies allow, runs them with ``bash``, enforces their time limit and records how
they ended. The jobs run in sessions of their own: they survive a restart of the server, which then
finds them again (pid, and the exit code each job writes in the spool folder next to the database).

The fake Slurm is a server: ``bujang serve --fake-slurm`` (or ``BUJANG_SERVE_FAKE_SLURM=1``) serves it
next to the bujang API, at ``/api/fakeslurm/<command>`` (off by default), and ``bujang slurm serve``
serves it alone. ``bujang/server/fakeslurm_api.py`` has a FastAPI router and a Flask blueprint for other hosts. The
``sbatch``, ``squeue``, ... of the local cluster are shims (``bujang/fakeslurm_shim.py``, standard library
only) that only send their command line to it and print the answer, so a local cluster needs the
server running. It is not part of the bujang API: the UI and the MCP tools use
the regular routes, which reach the fake Slurm through the shims like they reach a real cluster.
``sbatch --wrap`` runs any command as the server's user: keep the server on 127.0.0.1.

.. code-block:: bash

   bujang slurm sbatch --wrap 'echo hi'      # the commands by hand, sent to $BUJANG_FAKE_SLURM_URL
   bujang slurm squeue
   bujang slurm shims ~/bin/fakeslurm --url http://127.0.0.1:8765/api/fakeslurm   # forward to a server
   bujang slurm serve --port 8001 --shims ~/bin/fakeslurm   # the fake Slurm server alone, and its shims

To keep them running, ``bujang service`` installs them as systemd user services (enabled and started;
``--print`` shows the unit, ``--uninstall`` removes it). The unit gets the PATH and the non-secret
``BUJANG_*`` variables of the shell it was installed from; ``loginctl enable-linger $USER`` keeps it
running after logout.

.. code-block:: bash

   bujang service serve --fake-slurm              # bujang.service: `bujang serve` with the given options
   bujang service slurm --add-to-path             # bujang-fakeslurm.service on :8001, its shims, and PATH in ~/.bashrc
   journalctl --user -u bujang-fakeslurm -f

Jobs at a time, and an idle command
-----------------------------------

The machine runs ``--max-running`` jobs at a time (``$BUJANG_FAKE_SLURM_MAX_RUNNING``, 1 by default,
0 for no limit). An idle command can use the machine while it has no job, a vLLM inference server
for example: it starts after ``--idle-delay`` seconds without a job (60, so that the steps of a
pipeline do not restart it between them), and a job that wants to start first stops it: SIGTERM to
its process group, SIGKILL after ``--idle-grace`` seconds (60). The job waits until it is gone, so
it has the GPUs. The idle command runs with ``bash -c`` in the server's environment; its output is in
``<database>.spool/idle.log``. A server stopping stops it too, and a server that died is found again
by the next one (``idle.pid``).

.. code-block:: bash

   bujang service slurm --add-to-path --idle-command 'vllm serve Qwen/Qwen3-8B --port 8000'
   # or, for bujang serve --fake-slurm: the same settings as environment variables
   export BUJANG_FAKE_SLURM_IDLE_COMMAND='vllm serve Qwen/Qwen3-8B --port 8000'
   export BUJANG_FAKE_SLURM_IDLE_DELAY=120 BUJANG_FAKE_SLURM_IDLE_GRACE=60

Another machine running the fake Slurm
--------------------------------------

A workstation or a GPU box without Slurm can be a cluster like the others: it runs the fake Slurm
as a service, its ``sbatch``, ``squeue``, ... are the shims, and bujang reaches it over ssh, as it does
a real login node. The jobs run on that machine.

.. code-block:: bash

   # on the machine (bujang installed there)
   bujang service slurm --add-to-path    # the server on 127.0.0.1:8001, the shims first in PATH
   loginctl enable-linger $USER          # keep it running after logout

   # here (box: its alias in ~/.ssh/config)
   bujang cluster add box --fake-slurm   # writes ~/.config/bujang/cluster-box.yaml and tests it

``bujang cluster add box --fake-slurm --setup`` runs the first command over ssh for you
(``--remote-bujang ~/venv/bin/bujang`` when ``bujang`` is not in the PATH of ``ssh box cmd``). The test
checks the ssh connection, that ``sbatch`` / ``squeue`` are found, and that the fake Slurm answers.

The cluster file it writes:

.. code-block:: yaml

   clusters:
     box:
       ssh: box
       remote_folder: ~/bujang/jobs
       login_host: local          # the epilogue runs on the machine itself, no ssh back to a login node
       profiles:
         default: [--ntasks=1, --time=1:00:00]

``--add-to-path`` puts the PATH line at the **top** of ``~/.bashrc``: ``ssh box sbatch ...`` runs a
non-interactive shell, and most ``~/.bashrc`` stop early for those. The server stays on 127.0.0.1:
the shims run on the same machine, and the ssh connection is the only way in.
