"""`bujang ssh test`: can bujang reach each cluster? Read only, never prompts (BatchMode).

For each host, in parallel:

1. ``ssh -O check <alias>``: is a ControlMaster connection already open
2. ``ssh -o BatchMode=yes -o ConnectTimeout=<t> <alias> true``: reachable without a prompt.
   Failures are classified: auth (keys refused, MFA / keyboard-interactive), host key, DNS,
   timeout, connection refused, unreachable, other.
3. once connected, one round trip: the remote hostname, ``command -v sbatch squeue sacct`` and
   whether the remote workdir exists and is writable (it is not created).
"""

from __future__ import annotations

import shlex
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field

SLURM_TOOLS = ("sbatch", "squeue", "sacct")


@dataclass
class Target:
    """A host to check: the ssh alias of a cluster's login node, or an ssh executor host"""

    host: str
    cluster: str
    remote_folder: str | None = None
    # login hosts need the slurm tools, ssh executor hosts (data movers) do not
    needs_slurm: bool = True


@dataclass
class Result:
    host: str
    cluster: str
    ok: bool = False
    ssh: str = "?"  # ok | auth | hostkey | dns | timeout | refused | unreachable | jump | error
    master: str = "?"  # open | none | no
    slurm: str = "-"  # ok | missing <tools> | n/a
    workdir: str = "-"  # ok | missing | not writable | -
    latency: float | None = None
    remote_hostname: str | None = None
    message: str = ""
    hints: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


# run(args, timeout) -> CompletedProcess, raises subprocess.TimeoutExpired
Runner = Callable[[list[str], float], subprocess.CompletedProcess]


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _batch(timeout: float) -> list[str]:
    return ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(timeout)}"]


def classify(stderr: str) -> tuple[str, str]:
    """ssh failure -> (kind, message)"""
    text = stderr.lower()
    last = next((line for line in reversed(stderr.strip().splitlines()) if line.strip()), "ssh failed")
    if "could not resolve hostname" in text or "name or service not known" in text:
        return "dns", last
    if "host key verification failed" in text or "remote host identification has changed" in text:
        return "hostkey", last
    if "permission denied" in text or "keyboard-interactive" in text or "too many authentication failures" in text:
        return "auth", last
    if "timed out" in text:
        return "timeout", last
    if "connection refused" in text:
        return "refused", last
    if "no route to host" in text or "network is unreachable" in text:
        return "unreachable", last
    # ProxyJump: the jump host failed, ssh only reports the closed stdio forward
    if "connection closed by unknown port 65535" in text or "kex_exchange_identification" in text:
        return "jump", last
    return "error", last


def _remote_script(remote_folder: str | None) -> str:
    lines = ["hostname"]
    lines += [f"command -v {t} >/dev/null 2>&1 && echo has:{t} || echo missing:{t}" for t in SLURM_TOOLS]
    if remote_folder:
        folder = remote_folder
        if folder == "~" or folder.startswith("~/"):
            path = '"$HOME"' + (shlex.quote(folder[1:]) if len(folder) > 1 else "")
        else:
            path = shlex.quote(folder)
        lines.append(
            f'd={path}; if test -d "$d"; then if test -w "$d"; then echo workdir:ok; '
            "else echo workdir:readonly; fi; else echo workdir:missing; fi"
        )
    return "; ".join(lines)


def master_state(host: str, timeout: float = 5, run: Runner = _run, ssh_config: str | None = None) -> str:
    """``ssh -O check <host>``: open (a ControlMaster connection is up), none (the ssh config gives
    the host no ControlPath) or no (no connection open). Local: it does not connect."""
    ssh = ["ssh", "-F", ssh_config] if ssh_config else ["ssh"]
    try:
        r = run([*ssh, "-O", "check", host], timeout)
    except subprocess.TimeoutExpired:
        return "no"
    if r.returncode == 0:
        return "open"
    if "no controlpath" in (r.stderr or "").lower():
        return "none"
    return "no"


def check(target: Target, timeout: float = 15, run: Runner = _run, ssh_config: str | None = None) -> Result:
    result = Result(host=target.host, cluster=target.cluster)
    alias = target.host
    ssh = ["ssh", "-F", ssh_config] if ssh_config else ["ssh"]

    # 1. an open ControlMaster connection
    result.master = master_state(alias, timeout, run, ssh_config)

    # 2. reachable without a prompt
    start = time.monotonic()
    try:
        r = run([*ssh, *_batch(timeout), alias, "true"], timeout + 5)
    except subprocess.TimeoutExpired:
        result.ssh, result.message = "timeout", f"no answer in {timeout:g}s"
        return result
    result.latency = round(time.monotonic() - start, 3)
    if r.returncode != 0:
        result.ssh, result.message = classify(r.stderr or "")
        if result.ssh == "auth":
            result.hints.append(
                f"authentication needs a prompt (keys refused or MFA): run `ssh {alias}` once in a terminal "
                "to open the shared connection"
            )
        elif result.ssh == "hostkey":
            result.hints.append(f"accept or fix the host key: run `ssh {alias}` once in a terminal")
        elif result.ssh == "jump":
            result.hints.append(f"the ProxyJump host of `{alias}` failed: test it first (`ssh -G {alias}` shows it)")
        elif result.ssh == "dns":
            result.hints.append(f"`{alias}` does not resolve: is it in ~/.ssh/config (bujang ssh install)?")
        result.latency = None
        return result
    result.ssh = "ok"

    # 3. slurm tools and the workdir, one round trip
    try:
        r = run([*ssh, *_batch(timeout), alias, _remote_script(target.remote_folder)], timeout + 5)
    except subprocess.TimeoutExpired:
        result.message = "the checks on the host timed out"
        return result
    out = (r.stdout or "").splitlines()
    result.remote_hostname = out[0].strip() if out else None
    missing = [line.split(":", 1)[1] for line in out if line.startswith("missing:")]
    if not target.needs_slurm:
        result.slurm = "n/a" if missing else "ok"
    else:
        found = any(x.startswith("has:") for x in out)
        result.slurm = "ok" if found and not missing else f"missing {' '.join(missing) or 'sbatch squeue sacct'}"

    state = next((line.split(":", 1)[1] for line in out if line.startswith("workdir:")), None)
    if target.remote_folder is None:
        result.workdir = "-"
    elif state == "ok":
        result.workdir = "ok"
    elif state == "missing":
        result.workdir = "missing"
        result.hints.append(f"{target.remote_folder} is missing, it will be created on first submit")
    elif state == "readonly":
        result.workdir = "not writable"
    else:
        result.workdir = "?"

    problems = []
    if result.slurm.startswith("missing"):
        problems.append(f"slurm tools {result.slurm}")
    if result.workdir in ("not writable", "?"):
        problems.append(f"{target.remote_folder}: {result.workdir}")
    result.message = "; ".join(problems)
    result.ok = not problems
    return result


def check_all(
    targets: list[Target],
    timeout: float = 15,
    run: Runner = _run,
    ssh_config: str | None = None,
    deadline: float | None = None,
) -> list[Result]:
    """check() every target in parallel threads.

    `deadline`: seconds to wait for all of them (None: until each one is done, every command
    has its own timeout); a host without a result by then is reported as a timeout.
    """
    if not targets:
        return []
    pool = ThreadPoolExecutor(max_workers=min(16, len(targets)))
    futures = [pool.submit(check, t, timeout, run, ssh_config) for t in targets]
    done, _ = wait(futures, timeout=deadline)
    results = []
    for target, future in zip(targets, futures, strict=True):
        if future not in done:
            results.append(
                Result(host=target.host, cluster=target.cluster, ssh="timeout", message=f"no result in {deadline:g}s")
            )
            continue
        try:
            results.append(future.result())
        except Exception as exc:  # a bug, not a failure of the host: still one row
            results.append(Result(host=target.host, cluster=target.cluster, ssh="error", message=str(exc)))
    # the commands left have their own timeout: do not wait for them
    pool.shutdown(wait=False, cancel_futures=True)
    return results


def table(results: list[Result]) -> str:
    rows = [("host", "cluster", "ssh", "master", "slurm", "workdir", "latency")]
    for r in results:
        latency = f"{r.latency * 1000:.0f} ms" if r.latency is not None else "-"
        rows.append((r.host, r.cluster, r.ssh, r.master, r.slurm, r.workdir, latency))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip() for row in rows]
    for r in results:
        for text in ([r.message] if r.message else []) + r.hints:
            lines.append(f"  {r.host}: {text}")
    return "\n".join(lines)
