"""What the `bujang cluster` commands share: the cluster files, the spec, the connection test."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys

import yaml

PREFIX = "cluster-"
HEADER = "# bujang cluster (written by `bujang cluster add`, edit freely)\n"
# the profile of a fake slurm machine without --profile: resources are not enforced there
FAKE_SLURM_PROFILES = {"default": ["--ntasks=1", "--time=1:00:00"]}


def user_dir() -> str:
    from ..settings import resolve_config

    folder = resolve_config().user_config_dir
    if not folder:
        raise SystemExit("bujang cluster: the user config dir is turned off (BUJANG_USER_CONFIG_DIR is empty)")
    return os.path.expanduser(folder)


def cluster_file(name: str) -> str:
    return os.path.join(user_dir(), f"{PREFIX}{name}.yaml")


def parse_profile(item: str) -> tuple[str, list[str]]:
    """NAME='--arg --arg' -> (NAME, [args])"""
    name, sep, args = item.partition("=")
    if not sep or not name.strip():
        raise SystemExit(f"bujang cluster: --profile {item!r}: expected NAME='--sbatch --args'")
    return name.strip(), shlex.split(args)


def build_spec(name: str, opts) -> dict:
    spec = {"ssh": opts.ssh or name}
    remote_folder = opts.remote_folder or ("~/bujang/jobs" if opts.fake_slurm else None)
    if remote_folder:
        spec["remote_folder"] = remote_folder
    if opts.fake_slurm:
        # the jobs run on the machine itself: the epilogue runs there, no ssh back to a login node
        spec["login_host"] = "local"
    elif opts.login_host:
        spec["login_host"] = opts.login_host
    if opts.proxy:
        spec["proxy"] = True
    if opts.login:
        spec["login"] = opts.login
    profiles = dict(parse_profile(p) for p in opts.profile)
    if not profiles and opts.fake_slurm:
        profiles = dict(FAKE_SLURM_PROFILES)
    if profiles:
        spec["profiles"] = profiles
    if opts.scripts:
        spec["scripts"] = [os.path.abspath(os.path.expanduser(s)) for s in opts.scripts]
    return spec


def render(name: str, spec: dict, fake_slurm: bool) -> str:
    text = HEADER
    if fake_slurm:
        text += "# a machine running the fake slurm of bujang (`bujang service slurm` on it)\n"
    return text + yaml.safe_dump({"clusters": {name: spec}}, sort_keys=False)


def ssh_run(host: str, command: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, command], capture_output=True, text=True, timeout=timeout
    )


def setup_fake_slurm(host: str, remote_bujang: str) -> int:
    """`bujang service slurm --add-to-path` on `host`: the fake slurm server and its shims"""
    command = f"{remote_bujang} service slurm --add-to-path"
    print(f"[cluster] on {host}: {command}", file=sys.stderr)
    result = ssh_run(host, command, timeout=300)
    sys.stderr.write(result.stdout + result.stderr)
    if result.returncode != 0:
        print(
            f"[cluster] the setup failed on {host}: is bujang installed there? (--remote-bujang PATH)",
            file=sys.stderr,
        )
    return result.returncode


def test_cluster(name: str, spec: dict, fake_slurm: bool) -> bool:
    from ... import sshcheck

    if spec["ssh"] == "local":
        print("[cluster] ssh: local, no connection to test", file=sys.stderr)
        return True
    target = sshcheck.Target(spec["ssh"], name, spec.get("remote_folder"), needs_slurm=True)
    (result,) = sshcheck.check_all([target], 15)
    print(sshcheck.table([result]))
    ok = result.ok
    if ok and fake_slurm:
        # the shims are there: does the fake slurm server answer?
        reply = ssh_run(spec["ssh"], "squeue -h", timeout=30)
        if reply.returncode == 0:
            print("[cluster] the fake slurm answers", file=sys.stderr)
        else:
            ok = False
            print(
                f"[cluster] the fake slurm does not answer: {(reply.stderr or reply.stdout).strip()}", file=sys.stderr
            )
    if not ok and fake_slurm:
        print(
            f"[cluster] on {spec['ssh']}: `bujang service slurm --add-to-path` (or --setup here). The PATH line"
            " goes at the top of ~/.bashrc, where `ssh host cmd` reads it.",
            file=sys.stderr,
        )
    return ok


def _merged():
    from ...server.sources import MergedConfig, collect_sources
    from ..settings import resolve_config

    config = resolve_config()
    sources, plugins = collect_sources(config.plugins, config.config_paths, config.user_config_dir)
    return config, MergedConfig.merge(sources, plugins)


def _sources() -> dict:
    return _merged()[1].cluster_sources
