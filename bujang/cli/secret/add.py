"""`bujang secret add NAME`: add or update a secret, used in job scripts as {{ secrets.NAME }}.

The value is read from a hidden prompt, or from stdin with --stdin (never from the command line,
which would keep it in the shell history):

    bujang secret add HF_TOKEN
    pass show hf | bujang secret add HF_TOKEN --stdin

It goes to the .secrets file of the job folder (mode 0600), the one `bujang serve` reads.
"""

from __future__ import annotations

import getpass
import os
import re
import sys
from dataclasses import dataclass

from argklass.command import Command

from ...server.secrets import create_default_store
from ..settings import resolve_config

NAME = re.compile(r"^\w+$")


def _read_value(from_stdin: bool, interactive: bool, name: str) -> str:
    if from_stdin:
        value = sys.stdin.read()
        return value[:-1] if value.endswith("\n") else value
    if not interactive:
        raise ValueError("no terminal to ask the value: pipe it with --stdin")
    value = getpass.getpass(f"{name}: ")
    if getpass.getpass(f"{name} (again): ") != value:
        raise ValueError("the two values differ")
    return value


class Add(Command):
    """Add or update a secret (scripts use it as {{ secrets.NAME }})"""

    name: str = "add"

    @dataclass
    class Arguments:
        name: str  # name of the secret, letters, digits and _ (e.g. HF_TOKEN)
        stdin: bool = False  # read the value from stdin instead of a hidden prompt
        force: bool = False  # replace an existing secret without asking

    @staticmethod
    def execute(args, out=None, interactive: bool | None = None) -> int:
        out = out or sys.stdout
        if interactive is None:
            interactive = sys.stdin.isatty()

        name = args.name
        if not NAME.match(name):
            print(f"error: {name!r}: a secret name is letters, digits and _ ({{{{ secrets.NAME }}}})", file=sys.stderr)
            return 2

        config = resolve_config()
        store = create_default_store(
            config.secrets_root,
            env=config.secrets_env,
            collection=config.bitwarden_collection,
            session=config.bitwarden_session,
        )
        provider = store.file_provider()
        if provider is None:
            print(
                f"error: the secrets come from {os.path.join(config.secrets_root, 'secrets.toml')}: "
                f"add {name} to its [{config.secrets_env}] section",
                file=sys.stderr,
            )
            return 2

        if name in provider.keys() and not args.force:
            if not interactive or input(f"{name} exists, replace it? [y/N] ").strip().lower() not in ("y", "yes"):
                print(f"{name} exists: not changed (--force to replace it)", file=sys.stderr)
                return 1

        try:
            value = _read_value(args.stdin, interactive, name)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if not value:
            print("error: empty value", file=sys.stderr)
            return 2

        provider.set(name, value)
        print(f"saved {name} in {provider.name.removeprefix('file:')}", file=out)
        print(f"use it in a script as {{{{ secrets.{name} }}}}", file=out)
        if os.environ.get(name):
            print(f"warning: the environment variable {name} is set and wins over the file", file=sys.stderr)
        return 0


COMMANDS = Add
