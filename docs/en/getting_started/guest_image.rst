.. SPDX-License-Identifier: Apache-2.0

.. _gs-guest-image:

Guest image
===========

A guest image is selected by the machine's vHost configuration. It provides the
OS and software stack; the device model runs in a separate simulator process.
The selected driver must understand the configured device.

Image contents
--------------

Each ``resources/images/recipes/<id>/recipe.toml`` owns its base image, kernel,
packages, provisioning inputs and exported files. Its directory identifies the
distribution, release, guest architecture, software stack and software release.
A simulator backend does not uniquely determine these choices.

The Ubuntu ROCm examples install AMDGPU and ROCm, enable root serial login and
blacklist ``amdgpu`` at boot. Device identities, firmware and initialization
scripts are injected from device resources over 9p at runtime so OS images stay
device-free. Other software stacks declare their own provisioning requirements.

Reuse a prebuilt image
----------------------

.. code-block:: bash

   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

The command verifies and reuses a matching existing bundle or builds it when
needed. Outputs live in ``build/images/ubuntu/24.04/x86_64/rocm/7.0/``. The
manifest and disk must remain together, along with the separate kernel if the
recipe exports one. A disk can instead boot its own installed kernel.

Rebuild the image
-----------------

The builder prefetches remote base cloud images into
``build/cache/packer/base/`` using resumable ``curl`` with SHA-256 verification,
then Packer boots QEMU and Ansible applies the selected provisioning playbook.
The recipe chooses guest architecture, acceleration, memory and disk capacity.
Available acceleration, space and package repository access in the active
``COSIM_ENV`` must satisfy that recipe. QEMU and its image tools come from
``just build-simulator qemu``. ``build-all --machine <path>`` derives the
required executable targets and image selection; see :doc:`install`.

.. code-block:: bash

   just check-guest-image ubuntu/24.04/x86_64/rocm/7.0
   just build-guest-image ubuntu/24.04/x86_64/rocm/7.0

All provisioning inputs are explicit ``provision.files`` references. Their
contents, playbook and tool identities determine image reuse. Changing a test
suite or its regression profile does not rebuild an otherwise matching image.

Bundle contents
---------------

.. list-table::
   :header-rows: 1

   * - File
     - Purpose
   * - ``disk``
     - Root disk in the recipe's declared format.
   * - Optional exported kernel
     - Direct kernel boot when declared by ``result.kernel``.
   * - ``manifest.json``
     - Input identity, resolved versions, image format and payload hashes.
   * - ``result.files`` outputs
     - Recipe-selected evidence such as OS/package inventories and compiler versions.
   * - Logs
     - Packer and Ansible build diagnostics.

Verify and reuse
----------------

Bundle verification checks identities and every payload hash, plus image-format
checks with ``qemu-img``. Regression sessions use fresh overlays so a workload
cannot modify the verified base disk. Successful image construction does not
prove device behavior: run the selected test recipe separately.

Image construction records a verification stamp under
``build/cache/image-verification/``. Launches reuse it while the manifest and
the payloads' filesystem identity, size, modification time and change time
match. A missing or stale stamp triggers full verification; successful launches
refresh the stamp. Dry runs verify without writing cache files.
Files changed during verification are rejected and receive no fresh stamp.

Changes to ``provision.yml``, ``recipe.toml`` or declared build inputs produce a
warning at launch and in the dry-run image state. The existing intact image
remains runnable with its original input and disk hashes. Run
``just build-guest-image <recipe-id>`` when you want the current recipe built.
New manifests record the exported kernel as well as the disk format and payload
list, so later changes to the recipe's output declarations do not change how
an existing bundle boots. Older manifests use the current recipe's kernel
selection when they have no kernel record.

.. code-block:: bash

   just test-regression artifacts/image-regression \
       build/images/ubuntu/24.04/x86_64/rocm/7.0 \
       ubuntu-mi300x

The runner resolves the profile's machine and test suite, verifies the guest
result and environment, and checks cleanup. See :ref:`contrib-ci` for CI reuse,
source isolation and evidence requirements.

Related pages
-------------

- :doc:`install`
- :doc:`first_session`
- :doc:`verify_guest`
- :ref:`ref-vhost-image-recipe`
- :ref:`contrib-ci`
