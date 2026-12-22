# conda-virtual-package-detectors: prototype design

## Why

conda/conda#16953 asks for a prototype that shows what the detector drafts (conda/ceps#191 and #192) would cost conda before anyone votes on them. It follows the drafts as written wherever conda allows it, so that disagreements about them can be tested.

## Approaches

1. Pure Python on conda's own API. conda resolves and installs the detector, the plugin runs it. More protocol code, but it shows the real cost for conda. Picked.
2. py-rattler in a separate process. Less protocol code, but consent, channel settings and credentials have to cross the process boundary.

## What happens during a solve

1. conda calls the pre-solve hook. The plugin reads `virtual_package_detectors` for each configured channel, from the shard index if there is one and from `repodata.json` otherwise.
2. It validates the registrations by the rules in #192. It also rejects a registration, with a warning, if conda or an installed plugin already has one of its names.
3. A detector is skipped if all its names have an override.
4. For the rest it asks once per channel, and the default is no. A yes counts for this command. A conda setting lists channels that are always allowed.
5. With `--yes`, `--json`, `--dry-run` or no terminal it can't ask, so it skips channels that aren't in the setting and says so.
6. conda's configured solver resolves the detector from the registering channel. The environment lives in conda's cache directory, is reused only if the resolved packages are the same, and isn't listed by `conda env list`.
7. The plugin runs the detector with a 30 second limit and checks the JSON report.
8. The virtual package hook returns the results. The plugin applies `CONDA_OVERRIDE_*` and `.condarc` overrides, because conda keeps the detected build string and doesn't map `-` and `.` to `_`.

Any failure prints a warning with the detector's name, leaves its names absent and lets the solve go on.

A dry run can install a detector into the cache for an allowed channel. It never touches the target environment.

## Where it differs from the drafts

- Channels need an opt-in.
- Names conda already has can't be replaced, because conda stops with "Conflicting plugins found".
- Activation sets the variables and `PATH`, but doesn't run activation scripts.
- A detector whose packages contain link scripts fails, because conda has no switch to skip them.
- There is no check whether the solve needs a detector. Every allowed one is used.
- A saved result is reused without resolving the detector again.
- Dependencies come from the registering channel only, because conda has no CEP 42 support.
- No Windows and no solves for another platform.

## Files

- `plugin.py` has the hooks and imports nothing heavy
- `detect.py` ties a run together: which detectors, consent, overrides, results
- `registrations.py` reads and validates what a channel registers
- `environment.py` installs and runs a detector
- `report.py` checks what it reports
- `reuse.py` saves a report and decides whether it's still valid
- one test file, one benchmark script and a README listing the differences above

## Tests

They run against a small local channel with a shell script as detector:

- a dry run shows a package that needs the detected virtual package
- override set and unset
- failing detector: crash, timeout and bad report
- no consent: `--yes` and `--json` don't run anything
- a name conda already has
- `conda info` doesn't run detectors

The dry run test uses rattler, libmamba and classic.

## Measurements

- conda startup with and without the plugin
- a solve on conda-forge, which has no detectors, with and without the plugin
- a solve with one detector, first run and later runs
- the same detector through py-rattler in a separate script

## Left to the builder

Names of settings and functions, wording of messages, and the cache folder layout.
