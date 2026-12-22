# conda-virtual-package-detectors

A prototype conda plugin that runs the virtual package detectors a channel registers, before conda solves. It exists to test two CEP drafts with working code: the [detector protocol](https://github.com/conda/ceps/pull/191) and the [channel registration](https://github.com/conda/ceps/pull/192). The work is tracked in [conda/conda#16953](https://github.com/conda/conda/issues/16953).

Don't use it for real work. It runs code from channels, and the drafts can still change.

## Try it

You need [pixi](https://pixi.sh) on Linux or macOS. So far it has only been tested on macOS.

```bash
pixi run test
```

```bash
pixi run bench
```

When a channel registers a detector, conda asks before it solves:

```
$ conda install -c my-channel app
https://example.com/my-channel wants to run mpi-detect to detect __my_mpi. Allow (y/[n])?
```

A yes counts for that command. To always allow a channel:

```bash
conda config --append plugins.virtual_package_detector_channels https://example.com/my-channel
```

With `--yes`, `--json`, `--dry-run` or no terminal, conda can't ask. It then skips the detectors of channels you haven't allowed and prints a warning. To switch the plugin off for one command, use `conda --disable-plugins conda-virtual-package-detectors`.

## How it works

The pre-solve hook reads the registrations of all configured channels, asks, installs each detector with conda's own solver and runs it. The virtual package hook then returns the results to the solver. `conda info` and `conda doctor` never start a solve, so they don't run detectors and don't show the results.

Overrides from `CONDA_OVERRIDE_*` and `.condarc` win. If all names of a detector are overridden, it doesn't run. If a detector fails, you get a warning, its names are absent and the solve goes on.

A detector that sets `ttl_seconds` in its report runs once, and the result is reused until that time is up or something in `watch_paths` or `watch_env` changes. Without `ttl_seconds` it runs on every solve. A reused result still needs your permission for the channel.

Detectors and their results are kept in conda's user cache directory, under `virtual-package-detectors`. A dry run can install one there for a channel you've allowed. To make every detector run again, delete that folder: `~/Library/Caches/conda/virtual-package-detectors` on macOS, `~/.cache/conda/virtual-package-detectors` on Linux.

The [design](docs/design.md) has the approach and the alternative that was considered.

## Differences from the drafts

- Channels need an opt-in. The draft treats a configured channel as consent.
- A detector can't replace a name that conda or another plugin provides. conda stops with "Conflicting plugins found" when two plugins report the same name, even if one of them reports it as absent.
- Activation sets the environment variables and `PATH`, but doesn't run activation scripts.
- A detector fails if one of its packages has a link script, because conda can't skip those.
- Overrides set the version only. `=build` isn't supported.
- A result is reused without resolving the detector again. The draft wants it resolved before every reuse, and that second solve is most of what a detector costs. The downside is that a new version of a detector is only picked up when the old result expires, after 30 days at most.
- A result without `ttl_seconds` isn't reused. The draft suggests one hour.
- Results are saved per machine, because clusters often share home directories between hosts with different hardware. The draft's cache key doesn't include the machine.
- Dependencies come from the registering channel only, because conda doesn't support CEP 42 yet.

## Not implemented

- noticing a reboot, so `"REBOOT"` means one hour, the draft's fallback
- a command to clear saved results
- checking whether a solve needs a detector, so every allowed one counts for every solve
- running detectors when solving for another platform. Overrides still work there.
- the environment digest format from the draft
- stopping a detector as soon as it has written 1 MiB, or stopping its child processes
- cleaning up old detector environments
- Windows

## What this showed about conda

- The pre-solve hook gets the specs, but not the channels or the target environment. The plugin reads the channels from conda's settings, which is wrong for tools that pass their own channels to the solver.
- Registrations have to come from the shard index. Parsing conda-forge's full `repodata.json` files took about 1.5 seconds, longer than a whole dry run.
- conda has no public way to read the shard index's `info`, or to install an environment during a dry run. The plugin uses private APIs for both and can break with any conda release.
- For a name with `-` or `.`, the draft and conda disagree about the override variable. The draft maps `__my-mpi` to `CONDA_OVERRIDE_MY_MPI`, while conda looks for `CONDA_OVERRIDE_MY-MPI`. The plugin follows the draft.
- A failed detector makes its names absent. If an installed package needs one of them, the rattler and classic solvers then refuse to install anything else in that environment. libmamba goes on without a warning and leaves the dependency unmet.

## What it costs

Medians on an Apple M5 with conda 26.11.0, the rattler solver and warm caches. Every sample is a new process.

| | Without the plugin | With it |
|---|---|---|
| Dry run on conda-forge, which registers no detectors | 0.94 s | 0.96 s |
| Dry run with a detector from a tiny local channel | 0.77 s | 0.79 s |
| Dry run with a detector from conda-forge | 0.93 s | 1.07 s |

Importing the plugin adds about 0.3 ms to every conda command. The conda-forge detector costs more because it's resolved again before every run. These detectors don't set `ttl_seconds`. Timings for a reused result are still to come. conda-forge has no detectors yet, so `zlib` stood in for one. That row isn't part of `pixi run bench`.

The plugin shouldn't import py-rattler, so it was timed in a separate process with the same tiny detector. That took 0.20 s the first time and 0.15 s after that, on top of the solve. The pure Python plugin adds about 0.02 s for the same detector.
