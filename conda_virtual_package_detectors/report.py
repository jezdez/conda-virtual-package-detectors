"""Check what a detector reports (conda/ceps#191)."""

from __future__ import annotations

import json
import re

from conda.models.version import VersionOrder

# conda also accepts versions like "5.0-1", which crash the rattler solver
VERSION = re.compile(r"[a-zA-Z0-9_.+!]{1,64}")
BUILD_STRING = re.compile(r"[a-zA-Z0-9_.+]{1,64}")


def parse_report(raw: bytes, names: list[str]) -> dict[str, tuple[str, str] | None]:
    try:
        report = json.loads(raw.decode())
    except ValueError as error:
        raise ValueError(f"the report is not JSON: {error}") from None
    # repr: true and 1.0 are equal to 1 in Python
    if not isinstance(report, dict) or repr(report.get("version")) != "1":
        raise ValueError("the report needs version 1")
    packages = report.get("virtual_packages")
    if not isinstance(packages, dict) or not isinstance(report.get("cache", {}), dict):
        raise ValueError("virtual_packages and cache must be objects")
    packages = {name.lower(): package for name, package in packages.items()}
    if wrong := packages.keys() ^ set(names):
        raise ValueError(f"missing or unregistered names: {', '.join(sorted(wrong))}")
    return {name: parse_package(name, package) for name, package in packages.items()}


def parse_package(name: str, package: object) -> tuple[str, str] | None:
    if package is None:
        return None
    if not isinstance(package, dict):
        raise ValueError(f"{name} must be an object or null")
    version, build = package.get("version"), package.get("build_string", "0")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError(f"{name} needs a version")
    VersionOrder(version)
    if not isinstance(build, str) or not BUILD_STRING.fullmatch(build):
        raise ValueError(f"{name} has an invalid build string")
    return version, build
