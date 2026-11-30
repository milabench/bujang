"""`bujang cluster list`: the clusters and where they come from."""

from __future__ import annotations

from dataclasses import dataclass

from argklass.command import Command

from . import common


class List(Command):
    """The clusters, their profiles and the file they come from"""

    name: str = "list"

    @dataclass
    class Arguments:
        pass

    @staticmethod
    def execute(opts) -> int:
        from ...server.slurm import cluster_profiles, clusters_from_dict

        config, merged = common._merged()
        clusters = clusters_from_dict(merged.clusters, None, config.workdir)
        rows = [("cluster", "ssh", "remote folder", "profiles", "from")]
        for name, ctx in clusters.items():
            source = merged.cluster_sources[name][-1]
            count = str(len(cluster_profiles(name, ctx)))
            rows.append((name, ctx.ssh, ctx.remote_folder, count, source.get("path") or source["name"]))
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        for row in rows:
            print("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())
        return 0


COMMANDS = List
