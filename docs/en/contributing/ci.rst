.. SPDX-License-Identifier: Apache-2.0

.. _contrib-ci:

CI
==

CI and local builds resolve the same machine, simulator, device, image and test
recipes. The public orchestration does not map image versions to backend names.

Workflow overview
-----------------

.. list-table::
   :header-rows: 1

   * - Workflow
     - Responsibility
   * - ``ci.yml``
     - Rust, Python, session lifecycle, workflow syntax, patch and maintainer checks.
   * - ``build.yml``
     - Dependency selection, shared build environment, simulator producer matrix and final regression gate.
   * - ``image.yml``
     - Reusable image preparation, verified runtime restoration and recipe-selected regression.

The final gate requires all selected producers and image/regression jobs to
succeed. Failed, cancelled or unexpectedly skipped required jobs cannot pass.
Documentation-only changes can skip the heavy build/regression jobs.

Fast checks
-----------

``ci.yml`` runs five jobs: ``Static Checks`` (workflow lint, checkpatch,
maintainers, ShellCheck, modprobe parameters and Packer/Ansible syntax checks
for all image recipes via ``just check-image-syntax``), one cached
``Build QEMU (x86_64)`` producer shared by ``Rust Topology and Runtime`` and
``CI helper tests``, and ``GPU Kernel Compile``. Unit tests for build entries
use disposable source/tool fixtures; they do not prove real GPU behavior.

.. code-block:: bash

   just check-all
   just test-python
   just check-rust
   just build-workloads

Run ``just build-simulator qemu`` before the image-tool tests if its local
output is missing. Real guest regression additionally requires the selected
simulator, verified image and launcher.

Selecting recipe checks
-----------------------

``scripts/ci/plan.py`` follows the Rust resolver's ``inspect`` output, simulator
recipes, device resources, declared image provisioning files and test recipes.
A changed shared input (such as ``resources/images/tasks/`` or the built-in
``resources/images/ansible/fetch-results.yml``) selects every consumer. Unclassified shared code or removed declarations
select the full gate. Manual dispatch may name one image recipe; an empty input
selects all image regression profiles.

The build matrix contains one row per required simulator with the union of its
executable targets. For example, the MI455X machine needs QEMU and rocjitsu;
it does not need gem5 or MI300X model checks. Several devices sharing a simulator
still use one producer. QEMU targets are combined across vHosts and device models.

Build caches and artifacts
--------------------------

The development environment is built or restored once and published separately.
All simulator producers, image validation/builds and regression jobs execute in
that exact ``COSIM_ENV=container`` image identity. A simulator cache key
contains its source revision, build recipe, implementation and declared extra
inputs, target set, public build command, workflow and environment identity.
Private ELF shared libraries inside the simulator build output are
automatically packaged with the runtime artifact and verified before
restoration. Runtime model changes do not rebuild the simulator. Cache reuse
preserves the original build source, run and attempt; publication records the
current run. Every payload is checked before restoration.

Image keys use the base URL/hash, provisioning playbook, explicitly declared
files and image-builder tools. Remote base cloud images are prefetched with
resumable ``curl`` and verified into ``build/cache/packer/base/`` (cached in CI
by ``base_sha256``) before Packer runs. Regression profiles and guest test
preparation are runtime inputs and do not invalidate a built image. Source
revisions and CI run numbers alone do not invalidate an otherwise matching
image. Retained images remain isolated by source repository and branch and must
pass complete bundle verification before reuse.

After upload, the published-image self-check retries a missing match every five
seconds for up to two minutes, allowing the Actions artifact list to become
visible. Input hashes and source repository/branch filters remain unchanged.
Isolation checks for other inputs or sources still perform a single lookup;
invalid metadata and API permission errors fail immediately.

Development environments, simulator runtimes and guest bundles are retained for
two days; diagnostic and regression artifacts are retained for fourteen days.

Recipe-selected regression
--------------------------

Each image job first restores the selected vHost tools, then prepares and
verifies its image inside the shared development container while device
simulator producers run in parallel. It later waits for the remaining
simulators and restores only those runtimes. A simulator already used by the
vHost is not downloaded again. The job runs shared session checks and the model
checks declared by the selected concrete device implementations. These commands
receive the resolved device JSON as ``COSIM_DEVICE_CONTEXT`` and run in the
selected development environment. Check sources are initialized when the checks
run; model checks are deduplicated by device implementation/configuration.

The waiter selects the matching producer in the same workflow run (retrying
transient GitHub API 5xx responses with backoff). It fails on producer failure
or cancellation. Failed-job reruns can reuse successful producers from an
earlier attempt: identical start/end timestamps identify the original execution
and its immutable artifact. A missing or expired artifact cannot be replaced
with an unrelated build.

``scripts/ci/run_regression.py`` runs each declared workload in a fresh session.
The guest entry must exit successfully and produce its recipe's result pattern;
the runner also verifies declared environment values and session cleanup.
A numerical test must declare a numerical result marker, not just process exit.
The image and tests stay in one job so the verified disk need not move to
another hosted runner.

Test recipe ownership
---------------------

Regression profiles live under ``tests/regressions/<name>.toml`` and declare
``machine``, optional ``overlays`` and ``suite``. Device initialization
scripts, firmware, compute ISA and shutdown mode come from the selected
device's ``device.toml`` and simulator recipe rather than the OS image. The
referenced ``tests/recipes/<suite>/recipe.toml`` declares:

- ``entry``: guest script relative to the suite directory;
- ``files``: shared destination paths mapped to workspace-relative inputs;
- ``workloads``: records with ``name``, ``source`` and ``pass_pattern``;
- optional default ``environment`` and ``unset`` values.

The HIP suite owns HIP compilation, GPU checks and the workload set. Target ISA
and compiler flags come from ``[compute]`` in ``device.toml``. Another vendor's
suite supplies its own entry, inputs and expectations without ROCm fields or
runner changes. The vHost, concrete device and simulator are selected by the
referenced machine.

.. code-block:: bash

   just test-regression artifacts/my-regression \
       build/images/ubuntu/24.04/x86_64/rocm/10.3 \
       ubuntu-mi455x

The output contains provenance, per-workload manifests/logs/verdicts, the result
matrix and an overall verdict. Session metadata includes effective model inputs.
Build fixtures and metadata checks must not be reported as successful guest GPU
regressions.
