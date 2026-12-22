"""When a detector's last result is reused, and when it runs again."""

from __future__ import annotations

import os
import shutil
from time import time

import pytest
from conda.core.subdir_data import SubdirData
from conftest import reporting

from conda_virtual_package_detectors import detect, environment

DAY = 24 * 60 * 60


@pytest.fixture
def next_plan(plan):
    """Like `plan`, but as a new conda command."""

    def _next_plan(*args):
        detect.detect.cache_clear()
        SubdirData._cache_.clear()
        return plan(*args)

    return _next_plan


@pytest.fixture
def later(monkeypatch):
    def _later(seconds):
        monkeypatch.setattr(
            "conda_virtual_package_detectors.reuse.time", lambda: time() + seconds
        )

    return _later


@pytest.mark.parametrize(
    ("ttl", "valid", "expired"),
    [
        (60, 50, 70),
        ("REBOOT", 50 * 60, 70 * 60),
        (365 * DAY, 29 * DAY, 31 * DAY),
    ],
)
def test_reused_until_it_expires(channel, allow, next_plan, later, ttl, valid, expired):
    channel.add("mpi-detect", reporting(ttl_seconds=ttl))
    assert next_plan()[0]
    later(valid)
    assert next_plan()[0]
    assert channel.run_count == 1
    later(expired)
    assert next_plan()[0]
    assert channel.run_count == 2


@pytest.mark.parametrize("cache", [{}, {"ttl_seconds": 0}, {"watch_env": ["HOME"]}])
def test_runs_every_time_without_a_lifetime(channel, allow, next_plan, cache):
    channel.add("mpi-detect", reporting(**cache))
    assert next_plan()[0]
    assert next_plan()[0]
    assert channel.run_count == 2


def test_reuse_does_not_resolve_the_detector(channel, allow, next_plan, mocker):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    assert next_plan()[0]
    install = mocker.patch.object(detect, "install", side_effect=ValueError)
    assert next_plan()[0]
    assert not install.called


@pytest.mark.parametrize("change", ["appears", "is modified", "disappears"])
def test_runs_again_when_a_watched_path(channel, allow, next_plan, tmp_path, change):
    driver = tmp_path / "driver"
    if change != "appears":
        driver.touch()
    script = reporting(ttl_seconds=60, watch_paths=[str(driver)])
    channel.add("mpi-detect", script)
    assert next_plan()[0]
    assert next_plan()[0]
    assert channel.run_count == 1
    if change == "appears":
        driver.touch()
    elif change == "is modified":
        os.utime(driver, ns=(1, 1))
    else:
        driver.unlink()
    assert next_plan()[0]
    assert channel.run_count == 2


def test_runs_again_when_a_watched_variable_changes(
    channel, allow, next_plan, monkeypatch
):
    monkeypatch.setenv("MPI_TOKEN", "hunter2")
    channel.add("mpi-detect", reporting(ttl_seconds=60, watch_env=["MPI_TOKEN"]))
    assert next_plan()[0]
    assert next_plan()[0]
    assert channel.run_count == 1
    (saved,) = environment.CACHE.glob("*.json")
    assert "hunter2" not in saved.read_text()
    monkeypatch.delenv("MPI_TOKEN")
    assert next_plan()[0]
    assert channel.run_count == 2


def test_expired_result_does_not_come_back(channel, allow, next_plan, monkeypatch):
    script = reporting(ttl_seconds=60, watch_env=["MPI_HOME"])
    channel.add("mpi-detect", f'[ "$MPI_HOME" = broken ] && exit 1\n{script}')
    assert next_plan()[0]
    monkeypatch.setenv("MPI_HOME", "broken")
    assert not next_plan()[0]
    monkeypatch.delenv("MPI_HOME")
    assert next_plan()[0]
    assert channel.run_count == 3


def test_not_shared_between_machines(channel, allow, next_plan, mocker):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    mocker.patch("platform.node", return_value="login")
    assert next_plan()[0]
    mocker.patch("platform.node", return_value="compute")
    assert next_plan()[0]
    assert channel.run_count == 2


def test_not_shared_between_channels(channel, next_plan, tmp_path):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    copy = shutil.copytree(channel.path, tmp_path / "copy")
    (tmp_path / "condarc").write_text(
        "plugins:\n  virtual_package_detector_channels: "
        f"['{channel.url}', '{copy.as_uri()}']\n"
    )
    assert next_plan()[0]
    channel.url = copy.as_uri()
    assert next_plan()[0]
    assert channel.run_count == 2


def test_runs_again_when_the_registered_names_change(channel, allow, next_plan):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    assert next_plan()[0]
    channel.registrations = {"mpi-detect": ["__my_mpi", "__my_other"]}
    channel.write()
    next_plan()
    assert channel.run_count == 2


def test_reuse_still_needs_permission(channel, allow, next_plan, tmp_path):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    assert next_plan()[0]
    (tmp_path / "condarc").write_text("")
    solved, _, err = next_plan()
    assert not solved
    assert "virtual_package_detector_channels" in err


def test_broken_file_counts_as_expired(channel, allow, next_plan):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    assert next_plan()[0]
    (saved,) = environment.CACHE.glob("*.json")
    saved.write_text(saved.read_text()[:-9])
    assert next_plan()[0]
    assert channel.run_count == 2


def test_result_counts_even_if_it_cannot_be_saved(channel, allow, next_plan):
    channel.add("mpi-detect", reporting(ttl_seconds=60))
    assert next_plan()[0]
    (saved,) = environment.CACHE.glob("*.json")
    saved.unlink()
    saved.mkdir()
    solved, _, err = next_plan()
    assert solved
    assert "failed" not in err
