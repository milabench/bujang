Install
=======

Cheatsheet: what you might want to do, and how. Every command runs as you, on your machine: nothing
is installed on the clusters.


Install bujang and keep it running
----------------------------------

.. code-block:: bash

   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
   wget -qO- https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash   # same, with wget

* A user service (systemd on Linux, launchd on macOS), no sudo; installs uv when missing.
* Runs ``bujang init`` the first time (job folder ``~/bujang/jobs``, or ``--job-folder``), then
  ``bujang service serve`` and ``bujang service auto-update``.
* Re-running it upgrades bujang; the config, the job folder and the secrets are kept.
* ``bash -s -- --help`` lists the options: ``--port``, ``--host``, ``--fake-slurm``, ``--version``,
  ``--no-auto-update``, ``--on-calendar``, ...


Install with a plugin (e.g. the Mila clusters)
----------------------------------------------

.. code-block:: bash

   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila

or by hand: ``uv tool install "bujang[mila]"``. Then add the ssh entries of its clusters, see
:doc:`/GettingStarted/usage`.


Install a third-party plugin
----------------------------

.. code-block:: bash

   uv tool install "bujang[mila]" --with my-bujang-plugin
   systemctl --user restart bujang

``uv tool install`` replaces the previous list: give every extra and ``--with`` package each time.
``bujang service update`` keeps them.


Install by hand, without a service
----------------------------------

.. code-block:: bash

   uv tool install bujang      # API + UI + MCP, the UI is built in (no Node needed)
   bujang init                 # pick the job folder
   bujang serve                # http://127.0.0.1:8765


Use bujang inside my own app
----------------------------

.. code-block:: bash

   uv add bujang               # the FastAPI router
   uv add "bujang[flask]"      # + the Flask adapter

The React views are the npm package ``@milabench/bujang`` (``"@milabench/bujang": "^0.1.1"``). See
:doc:`/Contributing/embedding`.

Extras: ``flask`` (the Flask adapter), ``mila`` (``plugins/bujang-mila``), ``instrumentation`` (voir,
the GPU monitoring of the job scripts), ``mcp`` (``requests``, for the standalone MCP process),
``dev``.


Install from a source checkout
------------------------------

.. code-block:: bash

   git clone https://github.com/milabench/bujang.git && cd bujang
   uv sync --all-extras

A non-editable build from git runs ``npm ci && npm run build:app`` in ``ui/`` (needs npm). See
:doc:`/Contributing/development`.


Run the server as a service (after a manual install)
----------------------------------------------------

.. code-block:: bash

   bujang service serve --port 8765        # ~/.config/systemd/user/bujang.service, enabled and started
   loginctl enable-linger $USER            # keep it running after you log out (Linux)
   bujang service status                   # installed / latest version, units, next update, lingering
   journalctl --user -u bujang -f          # its logs (Linux)


Update now
----------

.. code-block:: bash

   bujang service update --check           # is a newer release out?
   bujang service update                   # upgrade and restart the running bujang units

or the **Update** button under the version in the UI's side panel. Jobs on the clusters keep
running. ``BUJANG_UPDATE_CHECK=0`` turns the daily check of PyPI off.

A source checkout (an editable install) is not updated from PyPI. ``systemctl --user restart bujang``
reloads its Python code but not its UI, which ``bujang serve`` reads from the bundle in
``bujang/cli/serve/static``:

.. code-block:: bash

   bujang service rebuild                  # npm run build:app in ui/, restart the running bujang units
   bujang service rebuild --pull --sync    # git pull --ff-only and reinstall the dependencies first


Update automatically
--------------------

.. code-block:: bash

   bujang service auto-update                                         # once a day
   bujang service auto-update --on-calendar "Sun *-*-* 04:00" --run-now
   bujang service auto-update --uninstall
   journalctl --user -u bujang-update                                 # what it did

The timer is persistent (a run missed while the machine was off happens at the next start) and
spread by a random delay (``--delay``, 1h).


Run it on macOS
---------------

The same commands write launchd agents instead of systemd units:

* ``~/Library/LaunchAgents/bujang.plist`` (and ``bujang.fakeslurm.plist``, ``bujang.update.plist``)
* logs in ``~/Library/Logs/bujang/<name>.log``
* restart: ``launchctl kickstart -k gui/$(id -u)/bujang``
* ``--on-calendar`` takes ``hourly``, ``daily``, ``weekly``, ``HH:MM`` or ``Sun 04:00``
* the agents run while you are logged in: on a headless Mac, turn on automatic login


Migrate my scripts and code after an update
-------------------------------------------

A new version can rename environment variables, modules or functions used by job scripts and
training code.

.. code-block:: bash

   bujang migrate code ~/my_project slurm/          # the diff, and the lines to change by hand
   bujang migrate code ~/my_project slurm/ --write  # apply
   bujang migrate code . --since 0.1.22 --check     # only the changes after 0.1.22; exit 1 when any (CI)
   bujang migrate code --list                       # the rules of each version
   bujang migrate db [--write] [--check]            # state.db and fakeslurm.db of the local cache

Run it without ``--write`` first, on code under version control. It reads ``.py``, ``.sh``,
``.sbatch``, ``.md``, ``.yaml``, ... and the files with a ``#!`` line, skipping ``.git``,
virtualenvs and ``node_modules``.


Uninstall
---------

.. code-block:: bash

   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --uninstall

It removes the units and the tool; the job folder and the config stay.
