.. SPDX-License-Identifier: Apache-2.0

.. _sim-ttsim:

TTSim and Wormhole
==================

Runtime path
------------

``ubuntu-wormhole`` runs Linux in the common QEMU vHost. A separate device
QEMU loads ``libttsim.so`` and exports one Wormhole PCI device over vfio-user.
The guest uses the official tt-kmd driver; the simulator library runs on the Host.

The simulator recipe is in ``resources/simulators/ttsim/``. Its primary source
is the pinned project QEMU submodule. ``dependencies.toml`` pins TTSim and the
upstream PCI model by revision and SHA-256; this file and the adaptation patches
are included in the build cache identity. Device QEMU uses a private source copy;
the common QEMU checkout receives no TT patches. The runtime artifact explicitly
contains ``libttsim.so`` and preserves relative paths for private QEMU libraries.
The entry point locates the library through ``COSIM_SIMULATOR_BINARY``, without
a source checkout or a fixed working directory. The launcher checks both the
launch log marker and vfio-user socket; the marker alone is not a compute result.

Build and verification
----------------------

Run these commands on a Linux x86_64 Host with the project build prerequisites.
KVM image construction and regression require access to ``/dev/kvm``; use sudo
for those commands when needed. Choose a fresh regression output directory.
The common CI discovers dependencies through the ``ubuntu-wormhole`` profile.

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-wormhole.yaml --dry-run
   just build-simulator qemu 3
   just build-simulator ttsim 3
   just build-cosim
   just build-guest-image ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre
   just test-regression build/wormhole-001 \
       build/images/ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre ubuntu-wormhole

The software-stack image installs only the pinned kernel, tt-kmd and matching
UAPI header. Driver loading belongs to the device recipe. The test suite compiles
``brisc_add.c`` in the guest, so test edits do not require image rebuilds.
The test configures TLB windows through ``/dev/tenstorrent/0``, writes an RV32
program to tile (1,1), releases BRISC and checks ordinary addition, zero and
32-bit wraparound for results 42, 0 and 1. Only correct completion flags and
values produce ``TTSIM_COMPUTE_PASS`` with exit status 0. The common runner also
requires successful execution and session cleanup.

Boundaries and dependencies
---------------------------

This recipe selects one Wormhole chip. The PCI adaptation preserves upstream BAR
sizes and prefetchable attributes. BAR2 is the model's fixed 1 MiB; BAR0 and BAR4
are 512 MiB and 32 MiB. TT-Metalium, TTNN, Tensix tensor execution, multiple chips
and DMA stress are not covered. A BRISC integer result does not validate the full
floating-point model, performance or cycle accuracy.

The recipe explicitly selects ``--host-march=x86-64-v2`` for the validation Host
without AVX2. Upstream defaults to x86-64-v3 and its floating-point contract
requires hardware FMA. Consequently, the v2 result is limited to the BRISC integer
path and must not be extrapolated to full floating-point workloads. Use a fresh
output directory and revalidate when changing compiler targets or pinned inputs.

Device QEMU and common QEMU are built separately to keep the backend artifact
complete and the common source clean, at the cost of an additional QEMU build.
Once the model adaptation reaches their common upstream, this duplication can
be reduced. Initial builds download pinned inputs; cached downloads are also
checksum-verified and corrupted inputs fail explicitly.
