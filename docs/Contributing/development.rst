Development and release
=======================

Development
-----------

.. code-block:: bash

   uv sync --all-extras
   bujang dev                 # API with auto-reload on 127.0.0.1:8765 + UI dev server (HMR)
                              # open http://127.0.0.1:5173; --port, --ui-port, --config, --plugins
   uv run pytest
   uv run ruff check . && uv run ruff format --check .
   cd ui && npm run build:app # bundle the UI into bujang/cli/serve/static for `bujang serve`

With ``bujang dev``, open the UI port (5173): in dev mode the API port (8765) redirects its UI paths
there instead of serving the bundled build (``.vscode/settings.json`` makes VS Code open 5173).

Release
-------

Bump the version in ``pyproject.toml``, ``bujang/__init__.py``, ``contrib/bujang-mila/pyproject.toml``
and ``ui/package.json`` (+ ``npm install`` for the lock file), check with
``python .github/scripts/check_version.py``, then push a tag ``v<version>``.
``.github/workflows/release.yml`` builds ``bujang-ui-<version>.tgz`` (``npm pack``), the standalone UI,
the sdist and wheel of ``bujang`` and ``bujang-mila``, and attaches them to a GitHub release of the tag.
It fails if a version differs from the tag.

A change that breaks job scripts or code using bujang (a renamed environment variable, module or
function) comes with its rules in ``bujang/migrate/versions/unreleased.py``, made with the helpers of
``bujang/migrate/python.py`` and ``bujang/migrate/bash.py``, and a test in ``tests/unit/test_migrate.py``, so
that ``bujang migrate code`` takes the users to the new version. At the release, ``unreleased.py`` becomes
``v<version>.py`` (``v0_1_26.py``, ``SINCE = "0.1.26"``, added to ``VERSIONS`` in
``bujang/migrate/versions/__init__.py``) and a new empty ``unreleased.py`` takes its place; a test checks
that no version module is newer than the package.

``bujang dev`` needs a source checkout (it runs ``npm run dev`` in ``ui/``, ``npm install`` first
if needed). Ctrl-C stops both; if one of them exits, the other is stopped too.
