"""Calling the dcgeo-parse tool (docker/dcgeo-parse).

By default it runs as the Docker image "dcgeo-parse". Each mode can be
replaced by a command template in the environment, e.g. to use a native
build on a cluster without Docker:

    DCGEO_CONTEXT_CMD  context mode   fields: {dir} {name} {out_dir} {out_name} {limit}
    DCGEO_EDGES_CMD    edges mode     fields: {dir} {out_edges} {out_nodes} {out_disks} {inputs}
    DCGEO_IPINFO_CMD   ipinfo mode    fields: {dir} {name} {path} {limit}

When the tool cannot run, the callers fall back to their Python versions.
"""
from __future__ import annotations

import os
import shlex
import subprocess

IMAGE = "dcgeo-parse"


def command(template_variable: str, default: list[str], **fields) -> list[str]:
    """The command for one mode: the environment template if set, else the
    Docker default."""
    template = os.environ.get(template_variable)
    if template:
        return shlex.split(template.format(**fields), posix=(os.name != "nt"))
    return default


def run(cmd: list[str], stdin_text: str | None = None):
    """Run a tool command; None when it cannot be started at all."""
    # Git Bash rewrites "dir:/data" volume arguments unless told not to.
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    try:
        return subprocess.run(cmd, input=stdin_text, capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env)
    except OSError:
        return None
