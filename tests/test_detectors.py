from __future__ import annotations

import hashlib
import io
import json
import tarfile
from typing import TYPE_CHECKING

import msgpack
import pytest
from conda.base.context import context, reset_context
from conda.core.prefix_data import PrefixData
from conda.core.subdir_data import SubdirData
from conda.models.channel import Channel

from conda_virtual_package_detectors import (
    detect,
    environment,
    registrations,
    report,
)

if TYPE_CHECKING:
    from pathlib import Path

pytest_plugins = ["conda.testing.fixtures"]

REPORT = '{"version": 1, "virtual_packages": {"__my_mpi": {"version": "5.0"}}}'
GOOD = f"echo '{REPORT}'"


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
def allow(channel, tmp_path):
    (tmp_path / "condarc").write_text(
        f"plugins:\n  virtual_package_detector_channels: ['{channel.url}']\n"
    )


@pytest.fixture
def plan(channel, conda_cli, tmp_path):
    """Dry-run an environment with `app`. Returns whether it solved, and stderr."""

    def _plan(package="app", *args):
        reset_context()
        out, err, error = conda_cli(
            *("create", "--dry-run", "--prefix", tmp_path / "env"),
            *("--override-channels", "--channel", channel.url, *args, package),
            raises=Exception,
        )
        return error.type.__name__ == "DryRunExit", out, err

    return _plan


@pytest.mark.parametrize("solver", ["rattler", "libmamba", "classic"])
def test_detected_package_reaches_the_solver(channel, allow, plan, solver):
    channel.add("mpi-detect", GOOD)
    solved, out, _ = plan("app", "--solver", solver)
    assert solved
    assert "app" in out
    assert channel.run_count == 1


def test_json_output_stays_valid(channel, allow, conda_cli, tmp_path):
    channel.add("mpi-detect", GOOD)
    reset_context()
    out, _, _ = conda_cli(
        *("create", "--yes", "--json", "--prefix", tmp_path / "env"),
        *("--override-channels", "--channel", channel.url, "app"),
    )
    assert json.loads(out)["success"]
    assert channel.run_count == 1


def test_dry_run_does_not_ask_or_run(channel, plan, mocker):
    channel.add("mpi-detect", GOOD)
    mocker.patch("sys.stdin.isatty", return_value=True)
    prompt = mocker.patch.object(detect, "prompt", return_value="yes")
    solved, _, err = plan()
    assert not solved
    assert "virtual_package_detector_channels" in err
    assert not prompt.called
    assert channel.run_count == 0


@pytest.mark.parametrize("flag", ["--yes", "--json"])
def test_yes_and_json_are_not_consent(channel, conda_cli, tmp_path, mocker, flag):
    channel.add("mpi-detect", GOOD)
    mocker.patch("sys.stdin.isatty", return_value=True)
    prompt = mocker.patch.object(detect, "prompt", return_value="yes")
    reset_context()
    conda_cli(
        *("create", "--prefix", tmp_path / "env", "--yes", flag),
        *("--override-channels", "--channel", channel.url, "other"),
    )
    assert not prompt.called
    assert channel.run_count == 0


@pytest.mark.parametrize(("answer", "runs"), [("yes", 1), ("no", 0)])
def test_asks_once_per_channel(channel, conda_cli, tmp_path, mocker, answer, runs):
    channel.registrations = {"mpi-detect": ["__my_mpi"], "gpu-detect": ["__my_gpu"]}
    channel.add("mpi-detect", GOOD)
    channel.add("gpu-detect", GOOD.replace("__my_mpi", "__my_gpu"))
    mocker.patch.object(detect, "can_ask", return_value=True)
    prompt = mocker.patch.object(detect, "prompt", return_value=answer)
    mocker.patch("conda.cli.install.confirm_yn")
    reset_context()
    conda_cli(
        *("create", "--prefix", tmp_path / "env"),
        *("--override-channels", "--channel", channel.url, "other"),
    )
    assert prompt.call_count == 1
    assert prompt.call_args.kwargs["default"] == "no"
    assert channel.run_count == 2 * runs


@pytest.mark.parametrize(
    ("value", "solves"), [("5.1", True), ("4", False), ("", False)]
)
def test_override_wins_and_skips_the_detector(
    channel, allow, plan, monkeypatch, value, solves
):
    channel.add("mpi-detect", GOOD)
    monkeypatch.setenv("CONDA_OVERRIDE_MY_MPI", value)
    assert plan()[0] is solves
    assert channel.run_count == 0


def test_several_solves_ask_and_run_once(channel, mocker):
    channel.add("mpi-detect", GOOD)
    mocker.patch.object(detect, "can_ask", return_value=True)
    prompt = mocker.patch.object(detect, "prompt", return_value="yes")
    reset_context()
    mocker.patch.object(type(context), "channels", (channel.url,))
    detect.run_detectors()
    detect.run_detectors()
    assert detect.results == {"__my_mpi": ("5.0", "0")}
    assert prompt.call_count == 1
    assert channel.run_count == 1


def test_override_works_without_consent(channel, plan, monkeypatch):
    monkeypatch.setenv("CONDA_OVERRIDE_MY_MPI", "5.1")
    assert plan()[0]


def test_override_from_condarc(channel, allow, plan, tmp_path):
    with (tmp_path / "condarc").open("a") as condarc:
        condarc.write("override_virtual_packages:\n  my_mpi: '5.1'\n")
    assert plan()[0]
    assert channel.run_count == 0


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("exit 3", "exit status 3"),
        ("exec sleep 5", "timed out"),
        ("echo nonsense", "JSON"),
        (GOOD.replace("__my_mpi", "__other"), "__other"),
        ("", "mpi-detect"),
    ],
    ids=["crash", "timeout", "not-json", "wrong-name", "no-executable"],
)
def test_failure_warns_and_the_solve_goes_on(
    channel, allow, plan, monkeypatch, script, message
):
    monkeypatch.setattr(environment, "TIMEOUT", 1)
    channel.add("mpi-detect", script and f"echo hint >&2; {script}")
    solved, _, err = plan("other")
    assert solved
    assert message in err
    assert not script or "hint" in err
    assert not plan("app")[0]


def test_unexpected_error_does_not_stop_the_solve(channel, allow, plan, mocker):
    mocker.patch.object(detect, "install", side_effect=KeyError("surprise"))
    solved, _, err = plan("other")
    assert solved
    assert "surprise" in err


@pytest.mark.parametrize("flag", ["--only-deps", "--no-deps"])
def test_flags_for_the_plan_do_not_reach_the_detector(channel, allow, plan, flag):
    channel.add("mpi-detect", GOOD, depends=["other"])
    plan("app", flag)
    assert channel.run_count == 1
    assert list(environment.CACHE.glob("mpi-detect-*/conda-meta/other-*.json"))


def test_other_platform_uses_overrides_only(channel, allow, plan, monkeypatch):
    channel.add("mpi-detect", GOOD)
    solved, _, err = plan("app", "--platform", "win-64")
    assert not solved
    assert "CONDA_OVERRIDE_MY_MPI" in err
    detect.detect.cache_clear()
    monkeypatch.setenv("CONDA_OVERRIDE_MY_MPI", "5.1")
    assert plan("app", "--platform", "win-64")[0]
    assert channel.run_count == 0


def test_detector_sees_the_active_environment(channel, allow, plan, monkeypatch):
    active = channel.path / "active"
    (active / "bin").mkdir(parents=True)
    (active / "bin" / "active-tool").write_text("#!/bin/sh\n")
    (active / "bin" / "active-tool").chmod(0o755)
    monkeypatch.setenv("CONDA_PREFIX", str(active))
    monkeypatch.setenv("CONDA_SHLVL", "1")
    monkeypatch.setenv("PATH", f"{active}/bin", prepend=":")
    channel.add("mpi-detect", f"active-tool || exit 1\n{GOOD}")
    assert plan()[0]


def test_allowing_defaults_allows_its_channels(channel, tmp_path):
    (tmp_path / "condarc").write_text(
        "plugins:\n  virtual_package_detector_channels: [defaults]\n"
        "default_channels: ['https://repo.anaconda.com/pkgs/main']\n"
    )
    reset_context()
    main = Channel("https://repo.anaconda.com/pkgs/main")
    assert detect.allowed(main, {"d": ["__a"]})
    assert not detect.allowed(Channel("bioconda"), {"d": ["__a"]})


def test_closed_stdin(channel, monkeypatch):
    monkeypatch.setattr("sys.stdin", None)
    assert not detect.can_ask()


def test_reads_the_shard_index_first(channel):
    zstd = pytest.importorskip("compression.zstd")  # Python 3.14+
    channel.registrations = None
    channel.write()
    info = {"base_url": "", "shards_base_url": "", "subdir": "noarch"}
    info["virtual_package_detectors"] = {"from-shards": ["__a"]}
    index = msgpack.packb({"version": 1, "info": info, "shards": {}})
    shards = channel.path / "noarch" / "repodata_shards.msgpack.zst"
    shards.write_bytes(zstd.compress(index))
    reset_context()
    found = registrations.read_detectors(f"{channel.url}/noarch")
    assert found == {"from-shards": ["__a"]}


def test_missing_detector_package_warns(channel, allow, plan):
    solved, _, err = plan("other")
    assert solved
    assert "mpi-detect" in err


@pytest.mark.parametrize(
    "script", ["bin/.mpi-detect-post-link.sh", "bin/.another-package-pre-link.sh"]
)
def test_link_scripts_fail_the_detector(channel, allow, plan, script):
    channel.add("mpi-detect", GOOD, extra=script)
    solved, _, err = plan("other")
    assert solved
    assert "link script" in err
    assert channel.run_count == 0


def test_unfinished_environment_is_replaced(channel, allow, plan):
    channel.add("mpi-detect", GOOD)
    assert plan()[0]
    (prefix,) = (path for path in environment.CACHE.iterdir() if path.is_dir())
    (prefix / "bin" / "mpi-detect").unlink()
    (prefix / environment.COMPLETE).unlink()
    detect.detect.cache_clear()
    PrefixData._cache_.clear()  # the next conda run is a new process
    assert plan()[0]


def test_names_conda_has_are_rejected(channel, allow, plan):
    channel.registrations = {"mpi-detect": ["__my_mpi", "__cuda"]}
    channel.add("mpi-detect", GOOD)
    solved, _, err = plan("other")
    assert solved
    assert "__cuda" in err
    assert channel.run_count == 0


def test_info_does_not_run_detectors(channel, allow, conda_cli, tmp_path):
    channel.add("mpi-detect", GOOD)
    with (tmp_path / "condarc").open("a") as condarc:
        condarc.write(f"channels: ['{channel.url}']\n")
    reset_context()
    out, _, _ = conda_cli("info", "--json")
    assert channel.url in out
    assert "my_mpi" not in out
    assert channel.run_count == 0


@pytest.mark.parametrize(
    "tables",
    [
        [None],
        [{"d": "__a"}],
        [{"d": [1]}],
        [{"d": []}],
        [{"d": [f"__a{i}" for i in range(17)]}],
        [{"__d": ["__a"]}],
        [{"d": ["__a"]}, {"d": ["__b"]}],
        [{"d": ["__a"], "e": ["__A"]}],
        [{"d": ["__a-b", "__a_b"]}],
        [{f"d{i}": [f"__a{i}"] for i in range(65)}],
    ],
)
def test_bad_registrations(tables):
    with pytest.raises(ValueError, match=r"\w"):
        registrations.parse_registrations(tables)


def test_good_registrations():
    tables = [
        {"D": ["__A", "not-virtual"]},
        {"d": ["__a", "not-virtual"], "e": ["bad"]},
    ]
    assert registrations.parse_registrations(tables) == {"d": ["__a"]}


def test_names_follow_the_draft():
    good = ["__a", "__my-mpi", "__conda_forge_openmpi", "__" + "a" * 62]
    bad = ["__a..b", "__c--d", "__", "__a/b", "__" + "a" * 63]
    parsed = registrations.parse_registrations([{"d": good + bad}])
    assert parsed == {"d": good}


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '{"virtual_packages": {"__a": null}}',
        '{"version": 2, "virtual_packages": {"__a": null}}',
        '{"version": true, "virtual_packages": {"__a": null}}',
        '{"version": 1, "virtual_packages": {}}',
        '{"version": 1, "virtual_packages": {"__a": null, "__b": null}}',
        '{"version": 1, "virtual_packages": {"__a": "1"}}',
        '{"version": 1, "virtual_packages": {"__a": {}}}',
        '{"version": 1, "virtual_packages": {"__a": {"version": "not a version"}}}',
        '{"version": 1, "virtual_packages": {"__a": {"version": "1.*"}}}',
        '{"version": 1, "virtual_packages": {"__a": {"version": "5.0-1"}}}',
        r'{"version": 1, "virtual_packages": {"__a": {"version": "5.0\n"}}}',
        '{"version": 1, "virtual_packages": '
        '{"__a": {"version": "1", "build_string": "a b"}}}',
        '{"version": 1, "virtual_packages": {"__a": null}, "cache": []}',
        '{"version": 1, "virtual_packages": {"__a": null}} trailing',
        "\xff",
    ],
)
def test_bad_reports(text):
    with pytest.raises(ValueError, match=r"\w"):
        report.parse_report(text.encode("latin-1"), ["__a"])


def test_good_report():
    good = {
        "version": 1,
        "new": 1,
        "virtual_packages": {
            "__A": {"version": "1.2", "new": 1},
            "__b": {"version": "3", "build_string": "x_1"},
            "__c": None,
        },
    }
    assert report.parse_report(json.dumps(good).encode(), ["__a", "__b", "__c"]) == {
        "__a": ("1.2", "0"),
        "__b": ("3", "x_1"),
        "__c": None,
    }


def test_dash_in_a_name(monkeypatch):
    detect.results.update({"__my-mpi": None})
    monkeypatch.setenv("CONDA_OVERRIDE_MY_MPI", "7")
    (package,) = detect.virtual_packages()
    assert str(package.to_virtual_package().version) == "7"
    detect.results.clear()
