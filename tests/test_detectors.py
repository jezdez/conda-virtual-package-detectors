from __future__ import annotations

import json
from typing import TYPE_CHECKING

import msgpack
import pytest
from conda.base.context import context, reset_context
from conda.core.prefix_data import PrefixData
from conda.models.channel import Channel
from conda.models.match_spec import MatchSpec
from conftest import GOOD

from conda_virtual_package_detectors import (
    detect,
    environment,
    registrations,
    report,
)

if TYPE_CHECKING:
    pass


@pytest.mark.parametrize(
    ("solver", "module"),
    [
        ("rattler", "conda_rattler_solver"),
        ("libmamba", "conda_libmamba_solver"),
        ("classic", "conda_pycosat_solver"),
    ],
)
def test_detected_package_reaches_the_solver(channel, allow, plan, solver, module):
    channel.add("mpi-detect", GOOD)
    solved, out, _ = plan("app", "--solver", solver)
    assert solved
    assert "app" in out
    assert channel.run_count == 1
    used = context.plugin_manager.get_cached_solver_backend()
    assert module in {parent.__module__.split(".")[0] for parent in used.__mro__}


@pytest.mark.parametrize(
    ("solver", "backend"),
    [
        ("rattler", "conda_rattler_solver.solver.RattlerSolver"),
        ("libmamba", "conda_libmamba_solver.solver.LibMambaSolver"),
    ],
)
def test_only_the_users_solve_checks_for_a_newer_conda(
    channel, allow, plan, mocker, solver, backend
):
    channel.add("mpi-detect", GOOD)
    checks = []
    mocker.patch(
        f"{backend}._notify_conda_outdated",
        side_effect=lambda *_: checks.append(context.notify_outdated_conda),
    )
    assert plan("app", "--solver", solver)[0]
    assert checks[0] is False
    assert checks[-1] is True


def test_channel_named_in_a_spec(channel, plain, allow, conda_cli, tmp_path):
    channel.add("mpi-detect", GOOD)
    reset_context()
    _, _, error = conda_cli(
        *("create", "--dry-run", "--prefix", tmp_path / "env"),
        *("--override-channels", "--channel", plain.url, f"{channel.url}::app"),
        raises=Exception,
    )
    assert error.type.__name__ == "DryRunExit"
    assert channel.run_count == 1


def test_configured_channel_keeps_its_token(channel, mocker):
    read = mocker.patch.object(detect, "read_detectors", return_value={})
    reset_context()
    configured = ("https://example.com/t/tk-1/private",)
    mocker.patch.object(type(context), "channels", configured)
    detect.run_detectors([MatchSpec("https://example.com/private::app")])
    urls = [call.args[0] for call in read.call_args_list]
    assert urls
    assert all(url.startswith(configured) for url in urls)


@pytest.mark.parametrize(
    ("solver", "command"),
    [
        ("rattler", ("install", "tool")),
        ("rattler", ("update", "--all")),
        ("classic", ("remove", "other")),
        ("libmamba", ("install", "tool")),
    ],
)
def test_later_command_without_the_channel(
    channel, plain, allow, conda_cli, tmp_path, solver, command
):
    channel.add("mpi-detect", GOOD)
    for (action, *specs), url in (
        (("create", "app", "other"), channel.url),
        (command, plain.url),
    ):
        # the next conda run is a new process
        reset_context()
        context.plugin_manager.get_cached_solver_backend.cache_clear()
        detect.detect.cache_clear()
        PrefixData._cache_.clear()
        _, _, code = conda_cli(
            *(action, "--yes", "--prefix", tmp_path / "env", "--solver", solver),
            *("--override-channels", "--channel", url, *specs),
        )
        assert code == 0
    assert channel.run_count == 2


def test_installed_packages_that_need_no_detector(
    channel, plain, conda_cli, tmp_path, mocker
):
    channel.add("app", depends=["__unix"])
    for action, url, spec in (
        ("create", channel.url, "app"),
        ("install", plain.url, "tool"),
    ):
        read = mocker.patch.object(detect, "read_detectors", return_value={})
        reset_context()
        detect.detect.cache_clear()
        PrefixData._cache_.clear()
        conda_cli(
            *(action, "--yes", "--prefix", tmp_path / "env"),
            *("--override-channels", "--channel", url, spec),
        )
    urls = [call.args[0] for call in read.call_args_list]
    assert urls
    assert all(url.startswith(plain.url) for url in urls)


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


@pytest.mark.parametrize(
    "repodata",
    [
        '{"info": {"virtual_package_detectors": {"d": ["__a"]}}, "packages": unparsed',
        '{"packages": {}, "info": {"virtual_package_detectors": {"d": ["__a"]}}}',
    ],
    ids=["info-first", "info-last"],
)
def test_reads_only_info_from_repodata(channel, repodata):
    (channel.path / "noarch" / "repodata.json").write_text(repodata)
    reset_context()
    assert registrations.read_detectors(f"{channel.url}/noarch") == {"d": ["__a"]}


def test_offline_without_a_cache(channel, monkeypatch):
    monkeypatch.setenv("CONDA_OFFLINE", "1")
    reset_context()
    assert registrations.read_detectors("https://example.com/channel/noarch") == {}


def test_missing_detector_package_warns(channel, allow, plan):
    solved, _, err = plan("other")
    assert solved
    assert "mpi-detect" in err


@pytest.mark.parametrize(
    "script",
    [
        "bin/.mpi-detect-post-link.sh",
        "bin/.another-package-pre-link.sh",
        "python-scripts/.mpi-detect-post-link.sh",
    ],
)
def test_link_scripts_fail_the_detector(channel, allow, plan, script):
    channel.add("mpi-detect", GOOD, extra=script)
    solved, _, err = plan("other")
    assert solved
    assert "link script" in err
    assert channel.run_count == 0


def test_detectors_get_no_shortcuts(channel, allow, plan, mocker):
    make_menu = mocker.patch("conda.core.path_actions.make_menu")
    channel.add("mpi-detect", GOOD, extra="Menu/mpi-detect.json")
    assert plan()[0]
    assert channel.run_count == 1
    assert not make_menu.called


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
    parsed = report.parse_report(json.dumps(good).encode(), ["__a", "__b", "__c"])
    assert parsed.packages == {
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


@pytest.mark.parametrize(
    "cache",
    [
        {"ttl_seconds": -1},
        {"ttl_seconds": 1.5},
        {"ttl_seconds": True},
        {"ttl_seconds": "1h"},
        {"watch_paths": ["driver"]},
        {"watch_paths": "/driver"},
        {"watch_env": [1]},
        {"watch_env": ["A"] * 33},
        {"watch_paths": ["/" + "é" * 2048]},
    ],
)
def test_bad_cache_fields(cache):
    text = json.dumps({"version": 1, "virtual_packages": {"__a": None}, "cache": cache})
    with pytest.raises(ValueError, match=next(iter(cache))):
        report.parse_report(text.encode(), ["__a"])


def test_largest_watch_list():
    cache = {"watch_env": ["é" * 2048] * 32}
    text = json.dumps({"version": 1, "virtual_packages": {"__a": None}, "cache": cache})
    assert len(report.parse_report(text.encode(), ["__a"]).variables) == 32
