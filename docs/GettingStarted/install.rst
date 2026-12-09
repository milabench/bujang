Install
=======

As a service on this machine (Linux with systemd, or macOS with launchd), kept up to date:

.. code-block:: bash

   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila

It runs as you (no sudo): installs uv when missing, ``uv tool install bujang`` (Python 3.12), runs
``bujang init`` the first time (``~/bujang/jobs``, or ``--job-folder``), then ``bujang service serve``
and ``bujang service auto-update`` (below), and turns lingering on so the server outlives your
session. Re-running it upgrades bujang and rewrites the units; the config, the job folder and the
secrets are kept. ``--help`` lists the options (``--port``, ``--host``, ``--fake-slurm``, ``--version``,
``--no-auto-update``, ``--on-calendar``, ...), ``--uninstall`` removes the units and the tool.

By hand:

.. code-block:: bash

   uv tool install bujang          # `bujang serve`: API + UI + MCP (UI built in, no Node needed)
   uv add bujang                   # the FastAPI router, in your app
   uv add "bujang[mila]"           # + the Mila clusters plugin (bujang-mila)
   pip install "bujang[flask]"     # + the Flask adapter

FastAPI, uvicorn and the MCP server come with bujang: the default server works out of the box.

bujang and its plugins are on PyPI. From git, or a source checkout, see
:doc:`Development </Contributing/development>`.

The wheel and the sdist ship the built UI (``bujang/cli/serve/static``). Building from a git
checkout runs ``npm ci && npm run build:app`` in ``ui/`` when it is missing (setup.py), and fails with
a clear message without npm. Editable installs (``uv sync``) skip that step. The React views are the
npm package ``@milabench/bujang``, see `ui/README.md <https://github.com/milabench/bujang/blob/main/ui/README.md>`__:

.. code-block:: javascript

   "@milabench/bujang": "^0.1.1"

or, next to a checkout, in the host's ``pyproject.toml``:

.. code-block:: toml

   [tool.uv.sources]
   bujang = { path = "../bujang", editable = true }

Extras: ``flask`` (the Flask adapter), ``mila`` (``contrib/bujang-mila``), ``instrumentation`` (voir, the GPU monitoring of the job scripts), ``mcp`` (``requests``, for the standalone MCP process), ``dev``. ``fastapi`` and ``server`` are kept as empty extras: the server is installed by default.

Service and automatic updates (``bujang service``)
--------------------------------------------------

.. code-block:: bash

   bujang service serve --port 8765         # ~/.config/systemd/user/bujang.service, enabled and started
   bujang service auto-update               # bujang-update.timer: `bujang service update` once a day
   bujang service auto-update --on-calendar "Sun *-*-* 04:00" --run-now
   bujang service update                    # upgrade now when PyPI has a newer release, restart the units
   bujang service update --check            # only say whether one is out
   bujang service status                    # installed / latest version, units, next update, lingering
   bujang service auto-update --uninstall

On macOS the same commands write launchd user agents instead of systemd units:
``~/Library/LaunchAgents/bujang.plist`` (and ``bujang.fakeslurm.plist``, ``bujang.update.plist``), logs in
``~/Library/Logs/bujang/<name>.log``, restart with ``launchctl kickstart -k gui/$(id -u)/bujang``.
``--on-calendar`` takes ``hourly``, ``daily``, ``weekly``, ``HH:MM`` or ``Sun 04:00`` (no ``--delay``); a run
missed while the Mac sleeps happens at wake. The agents start at login and run while you are logged
in (there is no lingering): on a headless Mac, turn on automatic login. ``--add-to-path`` of
``bujang service slurm`` defaults to ``~/.zshenv``, the file a non interactive zsh reads.

``bujang service update`` upgrades with the tool that installed bujang (as the Update button
below), then restarts the bujang units that are running (``bujang``, ``bujang-fakeslurm``, or the
``--unit`` given), only when the version changed, and reports a unit that did not come back
(exit code 1, see ``journalctl --user -u bujang``). Jobs keep running. A source checkout is not
updated. The timer is persistent (a run missed while the machine was off happens at the next
start) and spread by a random delay (``--delay``, 1h); its logs are in
``journalctl --user -u bujang-update``. The units are user units: without lingering
(``loginctl enable-linger $USER``) they stop when you log out.

Updates
-------

The UI checks PyPI for a newer bujang once a day (the server caches the answer in
``<job folder>/state.db``; ``GET /api/slurm/update?force=1`` asks now). When one is out,
an **Update** button shows under the version in the side panel: it runs the installer that
installed bujang (``uv tool upgrade bujang``, or pip / ``uv pip`` in a virtual environment), restarts
``bujang serve`` and reloads the page. Jobs on the clusters keep running. A source checkout is not
updated (``git pull``), nor is bujang inside another app (read-only settings). ``BUJANG_UPDATE_CHECK=0``
turns the check off: nothing is sent to PyPI.

Migrating to a new version (``bujang migrate``)
-----------------------------------------------

A new version can rename what job scripts and training code use (environment variables, modules,
functions). ``bujang migrate code`` rewrites them for the installed version:

.. code-block:: bash

   bujang migrate code ~/my_project slurm/          # the diff, and the lines to change by hand
   bujang migrate code ~/my_project slurm/ --write  # apply
   bujang migrate code . --since 0.1.22 --check     # only the changes after 0.1.22; exit 1 when any (CI)
   bujang migrate code --list                       # the rules of each version: automatic or by hand
   bujang migrate db [--write] [--check]            # state.db and fakeslurm.db of the local cache

It reads the text files of the paths (``.py``, ``.sh``, ``.sbatch``, ``.md``, ``.yaml``, ..., and the files with
a ``#!`` line), skipping ``.git``, virtualenvs and ``node_modules``. An automatic rule rewrites (``JR_JOB_ID``
to ``BUJANG_JOB_ID``, ``bujang.logs`` to ``bujang.instrumentation.logs``, a bare ``setup_jsonl()`` to
``setup_events(attach_logging=True, instruments=["gpu"])``, ...). A change it cannot make for you
(``setup_jsonl(...)`` with arguments, ``read_jsonl``) is listed with its file, line and what to write
instead. Run it without ``--write`` first, and on code under version control.

``bujang migrate db`` does the same for the SQLite files of the local cache. bujang migrates them itself
when it opens them; the command says what an older file needs and applies it with ``--write``. The index
of ``state.db`` (filled from ``jobs/``) is left to the server, which rebuilds it when it starts.
