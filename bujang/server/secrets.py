"""Secret provider API for slurm job submission.

Secrets are resolved through a chain of providers. The first provider
that returns a value for a key wins. Default chain:

  1. Environment variables (os.environ[KEY])
  2. .secrets KEY=VALUE file in the data directory
  3. Command provider (if BUJANG_SECRET_CMD is set)

Template syntax in scripts: {{ secrets.KEY_NAME }}
"""

from __future__ import annotations

import base64
import contextvars
import json
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import quote

SECRET_PATTERN = re.compile(r"\{\{\s*secrets\.(\w+)\s*\}\}")
# a name usable as {{ secrets.NAME }}
SECRET_NAME = re.compile(r"^\w+$")


@runtime_checkable
class SecretProvider(Protocol):
    """Protocol for secret providers."""

    @property
    def name(self) -> str: ...

    def get(self, key: str) -> str | None: ...

    def available(self) -> bool: ...


def _env(*names: str, default: str | None = None) -> str | None:
    """First of the environment variables that is set"""
    for name in names:
        if value := os.environ.get(name):
            return value
    return default


class EnvSecretProvider:
    """Read secrets directly from environment variables."""

    @property
    def name(self) -> str:
        return "env"

    def available(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        return os.environ.get(key)


class FileSecretProvider:
    """Load secrets from a KEY=VALUE file."""

    def __init__(self, path: Path):
        self._path = path
        self._cache: dict[str, str] | None = None

    @property
    def name(self) -> str:
        return f"file:{self._path}"

    def available(self) -> bool:
        return self._path.exists()

    def get(self, key: str) -> str | None:
        if self._cache is None:
            self._cache = self._load()
        return self._cache.get(key)

    def keys(self) -> list[str]:
        if self._cache is None:
            self._cache = self._load()
        return list(self._cache.keys())

    def reload(self):
        self._cache = None

    def set(self, key: str, value: str):
        """Add or update a key in the secrets file."""
        if self._cache is None:
            self._cache = self._load()

        self._cache[key] = value
        self._write()

    def delete(self, key: str) -> bool:
        """Remove a key from the secrets file. Returns True if it existed."""
        if self._cache is None:
            self._cache = self._load()

        if key not in self._cache:
            return False

        del self._cache[key]
        self._write()
        return True

    def _write(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"{k}={v}\n" for k, v in sorted(self._cache.items())]
        self._path.write_text("".join(lines))
        try:
            self._path.chmod(0o600)
        except OSError:
            pass

    def _load(self) -> dict[str, str]:
        if not self._path.exists():
            return {}

        secrets = {}
        for line in self._path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                secrets[k] = v
        return secrets


class TomlSecretProvider:
    """Load secrets from a TOML file with named environment sections.

    Expected format::

        [dev]
        POSTGRES_HOST = "localhost"
        DB_APP_PASSWORD = "devpass"

        [prod]
        POSTGRES_HOST = "prod.example.com"
        DB_APP_PASSWORD = "prodpass"

    An optional ``[common]`` section is merged first; the selected env
    section overrides it. Select the section via ``env`` (default ``"dev"``).
    """

    def __init__(self, path: Path, env: str = "dev"):
        self._path = path
        self._env = env
        self._cache: dict[str, str] | None = None

    @property
    def name(self) -> str:
        return f"toml:{self._path}[{self._env}]"

    def available(self) -> bool:
        return self._path.exists()

    def get(self, key: str) -> str | None:
        if self._cache is None:
            self._cache = self._load()
        return self._cache.get(key)

    def keys(self) -> list[str]:
        if self._cache is None:
            self._cache = self._load()
        return list(self._cache.keys())

    def reload(self):
        self._cache = None

    def _load(self) -> dict[str, str]:
        if not self._path.exists():
            return {}
        import tomllib

        with self._path.open("rb") as fh:
            data = tomllib.load(fh)

        result: dict[str, str] = {}
        for k, v in data.get("common", {}).items():
            result[k] = str(v)
        for k, v in data.get(self._env, {}).items():
            result[k] = str(v)
        return result


class CommandSecretProvider:
    """Fetch secrets by running an external command.

    The command template should contain {key} which will be replaced
    with the secret name. Exit code 0 = found, non-zero = not found.

    Example: "pass show bujang/{key}"
    """

    def __init__(self, command_template: str):
        self._template = command_template

    @property
    def name(self) -> str:
        return f"cmd:{self._template.split()[0]}"

    def available(self) -> bool:
        binary = self._template.split()[0]
        return shutil.which(binary) is not None

    def get(self, key: str) -> str | None:
        cmd = self._template.replace("{key}", key)
        try:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                return result.stdout.strip()
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
        return None


class BitwardenSecretProvider:
    """Fetch secrets from the Bitwarden CLI (``bw``).

    Setup::

        bw login                        # once — authenticate
        export BW_SESSION=$(bw unlock --raw)   # unlock before each CLI session

    Each secret is stored as a **Login item** in Bitwarden:

    * Item name  → the secret key (e.g. ``POSTGRES_HOST``)
    * Password   → the secret value

    Optionally scope lookups to one collection by setting
    ``BUJANG_BW_COLLECTION`` to the collection ID, or pass ``collection``
    to the constructor.  Unscoped lookups search the whole vault.
    """

    def __init__(self, collection: str | None = None, session: str | None = None):
        self._collection = collection or _env("BUJANG_BW_COLLECTION")
        self._session_key = session
        self._cache: dict[str, str] = {}

    @property
    def name(self) -> str:
        suffix = f"/{self._collection}" if self._collection else ""
        return f"bitwarden{suffix}"

    def available(self) -> bool:
        return shutil.which("bw") is not None and bool(self._session())

    def _session(self) -> str:
        return self._session_key or _env("BW_SESSION", "BUJANG_BW_SESSION", default="")

    def get(self, key: str) -> str | None:
        if key in self._cache:
            return self._cache[key]

        cmd = ["bw", "get", "password", key, "--session", self._session()]
        if self._collection:
            cmd += ["--collectionid", self._collection]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if result.returncode == 0:
                value = result.stdout.strip()
                if value:
                    self._cache[key] = value
                    return value
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
        return None


@dataclass
class SecretStore:
    """Chain of secret providers. First match wins."""

    providers: list = field(default_factory=list)
    _cache: dict = field(default_factory=dict, init=False)

    # names resolved at least once by this process (env / Bitwarden / command secrets are not listed
    # anywhere else): their values are redacted from what an agent reads, even after clear_cache
    _resolved: set = field(default_factory=set, init=False)

    def get(self, key: str) -> str:
        """Resolve a secret by key. Returns empty string if not found."""
        if key in self._cache:
            return self._cache[key]

        for provider in self.providers:
            if not provider.available():
                continue
            value = provider.get(key)
            if value is not None:
                self._cache[key] = value
                self._resolved.add(key)
                return value

        return ""

    def list_available(self) -> list[str]:
        """Names of the secrets of the .secrets file / secrets.toml: the only ones an agent may use"""
        keys = set()
        for provider in self.providers:
            if isinstance(provider, FileSecretProvider | TomlSecretProvider) and provider.available():
                keys.update(provider.keys())
        return sorted(keys)

    def known_values(self) -> dict[str, str]:
        """{value: name} of every secret this store may put in a script: the listed ones and the
        ones resolved by name (environment, Bitwarden, command)"""
        values = {}
        for name in sorted(set(self.list_available()) | self._resolved):
            value = self.get(name)
            if value:
                values.setdefault(value, name)
        return values

    def file_provider(self) -> FileSecretProvider | None:
        """Return the file provider instance if present."""
        for provider in self.providers:
            if isinstance(provider, FileSecretProvider):
                return provider
        return None

    def clear_cache(self):
        self._cache.clear()


def create_default_store(
    root: Path | str,
    env: str = "dev",
    command: str | None = None,
    collection: str | None = None,
    session: str | None = None,
) -> SecretStore:
    """Create a SecretStore with the default provider chain.

    ``collection`` / ``session``: Bitwarden collection id and session key, instead of
    ``BUJANG_BW_COLLECTION`` / ``BW_SESSION``.

    Prefers ``secrets.toml`` (with ``[dev]``/``[prod]`` sections) when present;
    falls back to the ``KEY=VALUE`` ``.secrets`` file.

    *env* selects the TOML section and must be passed explicitly: it is never read
    from the environment, so ``prod`` cannot be selected implicitly.
    """

    root = Path(root)
    store = SecretStore()
    store.providers.append(EnvSecretProvider())

    bw = BitwardenSecretProvider(collection=collection, session=session)
    if bw.available():
        store.providers.append(bw)

    toml_path = root / "secrets.toml"
    if toml_path.exists():
        store.providers.append(TomlSecretProvider(toml_path, env=env))
    else:
        store.providers.append(FileSecretProvider(root / ".secrets"))

    cmd = command or _env("BUJANG_SECRET_CMD")
    if cmd:
        store.providers.append(CommandSecretProvider(cmd))

    return store


# Set while an agent request is handled (Bujang.handle, and the pipeline threads it starts): its
# scripts may only use the listed secrets, not any environment variable or vault item by name
_agent_request: contextvars.ContextVar[bool] = contextvars.ContextVar("bujang_agent_request", default=False)


@contextmanager
def agent_scope(active: bool = True):
    """What runs inside is done for an agent (see resolve_secrets)"""
    token = _agent_request.set(bool(active))
    try:
        yield
    finally:
        _agent_request.reset(token)


def in_agent_scope() -> bool:
    return _agent_request.get()


def resolve_secrets(text: str, store: SecretStore) -> str:
    """Replace all {{ secrets.KEY }} templates in text with resolved values.

    Raises ValueError if a referenced secret cannot be resolved. For an agent (agent_scope), only the
    secrets of list_available() resolve: an agent knows the names, so it must not reach other values
    (an environment variable of the server, any item of the Bitwarden vault) by guessing one.
    """
    missing = []
    unlisted = []
    listed = set(store.list_available()) if in_agent_scope() else None

    def replacer(match):
        key = match.group(1)
        if listed is not None and key not in listed:
            unlisted.append(key)
            return match.group(0)
        value = store.get(key)
        if not value:
            missing.append(key)
            return match.group(0)
        return value

    result = SECRET_PATTERN.sub(replacer, text)

    if unlisted:
        raise ValueError(
            f"Not a listed secret: {', '.join(sorted(set(unlisted)))} (agents may use the secrets of "
            "the .secrets file / secrets.toml only, see list_secrets)"
        )
    if missing:
        raise ValueError(f"Could not resolve secrets: {', '.join(missing)}")

    return result


def mask_value(value: str, visible: int = 4) -> str:
    """Return a masked version of a secret value for display."""
    if len(value) <= visible:
        return "*" * len(value)
    return value[:visible] + "*" * (len(value) - visible)


#
# Redaction: what an agent reads never holds a secret value
#
# shorter values are not redacted (they would match everywhere); encodings of values shorter than
# MIN_ENCODED_LENGTH are not either
MIN_SECRET_LENGTH = 4
MIN_ENCODED_LENGTH = 8


def _b64_fragments(raw: bytes) -> list[str]:
    """The base64 characters that only depend on `raw`, wherever it starts in the encoded stream
    (one per alignment: the surrounding bytes change the first and last characters)"""
    out = []
    for offset in range(3):
        encoded = base64.b64encode(b"\0" * offset + raw).decode()
        total = offset + len(raw)
        # the full groups only: the last partial group depends on the bytes after the secret
        encoded = encoded[: 4 * (total // 3)]
        # the first characters mix the bytes before the secret
        encoded = encoded[(offset * 4 + 2) // 3 :]
        if len(encoded) >= 6:
            out.append(encoded)
    return out


def secret_variants(value: str) -> list[tuple[str, str]]:
    """[(text, kind)]: the secret as it may appear in an output: as is, and in the usual encodings"""
    if len(value) < MIN_SECRET_LENGTH:
        return []
    variants = [(value, "raw")]
    if len(value) < MIN_ENCODED_LENGTH:
        return variants
    raw = value.encode()
    for fragment in _b64_fragments(raw):
        variants.append((fragment, "base64"))
        url = fragment.replace("+", "-").replace("/", "_")
        if url != fragment:
            variants.append((url, "base64"))
    variants += [
        (raw.hex(), "hex"),
        (raw.hex().upper(), "hex"),
        (value[::-1], "reversed"),
        (quote(value, safe=""), "url"),
        (json.dumps(value)[1:-1], "json"),
    ]
    seen = set()
    return [(t, k) for t, k in variants if t and not (t in seen or seen.add(t))]


class Redactor:
    """Replaces the secret values of a store (and their encodings) in strings, bytes and JSON data"""

    def __init__(self, values: dict[str, str]):
        table = {}
        for value, name in values.items():
            for text, kind in secret_variants(value):
                table.setdefault(text, (name, kind))
        self._table = table
        # longest first: a value containing another one is replaced whole
        texts = sorted(table, key=len, reverse=True)
        self._re = re.compile("|".join(map(re.escape, texts))) if texts else None
        self._bytes = sorted(((t.encode(), name) for t, (name, _) in table.items()), key=lambda x: -len(x[0]))

    @classmethod
    def of(cls, store: SecretStore) -> Redactor:
        return cls(store.known_values())

    def __bool__(self):
        return self._re is not None

    def _replace(self, match) -> str:
        name, kind = self._table[match.group(0)]
        if kind == "raw":
            return "{{ secrets." + name + " }}"
        return f"[redacted: secret {name} ({kind})]"

    def text(self, value: str) -> str:
        if self._re is None or not isinstance(value, str):
            return value
        return self._re.sub(self._replace, value)

    def data(self, value):
        """JSON data with every string (keys included) redacted"""
        if self._re is None:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.data(k): self.data(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.data(v) for v in value]
        return value

    def found_in_bytes(self, content: bytes) -> str | None:
        """Name of a secret found in binary content, None when there is none"""
        for text, name in self._bytes:
            if text in content:
                return name
        return None
