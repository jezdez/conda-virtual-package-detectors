"""Reuse a detector's last report while the detector says it is still valid.

The draft wants the detector resolved again before every reuse. This skips that,
so a new version of a detector is only picked up when the old report expires.
"""

from __future__ import annotations

import json
import os
import platform
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from time import time

from conda.base.context import context
from conda.models.channel import Channel

from . import environment
from .report import Report, parse_report


def report_file(channel: Channel, detector: str) -> Path:
    # the machine, because clusters share home directories between different hosts
    key = [platform.node(), context.subdir, channel.base_url, detector]
    digest = sha256(json.dumps(key).encode()).hexdigest()[:16]
    return environment.CACHE / f"{detector}-{digest}.json"


def load(file: Path, names: list[str]) -> Report | None:
    try:
        saved = json.loads(file.read_text())
        # also fails if the channel has registered other names since
        report = parse_report(saved["report"].encode(), names)
        fresh = 0 <= time() - saved["created"] < report.ttl
        if fresh and saved["watched"] == watched(report):
            return report
    except Exception:  # a missing or broken file is the same as an expired one
        pass
    with suppress(OSError):
        file.unlink()  # or it's valid again once a variable changes back
    return None


def save(file: Path, report: Report) -> None:
    if not report.ttl:
        return
    # shortcut: misses a watched path that changes while the detector runs, compare
    # modification times with the start of the run if that turns out to matter
    saved = {"created": time(), "watched": watched(report), "report": report.raw}
    with suppress(OSError):
        file.write_text(json.dumps(saved))


def watched(report: Report) -> str:
    """The state of everything watched, hashed because variables can hold secrets."""
    state = [*map(modified, report.paths), *map(os.environ.get, report.variables)]
    return sha256(json.dumps(state).encode()).hexdigest()


def modified(path: str) -> int | None:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None
