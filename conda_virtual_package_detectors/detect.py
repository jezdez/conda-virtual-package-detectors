"""Find and run the detectors of the channels in use before a solve.

Follows the drafts in conda/ceps#191 (protocol) and conda/ceps#192 (registration).
The README lists the differences.
"""

from __future__ import annotations

import os
import sys
from contextlib import redirect_stdout
from functools import cache
from io import StringIO
from itertools import chain
from logging import getLogger

from conda.auxlib import NULL
from conda.base.context import context
from conda.core.prefix_data import PrefixData
from conda.models.channel import Channel
from conda.models.match_spec import MatchSpec
from conda.plugins.types import CondaVirtualPackage
from conda.reporters import get_spinner, prompt

from . import reuse
from .environment import install, run
from .registrations import (
    group_by_channel,
    override_variable,
    parse_registrations,
    read_detectors,
)

log = getLogger(__name__)

SETTING = "virtual_package_detector_channels"

# What the virtual package hook returns: name -> (version, build), or None if absent
results: dict[str, tuple[str, str] | None] = {}


def run_detectors(specs_to_add=(), _specs_to_remove=()) -> None:
    """Pre-solve hook."""
    results.clear()  # detectors must not see each other's results
    named = [spec.get_exact_value("channel") for spec in specs_to_add]
    named += installed_channels()
    urls = {url for channel in named if channel for url in channel.base_urls if url}
    # a configured channel can have credentials, these never do
    urls -= {url for name in context.channels for url in Channel(name).base_urls}
    results.update(detect((*context.channels, *sorted(urls)), context.subdirs))


def installed_channels() -> list[Channel]:
    """The channels of installed packages that need a detector.

    Without its virtual package, solvers can refuse to change the environment.
    """
    known = known_variables()
    return [
        record.channel
        for record in PrefixData(context.target_prefix).iter_records()
        if any(
            dep.startswith("__") and override_variable(MatchSpec(dep).name) not in known
            for dep in record.depends
        )
    ]


def known_variables() -> set[str]:
    """The override variables of the names that conda and other plugins provide."""
    return {
        override_variable(f"__{hook.name}")
        for hook in context.plugin_manager.get_hook_results("virtual_packages")
    }


def virtual_packages():
    """Virtual package hook."""
    for name, result in results.items():
        version, build = result or (NULL, None)
        if (value := override(name)) is not None:
            version, build = value.strip() or NULL, None
        yield CondaVirtualPackage(name=name[2:], version=version, build=build)


def override(name: str) -> str | None:
    """The user's value for a name. conda itself doesn't map `-` and `.` to `_`."""
    value = os.environ.get(override_variable(name))
    if value is None:
        value = (context.override_virtual_packages or {}).get(name[2:])
    return value


@cache  # conda can start several solves per command: ask and run once
def detect(
    channels: tuple[str, ...], subdirs: tuple[str, ...]
) -> dict[str, tuple[str, str] | None]:
    found: dict[str, tuple[str, str] | None] = {}
    taken = known_variables()
    for channel, urls in group_by_channel(channels, subdirs).items():
        try:
            registrations = parse_registrations([read_detectors(url) for url in urls])
        except Exception as error:
            log.warning(
                "Ignoring the virtual package detectors of %s: %s", channel, error
            )
            continue
        wanted = {}
        for detector, names in registrations.items():
            variables = {override_variable(name): name for name in names}
            if clash := taken & variables.keys():
                log.warning(
                    "Ignoring %s from %s: %s is already taken.",
                    *(
                        detector,
                        channel,
                        ", ".join(variables[v] for v in sorted(clash)),
                    ),
                )
                continue
            taken |= variables.keys()
            found.update(dict.fromkeys(names))
            if any(override(name) is None for name in names):
                wanted[detector] = names
        if wanted and subdirs[0] != context._native_subdir():
            log.warning(
                "Not running %s from %s for another platform. Use %s instead.",
                ", ".join(wanted),
                channel,
                ", ".join(map(override_variable, chain(*wanted.values()))),
            )
            continue
        if not wanted or not allowed(channel, wanted):
            continue
        for detector, names in wanted.items():
            try:
                file = reuse.report_file(channel, detector)
                if (report := reuse.load(file, names)) is None:
                    # hide the nested install's progress, it looks like the user's own
                    with (
                        get_spinner(f"Running {detector}"),
                        redirect_stdout(StringIO()),
                    ):
                        report = run(install(channel, detector), detector, names)
                    reuse.save(file, report)
                found.update(report.packages)
            # nothing here may stop the user's solve, and some solvers exit on failure
            except (Exception, SystemExit) as error:
                log.warning("Detector %s from %s failed: %s", detector, channel, error)
    return found


def can_ask() -> bool:
    # --yes answers questions about the plan, which nobody has seen yet
    return bool(sys.stdin and sys.stdin.isatty()) and not (
        context.always_yes or context.json or context.dry_run
    )


def allowed(channel: Channel, detectors: dict[str, list[str]]) -> bool:
    trusted = getattr(context.plugins, SETTING)
    if any(channel.base_url in Channel(name).base_urls for name in trusted):
        return True
    programs = ", ".join(detectors)
    names = ", ".join(chain(*detectors.values()))
    if not can_ask():
        log.warning(
            "Not running %s from %s, so %s can't be detected. To allow this channel: "
            "conda config --append plugins.%s %s",
            *(programs, channel, names, SETTING, channel),
        )
        return False
    question = f"{channel} wants to run {programs} to detect {names}. Allow"
    return prompt(question, choices=("yes", "no"), default="no") == "yes"
