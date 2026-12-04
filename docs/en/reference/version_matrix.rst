.. SPDX-License-Identifier: Apache-2.0

.. _ref-version-matrix:

Version and provenance sources
==============================

Versions are owned by source gitlinks and resource recipes. This page points
to those authorities rather than maintaining another set of revision numbers.

Component versions
------------------

.. list-table::
   :header-rows: 1

   * - Component
     - Canonical source
     - Inspect
   * - Source submodules
     - Top-level gitlinks; URLs in ``.gitmodules``
     - ``git submodule status`` and ``git ls-tree HEAD third_party/``
   * - Simulator builds
     - ``resources/simulators/<name>/recipe.toml`` and its build entry
     - ``just run-simulator-recipe <name>``
   * - Development environment
     - ``scripts/host/Dockerfile.dev`` and ``dev-image``
     - Environment artifact ``manifest.json`` and exact Docker image ID
   * - Rust
     - Workspace ``rust-version`` and development Dockerfile
     - ``rustc --version`` in the selected build environment
   * - Host dependencies
     - :doc:`../getting_started/requirements`
     - Check tools in the environment used for the build

Images and outputs
------------------

The machine selects its guest image and device implementations. Image versions
and package pins live in ``resources/images/recipes/<id>/``; device identity and
model data live in ``resources/devices/``. ``build/images/<id>/manifest.json``
records the actual exported files, image format, resolved versions and hashes.
A recipe may export a separate kernel or boot the kernel in its disk.

.. code-block:: bash

   just image list
   just image inspect ubuntu/24.04/x86_64/rocm/10.3
   just run-cli inspect resources/machines/ubuntu-mi455x.yaml

Simulator outputs follow ``build.output`` or the default
``build/<simulator>/<host_arch>/<config>/``. The QEMU recipe uses ``build/qemu/``
for all selected executable targets and its image tools.

Provenance and verification
---------------------------

A simulator artifact records its source, build key, environment identity,
selected targets and payload checksums. Reuse retains the original build run
and source while recording the current publication. Runtime model inputs do
not invalidate compilation; they are recorded with regression/session evidence.

Image reuse checks the base image, declared provisioning inputs and tools.
Guest tests have separate source/configuration provenance and verdicts.
Build success, image integrity and guest workload correctness are distinct
checks; see :ref:`contrib-ci`.
