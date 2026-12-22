"""Measure what the plugin adds to conda, and the same detector through py-rattler.

Every sample is a fresh process. `pixi run bench` prints medians.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).parent

CONDA = [str(Path(sys.executable).with_name("conda"))]
WITHOUT = [*CONDA, "--disable-plugins", "conda-virtual-package-detectors"]

# conda imports disabled plugins too, so --disable-plugins doesn't show this cost
IMPORT = """
import time
from conda.plugins.manager import get_plugin_manager
import conda.cli.main
start = time.perf_counter()
import conda_virtual_package_detectors.plugin
print(time.perf_counter() - start)
"""

RATTLER = """
import asyncio, sys
from rattler import Gateway, GenericVirtualPackage, VirtualPackage
from rattler.platform import Platform
from rattler.virtual_package.detectors import detect_virtual_packages

async def main(channel, cache):
    gateway = Gateway(cache_dir=cache)
    here = str(Platform.current())
    registered = await gateway.virtual_package_detectors([channel], [here, "noarch"])
    outcome = await detect_virtual_packages(
        registered.accepted, gateway, here, here,
        [package.into_generic() for package in VirtualPackage.detect()],
        consent=True, cache_dir=cache,
    )
    assert not outcome.failures, outcome.failures
    assert [str(r.name.normalized) for r in outcome.results] == ["__my_mpi"]

asyncio.run(main(*sys.argv[1:]))
"""


def run(*command: str, env: dict[str, str]) -> tuple[float, str]:
    start = time.perf_counter()
    done = subprocess.run(command, env=env, capture_output=True, text=True)
    seconds = time.perf_counter() - start
    if done.returncode:
        raise SystemExit(done.stderr[-2000:])
    return seconds, done.stdout


def compare(title: str, env: dict[str, str], *args: str, samples: int = 10) -> None:
    sides = {"without": WITHOUT, "with": CONDA}
    times: dict[str, list[float]] = {side: [] for side in sides}
    for sample in range(samples + 1):
        for side, command in sides.items():
            seconds, _ = run(*command, *args, env=env)
            if sample:  # the first round fills the caches
                times[side].append(seconds)
    before, after = median(times["without"]), median(times["with"])
    extra = (after - before) * 1000
    print(f"{title}: {before:.3f} s without, {after:.3f} s with ({extra:+.0f} ms)")


def first_runs(function, folder: Path, samples: int = 5) -> float:
    def sample():
        shutil.rmtree(folder, ignore_errors=True)
        return function()[0]

    return median(sample() for _ in range(samples))


def main() -> None:
    sys.path.insert(0, str(ROOT / "tests"))
    from conftest import GOOD, LocalChannel, reporting

    with tempfile.TemporaryDirectory() as temporary:
        tmp = Path(temporary)
        channel = LocalChannel(tmp / "channel")
        channel.add("mpi-detect", GOOD)
        reusable = LocalChannel(tmp / "reusable")
        reusable.add("mpi-detect", reporting(ttl_seconds=3600))
        (tmp / "condarc").write_text(
            "plugins:\n  virtual_package_detector_channels: "
            f"['{channel.url}', '{reusable.url}']\n"
        )
        env = {
            **os.environ,
            "HOME": str(tmp / "home"),
            "XDG_CACHE_HOME": str(tmp / "home" / ".cache"),
            "CONDARC": str(tmp / "condarc"),
            "CONDA_PKGS_DIRS": str(tmp / "pkgs"),
            "CONDA_NUMBER_CHANNEL_NOTICES": "0",
        }
        (tmp / "home").mkdir()
        solve = ("create", "--dry-run", "--json", "--prefix", str(tmp / "env"))
        local = (*solve, "--override-channels", "--channel", channel.url, "other")
        reuse = (*solve, "--override-channels", "--channel", reusable.url, "other")
        forge = (*solve, "--override-channels", "--channel", "conda-forge", "zlib")
        defaults = (*solve, "--override-channels", "--channel", "defaults", "zlib")

        python = (sys.executable, "-c")
        imports = [float(run(*python, IMPORT, env=env)[1]) for _ in range(15)]
        print(f"plugin import at conda startup: {median(imports) * 1000:.1f} ms")
        compare("conda-forge dry run, no detectors", env, *forge)
        compare("defaults dry run, no detectors", env, *defaults)
        compare("local dry run, one detector", env, *local)
        assert channel.run_count
        compare("local dry run, reusable result", env, *reuse)
        assert reusable.run_count == 1

        cache = tmp / "home" / ".cache" / "conda"
        first = first_runs(lambda: run(*CONDA, *local, env=env), cache)
        print(f"local dry run, detector not installed yet: {first:.3f} s")

        cache = tmp / "rattler"
        args = (*python, RATTLER, channel.url, str(cache))
        first = first_runs(lambda: run(*args, env=env), cache)
        later = median(run(*args, env=env)[0] for _ in range(15))
        print(f"py-rattler process: {first:.3f} s first, {later:.3f} s later")


if __name__ == "__main__":
    main()
