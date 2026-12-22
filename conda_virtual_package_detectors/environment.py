"""Install a detector into an environment of its own and run it there."""

from __future__ import annotations

import os
import subprocess
from hashlib import sha256
from pathlib import Path

from conda.activate import PosixActivator
from conda.base.constants import APP_NAME, DepsModifier, UpdateModifier
from conda.base.context import context
from conda.core.link import PrefixSetup, UnlinkLinkTransaction
from conda.core.package_cache_data import PackageCacheData
from conda.gateways.disk.delete import rm_rf
from conda.gateways.disk.lock import lock
from conda.models.channel import Channel
from conda.models.match_spec import MatchSpec
from conda.models.prefix_graph import PrefixGraph
from platformdirs import user_cache_dir

from .report import Report, parse_report

CACHE = Path(user_cache_dir(APP_NAME, appauthor=APP_NAME)) / "virtual-package-detectors"
COMPLETE = ".complete"
TIMEOUT = 30
MAX_OUTPUT = 1024 * 1024


def install(channel: Channel, detector: str) -> Path:
    """Resolve the detector and return an environment with exactly those packages."""
    solver = context.plugin_manager.get_cached_solver_backend()(
        str(CACHE / "solve"),  # never created, so nothing counts as installed
        [channel],
        context.subdirs,
        specs_to_add=[MatchSpec(detector)],
    )
    # looking for a newer conda takes far longer than solving for a detector
    with context._override("notify_outdated_conda", False):
        solution = solver.solve_final_state(
            # don't take these from the user's command line
            update_modifier=UpdateModifier.UPDATE_SPECS,
            deps_modifier=DepsModifier.NOT_SET,
            ignore_pinned=True,
        )
    records = PrefixGraph(r for r in solution if not r.name.startswith("__")).graph
    key = "\n".join(sorted(f"{r.url} {r.sha256 or r.md5}" for r in records))
    prefix = CACHE / f"{detector}-{sha256(key.encode()).hexdigest()[:16]}"
    CACHE.mkdir(parents=True, exist_ok=True)
    with Path(f"{prefix}.lock").open("a+") as file, lock(file, lock_attempts=300):
        if (prefix / COMPLETE).exists():
            return prefix
        rm_rf(prefix)
        # conda doesn't execute transactions in a dry run
        with (
            context._override("dry_run", False),
            context._override("register_envs", False),
            context._override("shortcuts", False),  # they go outside the environment
        ):
            transaction = UnlinkLinkTransaction(
                PrefixSetup(str(prefix), (), tuple(records), (), (), ())
            )
            transaction.download_and_extract()
            for record in records:
                refuse_link_scripts(record)
            transaction.execute()
        (prefix / COMPLETE).touch()
    return prefix


def refuse_link_scripts(record) -> None:
    """The draft forbids running them, and conda can't skip them."""
    package = PackageCacheData.get_entry_to_link(record)
    # in bin, or in python-scripts for noarch Python packages
    if any(Path(package.extracted_package_dir).glob("*/.*link.sh")):
        raise ValueError(f"{record.name} has a link script")


def run(prefix: Path, detector: str, names: list[str]) -> Report:
    activation = PosixActivator().build_stack(str(prefix))
    env = {**os.environ, **{k: str(v) for k, v in activation["export_vars"].items()}}
    for name in activation["unset_vars"]:
        env.pop(name, None)
    stderr = b""
    # shortcut: checks the output size at the end and only kills the detector itself,
    # read in chunks and kill the process group before this runs untrusted channels
    try:
        process = subprocess.run(
            [prefix / "bin" / detector],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT,
        )
        stderr = process.stderr
        if process.returncode:
            raise ValueError(f"exit status {process.returncode}")
        if len(process.stdout) + len(stderr) > MAX_OUTPUT:
            raise ValueError("more than 1 MiB of output")
        return parse_report(process.stdout, names)
    except Exception as error:
        stderr = stderr or getattr(error, "stderr", None) or b""
        diagnostics = stderr.decode(errors="replace").strip()[-500:]
        raise ValueError(f"{error}\n{diagnostics}".strip()) from error
