.. SPDX-License-Identifier: Apache-2.0

.. _launcher-rust-workspace:

Rust workspace
===============

This page describes the crate split, module responsibilities, public interfaces and extension points of the launcher for readers who change the launcher or add a device model.

Workspace Layout
-----------------

The workspace contains the ``cosim-topology``, ``cosim-runtime`` and ``cosim-cli`` crates. ``cosim-cli`` depends on the other two, and ``cosim-runtime`` depends on ``cosim-topology``. The dependency direction encodes the rule that document parsing does not touch the host while only execution logic does.

.. mermaid::

   flowchart TD
       C[cosim-cli] --> T[cosim-topology]
       C --> R[cosim-runtime]
       R --> T

Module Responsibilities
------------------------

.. list-table::
   :header-rows: 1

   * - Path
     - Responsibility
   * - ``crates/cosim-cli/src/main.rs``
     - Clap subcommands, signal escalation, the standard-input lifeline, event output and the verdict line.
   * - ``crates/cosim-topology/src/raw.rs``, ``model.rs``, ``size.rs``
     - Decoded input types, validated types (``Topology``, ``Machine``, ``Vhost``, ``Device``, ``Disk``) and ``ByteSize``.
   * - ``crates/cosim-topology/src/loader.rs``, ``resolve.rs``, ``recipe.rs``
     - Imports, ``--overlay`` layering, template inheritance, device/simulator/image recipe loading, count expansion and validation.
   * - ``crates/cosim-topology/src/adapter/``
     - The unified ``TemplateDevice`` adapter (optional ``ready_log`` and ``qmp`` probe), vHost rendering and ``Probe``.
   * - ``crates/cosim-topology/src/layout.rs``
     - Memory pools and guest physical ranges for a given ``PageSize``.
   * - ``crates/cosim-runtime/src/env.rs``, ``images.rs``, ``layout.rs``, ``plan.rs``
     - ``ExecEnv``, image inspection through the shared Python bundle verifier and its verification cache, ``SessionLayout`` and the serializable ``Plan``.
   * - ``crates/cosim-runtime/src/session.rs``, ``node.rs``, ``probe.rs``
     - Session resources, node type states, dependency leases, readiness probes and the verdict.
   * - ``crates/cosim-runtime/src/process.rs``, ``resource.rs``, ``disk.rs``, ``manifest.rs``
     - Process groups, file and lock owners, image creation and overlays, and ``clean`` after abnormal exits.

Public Interfaces
------------------

- ``cosim-topology`` exposes ``load``, ``load_overlays``, ``load_image_recipe``, ``graph`` and ``schema``. Validated types render launch arguments from ``DeviceContext`` and ``VhostContext``.
- ``cosim-runtime`` exposes ``plan``, ``run``, ``clean``, ``prepare_image_recipes``, ``check_assets``, ``RunOptions``, ``Shutdown`` and ``Event``.
- ``Plan`` records programs, arguments, environments, dependencies, readiness probes, shared memory regions, disk targets and lock paths; ``cosim run --dry-run`` prints it.

Extension Points: Adapters and Command Templates
-------------------------------------------------

- All device backends use the unified ``TemplateDevice`` adapter: ``gem5`` and ``rocjitsu`` recipes as well as declarative ``qemu-device`` (with ``qmp: true``) render commands from YAML ``command`` or ``argv`` with no backend-specific Rust structs.
- Readiness is expressed by ``Probe``: log markers, Unix socket existence and QMP negotiation. An adapter returns these probes in evaluation order.
- vHost kinds render QEMU arguments from a YAML ``command`` template. A kind declared under ``kinds`` with ``role: device`` provides ``argv`` or ``command`` and configures ``ready_log``, ``qmp: true``, or both.
- ``runtime.argv`` or ``runtime.command`` can replace the command of any device adapter, but the replacement must provide its own readiness contract and resource behavior.

Adding a Model
---------------

1. Declare the simulator build and runtime recipe under ``resources/simulators/<name>/`` (see :ref:`contrib-add-simulator`).
2. Maintain ``device.toml`` (PCI, ``[compute]``, ``[guest]``) and ``<simulator>.yaml`` under ``resources/devices/<category>/<device>/``.
3. Add a machine sample under ``resources/machines/`` that uses the device, then run ``cosim validate`` and ``cosim run --dry-run`` to check the rendering.
4. Only extend ``crates/cosim-topology/src/adapter/`` and add Rust tests if a model needs a new readiness protocol or resource primitive.

Dependencies and Safety Rules
------------------------------

- YAML syntax and merge keys use ``serde_yaml_ng``; Serde performs typed decoding.
- MiniJinja renders argument templates, Schemars produces JSON Schema, and ``parse-size`` parses size expressions.
- Tokio runs the session on one thread, ``futures-util`` drives the process nodes concurrently, and ``nix`` provides process-group signals, page size and filesystem statistics.
- Project Rust crates inherit ``unsafe_code = "forbid"`` from the workspace. Device models enter through the adapter boundary; the launcher does not touch model internals directly.
- Checks: ``just check-cosim`` runs formatting, clippy and unit tests; ``just test-cosim-integration`` runs integration tests with real processes and disks.

Sources
--------

- Crate manifests and dependencies: ``crates/cosim-cli/Cargo.toml``, ``crates/cosim-runtime/Cargo.toml`` and ``crates/cosim-topology/Cargo.toml``.
- Adapter implementations: ``crates/cosim-topology/src/recipe.rs`` and ``crates/cosim-topology/src/adapter/template.rs``.
- Runtime exports: ``crates/cosim-runtime/src/lib.rs``.
- Rust guidelines: ``docs/en/contributing/rust_guidelines.rst``.

Related Pages
--------------

- :doc:`yaml_pipeline` for the role of adapters while planning.
- :ref:`ref-device-adapters` for the canonical device adapter contract.
- :ref:`arch-components` for the system view of components and responsibilities.
- :ref:`contrib-rust-guidelines` for Rust code and commit conventions.
