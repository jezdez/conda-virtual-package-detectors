"""Check what a detector reports (conda/ceps#191)."""

from __future__ import annotations

import json
import os
import re
from typing import NamedTuple

from conda.models.version import VersionOrder

# conda also accepts versions like "5.0-1", which crash the rattler solver
VERSION = re.compile(r"[a-zA-Z0-9_.+!]{1,64}")
BUILD_STRING = re.compile(r"[a-zA-Z0-9_.+]{1,64}")
HOUR = 60 * 60
MAX_TTL = 30 * 24 * HOUR


class Report(NamedTuple):
    raw: str
    packages: dict[str, tuple[str, str] | None]
    ttl: int  # seconds, 0 means the report can't be reused
    paths: list[str]
    variables: list[str]


def parse_report(raw: bytes, names: list[str]) -> Report:
    try:
        text = raw.decode()
        report = json.loads(text)
    except ValueError as error:
        raise ValueError(f"the report is not JSON: {error}") from None
    # repr: true and 1.0 are equal to 1 in Python
    if not isinstance(report, dict) or repr(report.get("version")) != "1":
        raise ValueError("the report needs version 1")
    packages, cache = report.get("virtual_packages"), report.get("cache", {})
    if not isinstance(packages, dict) or not isinstance(cache, dict):
        raise ValueError("virtual_packages and cache must be objects")
    packages = {name.lower(): package for name, package in packages.items()}
    if wrong := packages.keys() ^ set(names):
        raise ValueError(f"missing or unregistered names: {', '.join(sorted(wrong))}")
    paths = parse_strings(cache, "watch_paths")
    if not all(map(os.path.isabs, paths)):
        raise ValueError("watch_paths must be absolute")
    return Report(
        text,
        {name: parse_package(name, package) for name, package in packages.items()},
        parse_ttl(cache.get("ttl_seconds", 0)),
        paths,
        parse_strings(cache, "watch_env"),
    )


def parse_ttl(ttl: object) -> int:
    if ttl == "REBOOT":
        # shortcut: the draft's fallback for clients that can't see reboots, compare
        # boot IDs once a detector needs its result for longer
        return HOUR
    if type(ttl) is not int or ttl < 0:  # True is an int too
        raise ValueError("ttl_seconds must be a whole number of seconds or REBOOT")
    return min(ttl, MAX_TTL)


def parse_strings(cache: dict, field: str) -> list[str]:
    values = cache.get(field, [])
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"{field} must be a list of strings")
    if len(values) > 32 or any(len(value.encode()) > 4096 for value in values):
        raise ValueError(f"{field} allows 32 strings of at most 4096 bytes")
    return values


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
