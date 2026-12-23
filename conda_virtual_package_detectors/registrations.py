"""Read and validate the detectors a channel registers (conda/ceps#192)."""

from __future__ import annotations

import json
import re
from logging import getLogger

from conda.base.context import context
from conda.core.subdir_data import SubdirData
from conda.models.channel import Channel, all_channel_urls

log = getLogger(__name__)

PACKAGE_NAME = re.compile(r"(?!__)[a-z0-9_][a-z0-9_.-]{0,63}")
# at most 64 characters, then the pattern from the draft
VIRTUAL_NAME = re.compile(r"(?=.{1,64}\Z)__[a-z0-9][._-]?([a-z0-9]+([._-]|\Z))*")


def override_variable(name: str) -> str:
    return "CONDA_OVERRIDE_" + re.sub("[-.]", "_", name[2:]).upper()


def group_by_channel(channels, subdirs) -> dict[Channel, list[str]]:
    groups: dict[Channel, list[str]] = {}
    for url in all_channel_urls(channels, subdirs):
        channel = Channel(url)
        # drop the platform, keep the credentials
        groups.setdefault(Channel(**{**channel.dump(), "platform": None}), []).append(
            url
        )
    return groups


def read_detectors(url: str) -> object:
    """Read one subdir's registrations, from the small shard index if possible."""
    from conda._private.shards.shards import fetch_shards_index

    subdir_data = SubdirData(Channel(url))
    shards = context.repodata_use_shards and fetch_shards_index(subdir_data)
    if shards:
        info = shards.shards_index["info"]
    else:
        info = read_info(subdir_data.repo_fetch.fetch_latest()[0])
    return info.get("virtual_package_detectors", {})


def read_info(repodata: str | dict) -> dict:
    """Parse only `info` if it comes first, as conda-index writes it."""
    if isinstance(repodata, str):
        if start := re.match(r'\s*{\s*"info"\s*:\s*', repodata):
            return json.JSONDecoder().raw_decode(repodata, start.end())[0]
        repodata = json.loads(repodata)
    return repodata.get("info", {})


def parse_registrations(tables: list[object]) -> dict[str, list[str]]:
    """Validate one channel's registrations. Any error drops them all."""
    merged: dict[str, list[str]] = {}
    for table in tables:
        if not isinstance(table, dict):
            raise ValueError("virtual_package_detectors is not an object")
        for detector, names in table.items():
            detector = detector.lower()
            if not PACKAGE_NAME.fullmatch(detector):
                raise ValueError(f"{detector!r} is not a package name")
            if not isinstance(names, list) or not all(
                isinstance(n, str) for n in names
            ):
                raise ValueError(f"{detector} needs a list of names")
            if not 1 <= len(names) <= 16:
                raise ValueError(f"{detector} needs 1 to 16 names")
            names = [name.lower() for name in names]
            if set(merged.setdefault(detector, names)) != set(names):
                raise ValueError(f"{detector} has different names per subdir")
    if len(merged) > 64:
        raise ValueError("more than 64 detectors")
    variables = [override_variable(name) for names in merged.values() for name in names]
    if len(set(variables)) != len(variables):
        raise ValueError("two names are equal or share an override variable")
    valid = {}
    for detector, names in merged.items():
        good = [name for name in names if VIRTUAL_NAME.fullmatch(name)]
        if len(good) != len(names):
            log.warning("Ignoring invalid virtual package names of %s.", detector)
        if good:
            valid[detector] = good
    return valid
