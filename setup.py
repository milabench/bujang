"""Build hook: the wheel and the sdist ship the built UI (bujang/cli/serve/static).

When static/ is missing, `npm ci && npm run build:app` runs in ui/ (needs Node and npm). A build
from the sdist finds static/ already there and needs no Node. Editable installs (uv sync) skip
the UI build: run `npm run build:app` in ui/ yourself, or use `bujang dev`.
"""

import os
import shutil
import subprocess

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "bujang", "cli", "serve", "static")
UI = os.path.join(ROOT, "ui")


def ensure_ui():
    if os.path.isfile(os.path.join(STATIC, "index.html")):
        return
    npm = shutil.which("npm")
    if npm is None or not os.path.isfile(os.path.join(UI, "package.json")):
        raise SystemExit(
            "bujang: the built UI (bujang/cli/serve/static) is missing and it cannot be built here: "
            + ("npm is not on PATH" if npm is None else "ui/ is not in this source tree")
            + ". Install Node.js (npm) or build from the sdist, which includes the built UI."
        )
    print("bujang: building the UI (npm ci && npm run build:app in ui/)", flush=True)
    for args in ([npm, "ci"], [npm, "run", "build:app"]):
        subprocess.run(args, cwd=UI, check=True)
    if not os.path.isfile(os.path.join(STATIC, "index.html")):
        raise SystemExit("bujang: npm run build:app did not produce bujang/cli/serve/static/index.html")


class BuildPy(build_py):
    def run(self):
        if not getattr(self, "editable_mode", False):
            ensure_ui()
        super().run()


class Sdist(sdist):
    def run(self):
        ensure_ui()
        super().run()


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
