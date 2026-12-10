.. SPDX-License-Identifier: Apache-2.0

.. _contrib-add-vhost-recipe:

Add a vHost and Image Recipe
============================

Use this guide when adding a guest (vHost) template, or when a new
distribution, architecture or software stack requires a new device-free OS
image recipe.

When to Add a vHost Template vs. an Image Recipe
------------------------------------------------

- **Guest hardware or boot parameters only** (architecture, QEMU ``machine``
  type, ``accel``, ``cpu``, ``guest_memory`` or boot options): add or adjust a
  vHost template under ``resources/vhosts/`` without creating a new image
  recipe.
- **New distribution, architecture, kernel or software stack** (such as a new
  Ubuntu/OpenRuyi release or ROCm/driver stack): add an image recipe under
  ``resources/images/recipes/``.

1. Define a vHost Template
--------------------------

Add a template under ``resources/vhosts/`` (shared templates live in
``resources/vhosts/qemu.yaml``; specialized host architectures or TCG variants
can live in sibling YAML files):

.. code-block:: yaml

   templates:
     vhost-example:
       kind: qemu-vhost
       machine: q35
       accel: kvm
       cpu: host
       memory: 8G
       cpus: 4
       memory_map: true
       root_bus: virtio

- A vHost template describes the virtual host platform only; it does not bind
  to a specific GPU device or workload.
- If the guest architecture uses a non-zero RAM base or memory holes (for
  example ``0x8000_0000`` on RISC-V ``virt``), declare ``guest_memory``
  explicitly on the template.
- Select ``image`` and ``cmdline`` in the machine topology instead of creating
  per-image composite templates such as ``vhost-*-rocm``.

2. Create a Device-Free Image Recipe
------------------------------------

When a new OS image is required, create this exact five-level directory:

.. code-block:: text

   resources/images/recipes/
     <distribution>/<release>/<architecture>/<software>/<software-release>/

The path is the recipe identity; do not repeat its components inside
``recipe.toml``.

Declare the build (``recipe.toml``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Write ``recipe.toml`` (``schema = 2``) following :ref:`ref-vhost-recipe-toml`.
Pin the base image HTTPS URL and SHA-256, declare build resources (``cpus``,
``memory_mb``, ``disk_size``, ``accelerator``) and list exported files under
``[result]`` (such as a direct-boot ``kernel`` and package records).

Reusable cross-distribution tasks live under ``resources/images/tasks/``.
Declare the tasks a recipe uses in ``[provision.files]`` and import them with
``ansible.builtin.import_tasks`` so they automatically participate in the image
input fingerprint, staged build snapshot and CI change selection. Place
recipe-specific assets (such as pinned package lists) in ``files/`` and declare
them in ``[provision.files]``; do not reach into another recipe's ``files/``
directory.

Write the provisioning playbook (``provision.yml``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Write a single ``provision.yml`` following :ref:`ref-vhost-recipe-provision` to
install the operating system, kernel, software stack and generic guest setup:

- Reuse shared tasks under ``resources/images/tasks/`` via
  ``ansible.builtin.import_tasks``:

  - ``serial-console.yml``: configures root autologin on the serial console
    (defaults to ``ttyS0``, overridable via ``cosim_serial_device``).
  - ``defer-drivers.yml``: writes
    ``/etc/modprobe.d/99-cosim-blacklist-<driver>.conf`` for each module in
    ``cosim_deferred_drivers`` so driver loading is deferred until runtime
    device initialization (run ``update-initramfs`` if initramfs depends on
    it).
  - ``disable-periodic-apt.yml``: disables and masks periodic APT updates on
    Ubuntu/APT-based distributions.

- Files declared under ``[result]`` are fetched automatically by the built-in
  ``resources/images/ansible/fetch-results.yml`` playbook after
  ``provision.yml`` completes, so recipe playbooks do not need a manual
  ``fetch`` task.
- Install software-stack environment exports and library paths under
  ``/etc/profile.d/cosim-*.sh`` and ``/etc/ld.so.conf.d/`` (and run
  ``ldconfig``).

.. warning::

   OS images must stay **device-free**: do not bake GPU firmware, ROMs,
   discovery tables, device initialization scripts or
   ``cosim-gpu-initialize.service`` into an image, and do not install
   full-system gem5 control utilities. Device firmware and driver loading live
   in ``resources/devices/`` via ``device.toml`` (``[guest]``) and
   ``initialize.sh``, injected at runtime for the attached devices.

3. Wire a Machine and Regression
--------------------------------

1. Combine the vHost template, image recipe and target device in
   ``resources/machines/<machine>.yaml``:

   .. code-block:: yaml

      version: 1
      imports:
        - vhosts/qemu.yaml
        - devices/gpu/mi300x/gem5.yaml
      machines:
        - id: m0
          vhost:
            use: vhost-x86
            image: <distribution>/<release>/<architecture>/<software>/<software-release>
            root_bus: virtio
            cmdline: "console=ttyS0 root=/dev/vda1 rw nokaslr modprobe.blacklist=amdgpu"
          devices:
            - {use: mi300x}

2. Add at least one regression profile under ``tests/regressions/<name>.toml``
   (CI checks that every image recipe is covered by at least one regression).
   When CI needs smaller memory or vCPU counts than the base machine, place an
   overlay under ``tests/regressions/overlays/`` and reference it with
   ``overlays = [...]``.

3. Update ``MAINTAINERS.yml`` if any new paths fall outside existing areas.

4. Validate
-----------

Start with fast checks that do not build the large image:

.. code-block:: bash

   just check-guest-image <recipe-id>
   just check-topology resources/machines/<machine>.yaml
   just run-topology resources/machines/<machine>.yaml --dry-run
   just check-rust
   just test-python
   just check-maintainers
   just docs-check

For fast syntax-only validation without booting a build VM, run
``just check-image-syntax <recipe-id>`` (or omit ``<recipe-id>`` to validate
all image recipes, which CI also runs in ``Static Checks``).

Run full image builds on a Linux KVM host or in the image CI job. ``cosim run``
consumes already-built bundles and prints their input hash, disk hash and build
timestamp rather than invoking Packer automatically:

.. code-block:: bash

   just build-guest-image <recipe-id>
   just run-topology resources/machines/<machine>.yaml

Related Pages
-------------

- Add a simulator: :doc:`add_simulator`
- vHost image recipe reference: :ref:`ref-vhost-image-recipe`
- Existing vHost templates: :ref:`topo-vhosts`
- CI validation workflow: :doc:`ci`
- Documentation rules and local preview: :doc:`documentation`
