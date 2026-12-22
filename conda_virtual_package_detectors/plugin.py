"""Hooks for conda. conda imports this module on every run, so keep it light."""

from __future__ import annotations

import sys

from conda.plugins import hookimpl


@hookimpl
def conda_settings():
    from conda.common.configuration import PrimitiveParameter, SequenceParameter
    from conda.plugins.types import CondaSetting

    yield CondaSetting(
        name="virtual_package_detector_channels",
        description="Channels whose virtual package detectors run without asking.",
        parameter=SequenceParameter(PrimitiveParameter("", element_type=str)),
    )


@hookimpl
def conda_pre_solves():
    from conda.plugins.types import CondaPreSolve

    from .detect import run_detectors

    yield CondaPreSolve(name="virtual-package-detectors", action=run_detectors)


@hookimpl
def conda_virtual_packages():
    # detect.py is only loaded once a solve has started, so `conda info` gets nothing
    if detect := sys.modules.get(f"{__package__}.detect"):
        yield from detect.virtual_packages()
