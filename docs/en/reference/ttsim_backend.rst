.. SPDX-License-Identifier: Apache-2.0

.. _ref-ttsim-backend:

Tenstorrent Wormhole backend
============================

Connection layout
-----------------

A separate QEMU ``x-remote`` process loads ``libttsim.so`` and connects to the
vHost over vfio-user. Device properties live in
``resources/devices/accelerator/wormhole/qemu.yaml``. The independent guest
recipe is ``ubuntu/24.04/x86_64/ttsim/1.17.0``; the composed machine is
``resources/machines/ubuntu-wormhole.yaml``.

The backend reuses ``qemu-device`` socket/QMP probes, shutdown and cleanup.
Its entry wrapper resolves model paths from the workspace instead of the
session working directory.

The QEMU wrapper reads BAR prefetch and width flags from libttsim. Dropping
prefetch flags exhausts the bridge's 32-bit PCI space and stops SeaBIOS before
Linux starts. The adaptation preserves model-declared properties without
shrinking BARs or changing device memory semantics.

Build and run
-------------

Use Linux x86_64, a C++20 compiler, Rust 1.95 and a just version that accepts
the existing argument syntax. Image construction and guest regression need
KVM access; use sudo for those commands if needed. No device ACL or group
membership changes are required.

.. code-block:: bash

   just dev-ttsim-sources
   just build-ttsim
   just build-ttsim-qemu
   just build-cosim
   just build-ttsim-image
   just test-ttsim artifacts/ttsim/first
   just test-ttsim artifacts/ttsim/second

After source initialization, ``just build-all --backend ttsim`` also builds
the complete backend. On Ubuntu 26.04, newer cmocka deprecates interfaces in
the upstream libvfio-user tests; this environment used
``CFLAGS=-Wno-error=deprecated-declarations just build-ttsim-qemu``.

The model explicitly targets x86-64-v2 to avoid SIGILL on processors without
AVX2. The option is passed through the upstream builder's ``--env`` argument;
a shell environment variable alone does not change its build configuration.
Adaptation patches live in ``resources/device_simulators/ttsim/``. Patch
preparation fails instead of overwriting incompatible local modifications.

Validation scope
----------------

``just test-ttsim-transport`` exercises a real vfio-user connection with a
TCG vHost and no disk. ``just test-ttsim-unit`` verifies rejection of wrong
results, missing cases and unsuccessful exit statuses.

The guest regression opens ``/dev/tenstorrent/0`` through the official tt-kmd
UAPI, allocates/configures NoC TLB windows, writes an RV32 program to tile
(1,1), releases BRISC and reads its output. Three cases cover ordinary
addition, zero and 32-bit wraparound. The guest does not load a simulator
library or substitute host arithmetic for device execution. The test resets
its dedicated tile and must not run concurrently with another device program.

The image contains Linux 6.8.0-139, matching headers, the official driver and
the compiled test. It does not contain TT-Metalium/TTNN; passing this test
makes no claim about those stacks. It covers BRISC execution, MMIO, NoC and
driver access, not Tensix tensor operations or DMA stress.

Evidence and limits
-------------------

Each run creates a new session and disk overlay. The output contains
``verdict.json``, ``compute.log``, ``console.log``, ``launcher.log``, source
patches, revisions, binary hashes and archived session logs. PASS requires
both numerical checks and session cleanup. Run twice to exercise repeated
initialization and cleanup.

This configuration selects one Wormhole chip. Hot reset, migration,
multi-chip/vIOMMU combinations and cycle-accurate performance predictions
are not validated. The QEMU model comes from tenstorrent/ttsim-qemu commit
``aa112ebe16f9c4ef68a838fa24fec04090018a28`` and retains GPL-2.0-or-later.
Gitlinks pin ttsim and tt-kmd; the driver UAPI header retains Linux-syscall-note.
