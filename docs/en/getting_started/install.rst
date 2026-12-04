.. SPDX-License-Identifier: Apache-2.0

.. _gs-install:

Install and build
=================

Choose a machine configuration to build its vHost, device simulators and guest
images. Host dependencies are described in :doc:`platforms/linux` and
:doc:`platforms/container`.

Sources and submodules
----------------------

.. code-block:: bash

   git clone https://github.com/gevico/cosim-gpu.git
   cd cosim-gpu

Build commands initialize only the source modules referenced by the selected
resources. Run ``git submodule update --init`` explicitly when you want to
initialize all declared simulator and image source dependencies upfront.

Choose the build environment
----------------------------

Simulator and Rust builds run through ``scripts/host/dev.sh``. Linux defaults
to the Host; other systems default to a temporary development container.

.. code-block:: bash

   just dev-image
   export COSIM_ENV=container

Use ``COSIM_ENV=host`` for native builds. Container contents and mounts are
covered in :doc:`platforms/container`. Guest-image builds also need the Host
facilities required by the selected image recipe.

Build everything
----------------

.. code-block:: bash

   just build-all

In a terminal, this command discovers backend choices from simulator recipes,
then asks for the machine configuration. The machine determines concrete
devices, guest images and executable targets. Several devices using one
simulator share a build; vHosts and QEMU device models also share QEMU.

For explicit, noninteractive selection, or to inspect the plan first:

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-mi455x.yaml --dry-run
   just build-all --machine resources/machines/ubuntu-mi455x.yaml
   just build-all --machine resources/machines/single-gpu.yaml

Repeat ``--machine`` to combine configurations. Backend names may additionally
constrain the selected devices, for example ``gem5 rocjitsu`` before the machine
arguments. Choosing a backend alone does not uniquely determine a guest image.
The plan builds the Rust launcher, selected simulators and images. Workloads
are compiled by their test recipes when tests run.

Build in steps
--------------

.. code-block:: bash

   just build-simulator gem5 1
   just build-simulator rocjitsu
   just build-simulator qemu 4 --target=qemu-system-riscv64
   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

``build-simulator`` accepts a job count and backend build arguments. Reduce
gem5 jobs to 1 when linking runs out of memory.

The optional QEMU target argument selects a guest ISA. It is separate from
``COSIM_HOST_ARCH``, which selects the Host/container architecture. The native
and requested guest executable share ``build/qemu/``, ``qemu-img`` and
``qemu-io``. ``build-all`` derives the complete executable target set from the
selected machines instead of requiring separate QEMU invocations.

Guest assets
------------

Image outputs live under ``build/images/<recipe-id>/``. A recipe may export a
separate kernel or boot the kernel installed in its disk. Use the matching
bundle and its manifest; see :doc:`guest_image` and
:ref:`ref-vhost-image-recipe`. Required disk space and acceleration depend on
the selected recipe.

Verify the build
----------------

.. code-block:: bash

   just export json resources/machines/ubuntu-mi455x.yaml
   just check-topology resources/machines/ubuntu-mi455x.yaml --assets
   just test-python

``export json`` resolves metadata without reading built assets.
``check-topology --assets`` checks the selected local input files. Running the
configured tests is a
separate step; build success alone does not verify guest workloads.

Related pages
-------------

- :doc:`guest_image`
- :doc:`first_session`
- :doc:`platforms/linux`
- :doc:`platforms/container`
- :ref:`ref-simulator-device-recipes`
