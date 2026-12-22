from __future__ import annotations

import hashlib
import io
import json
import tarfile
from typing import TYPE_CHECKING

import pytest
from conda.base.context import context, reset_context
from conda.core.subdir_data import SubdirData

from conda_virtual_package_detectors import detect, environment

if TYPE_CHECKING:
    from pathlib import Path

pytest_plugins = ["conda.testing.fixtures"]

REPORT = '{"version": 1, "virtual_packages": {"__my_mpi": {"version": "5.0"}}}'
GOOD = f"echo '{REPORT}'"


def reporting(**cache) -> str:
    packages = {"__my_mpi": {"version": "5.0"}}
    report = {"version": 1, "virtual_packages": packages, "cache": cache}
    return f"echo '{json.dumps(report)}'"


class LocalChannel:
    """A channel in a folder, with an `app` package that needs __my_mpi."""

    def __init__(self, path: Path):
        self.path = path
        self.url = path.as_uri()
        self.runs = path / "runs"
        self.packages: dict[str, dict] = {}
        self.registrations: object = {"mpi-detect": ["__my_mpi"]}
        self.add("app", depends=["__my_mpi >=5"])
        self.add("other")

    def add(self, name: str, script: str = "", extra: str = "", **fields):
        """Add a package. A detector's script also records each run."""
        files = {}
        if script:
            files[f"bin/{name}"] = (
                f'#!/bin/sh\necho {name} >> "{self.runs}"\n{script}\n'
            )
        if extra:
            files[extra] = "#!/bin/sh\n"
        index = {
            "name": name,
            "version": "1.0",
            "build": "0",
            "build_number": 0,
            "depends": [],
            "subdir": "noarch",
            "noarch": "generic",
            **fields,
        }
        paths = [
            {
                "_path": path,
                "path_type": "hardlink",
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "size_in_bytes": len(text),
            }
            for path, text in files.items()
        ]
        files["info/index.json"] = json.dumps(index)
        files["info/files"] = "".join(f"{path['_path']}\n" for path in paths)
        files["info/paths.json"] = json.dumps({"paths": paths, "paths_version": 1})
        (self.path / "noarch").mkdir(parents=True, exist_ok=True)
        archive = self.path / "noarch" / f"{name}-1.0-0.tar.bz2"
        with tarfile.open(archive, "w:bz2") as tar:
            for path, text in files.items():
                member = tarfile.TarInfo(path)
                member.size = len(text)
                member.mode = 0o755
                tar.addfile(member, io.BytesIO(text.encode()))
        data = archive.read_bytes()
        self.packages[archive.name] = {
            **index,
            "md5": hashlib.md5(data).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
        self.write()

    def write(self):
        info = {"subdir": "noarch"}
        if self.registrations is not None:
            info["virtual_package_detectors"] = self.registrations
        repodata = {"info": info, "packages": self.packages, "packages.conda": {}}
        (self.path / "noarch" / "repodata.json").write_text(json.dumps(repodata))

    @property
    def run_count(self) -> int:
        return len(self.runs.read_text().split()) if self.runs.exists() else 0


@pytest.fixture
def channel(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "CACHE", tmp_path / "detectors")
    monkeypatch.setenv("CONDARC", str(tmp_path / "condarc"))
    monkeypatch.setenv("CONDA_PKGS_DIRS", str(tmp_path / "pkgs"))
    detect.detect.cache_clear()
    detect.results.clear()
    SubdirData._cache_.clear()
    yield LocalChannel(tmp_path / "channel")
    detect.detect.cache_clear()
    detect.results.clear()


@pytest.fixture
def plain(channel, tmp_path):
    """A second channel, with only `tool` and no detectors."""
    plain = LocalChannel(tmp_path / "plain")
    plain.registrations = None
    plain.packages.clear()
    plain.add("tool")
    return plain


@pytest.fixture
def allow(channel, tmp_path):
    (tmp_path / "condarc").write_text(
        f"plugins:\n  virtual_package_detector_channels: ['{channel.url}']\n"
    )


@pytest.fixture
def plan(channel, conda_cli, tmp_path):
    """Dry-run an environment with `app`. Returns whether it solved, and stderr."""

    def _plan(package="app", *args):
        reset_context()
        # conda keeps using the first solver of a process, whatever --solver says
        context.plugin_manager.get_cached_solver_backend.cache_clear()
        out, err, error = conda_cli(
            *("create", "--dry-run", "--prefix", tmp_path / "env"),
            *("--override-channels", "--channel", channel.url, *args, package),
            raises=Exception,
        )
        return error.type.__name__ == "DryRunExit", out, err

    return _plan
