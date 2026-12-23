# conda-virtual-package-detectors

A prototype conda plugin that finds the virtual package detectors registered by your channels and runs them before conda solves. It tests two CEP drafts with working code: the [detector protocol](https://github.com/conda/ceps/pull/191) and the [channel registration](https://github.com/conda/ceps/pull/192). The work is tracked in [conda/conda#16953](https://github.com/conda/conda/issues/16953).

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

Each registered detector goes through these steps once per command:

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 400}}}%%
flowchart TD
    start([conda is about to solve]) --> read[Read the detectors the channels register]
    read --> overridden{{All its names overridden?}}
    overridden -- yes --> overrides[Apply the overrides]
    overridden -- no --> platform{{Solving for this platform?}}
    platform -- no --> absent[Warn, its names are absent]
    platform -- yes --> allowed{{Channel allowed, or you say yes?}}
    allowed -- no --> absent
    allowed -- yes --> saved{{Saved result still valid?}}
    saved -- yes --> overrides
    saved -- no --> run[Resolve, install and run it]
    run -- fails --> absent
    run -- works --> save[Save the result if it sets ttl_seconds]
    save --> overrides
    absent --> overrides
    overrides --> solve([conda solves with the virtual packages])
```

Everything up to the overrides happens in conda's pre-solve hook. The virtual package hook then hands the results to the solver. `conda info` and `conda doctor` never start a solve, so they don't run detectors and don't show the results.

If a channel's registrations are invalid, all of them are ignored with a warning. Overrides come from `CONDA_OVERRIDE_*` or `override_virtual_packages` in `.condarc`.

A saved result is valid until its `ttl_seconds` are up or something in `watch_paths` or `watch_env` changes. Without `ttl_seconds` the detector runs for every command that solves.

Detectors and their results are kept in conda's user cache directory, under `virtual-package-detectors`. A dry run can install one there for a channel you've allowed. To make every detector run again, delete that folder: `~/Library/Caches/conda/virtual-package-detectors` on macOS, `~/.cache/conda/virtual-package-detectors` on Linux.

The plugin only uses conda's own code to resolve and install detectors, which shows what the drafts would cost conda. py-rattler already implements them, but would have to run in a separate process that also needs the user's consent, channel settings and credentials.

## Differences from the drafts

- Channels need an opt-in. The draft treats a configured channel as consent.
- If an installed package needs a name that only a detector provides, the plugin also uses the detectors of the channel it came from. The draft only covers the channels of the current command, so after `conda install -c my-channel app`, the rattler and classic solvers could refuse any later command without `-c my-channel`. Private channels still need their credentials configured.
- A detector can't replace a name that conda or another plugin provides. conda stops with "Conflicting plugins found" when two plugins report the same name, even if one of them reports it as absent.
- Activation sets the environment variables and `PATH`, but doesn't run activation scripts.
- A detector fails if one of its packages has a link script, because conda can't skip those.
- Packages of a detector don't get their menu shortcuts, because conda creates those outside the environment.
- Overrides set the version only. `=build` isn't supported.
- A saved result is reused without resolving the detector again, so a new version of a detector has to wait until the result expires, after 30 days at most. The draft wants it resolved before every reuse, which would add about 10 ms on conda-forge.
- A result without `ttl_seconds` isn't reused. The draft suggests one hour.
- Results are saved per machine, because clusters often share home directories between hosts with different hardware. The draft's cache key doesn't include the machine.
- Dependencies come from the registering channel only, because conda doesn't support CEP 42 yet.

## Not implemented

- noticing a reboot, so `"REBOOT"` means one hour, the draft's fallback
- a command to clear saved results
- checking whether a solve needs a detector, so all allowed ones are used
- the environment digest format from the draft
- stopping a detector as soon as it has written 1 MiB, or stopping its child processes
- cleaning up old detector environments
- Windows

## What this showed about conda

- The pre-solve hook gets the specs, but not the channels or the target environment. The plugin takes the channels from conda's settings, specs like `my-channel::app` and installed packages, so it gets them wrong for tools that pass their own channels to the solver.
- Registrations shouldn't cost a full parse of `repodata.json`. For conda-forge that took about 1.5 seconds, longer than a whole dry run, so the plugin reads them from the shard index. Channels without one, like `defaults`, have them in `info` at the start of `repodata.json`, and the plugin parses only that part. For `defaults` that takes about 25 ms instead of 325 ms.
- The rattler and libmamba solvers look for a newer conda as part of every solve. With rattler on conda-forge that takes about 0.15 of 0.91 seconds, because it loads the records of everything conda depends on. The plugin turns this off when it resolves a detector, which cut the cost of a conda-forge detector from about 120 to 30 ms.
- conda has no public way to read the shard index's `info`, or to install an environment during a dry run. The plugin uses private APIs for both and can break with any conda release.
- For a name with `-` or `.`, the draft and conda disagree about the override variable. The draft maps `__my-mpi` to `CONDA_OVERRIDE_MY_MPI`, while conda looks for `CONDA_OVERRIDE_MY-MPI`, which shells can't export. The plugin follows the draft.
- If an installed package needs a name whose detector now fails, the rattler and classic solvers refuse to install anything else in that environment. libmamba installs it without mentioning the unmet dependency.

## What it costs

Medians of 10 dry runs on an Apple M5 with conda 26.11.0, the rattler solver and warm caches. Every run is a new process. Differences below 10 ms are within the noise.

| | Without the plugin | With it |
|---|---|---|
| conda-forge, no detectors | 0.88 s | 0.89 s |
| `defaults`, no detectors | 0.96 s | 0.98 s |
| tiny local channel, one detector | 0.73 s | 0.74 s |
| conda-forge, one detector | 0.91 s | 0.94 s |
| conda-forge, one detector with a saved result | 0.91 s | 0.93 s |

Importing the plugin adds about 0.2 ms to every conda command. conda-forge has no detectors yet, so `zlib` was installed in place of one and its report was made up. The last two rows therefore leave out the time a detector itself takes, and `pixi run bench` doesn't measure them.

The first dry run with the local detector also installs it and took 0.83 s. Through py-rattler in its own process, that detector took 0.21 s the first time and 0.15 s after that.
