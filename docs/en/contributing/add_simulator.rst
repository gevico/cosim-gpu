.. SPDX-License-Identifier: Apache-2.0

.. _contrib-add-simulator:

Add a Simulator
===============

Follow this guide when integrating a new device simulator (such as a new GPU
architecture model, functional emulator or standalone device process). The
shared builder, Rust launcher and CI planner discover backends from recipes, so
common code never maintains a hardcoded list of simulator or device names.

Architecture Boundaries
-----------------------

The repository separates five layers into dedicated directories that compose
through explicit contracts:

- **Simulator recipe** (``resources/simulators/<name>/``): source location,
  build implementation, compiled outputs, optional runtime entry and shutdown
  mode.
- **Device recipe** (``resources/devices/<category>/<device>/``): PCI identity,
  compute ISA, runtime guest initialization assets, and per-simulator model
  files and launch templates.
- **vHost template** (``resources/vhosts/``): guest architecture, machine type
  and host connection protocol.
- **OS image recipe** (``resources/images/recipes/``): device-free operating
  system and software stack images.
- **Workloads and regressions** (``tests/recipes/``, ``tests/regressions/``):
  guest test programs and regression scenarios.

One simulator can back multiple devices and one device can have multiple
simulator backends. Changing device models or guest initialization scripts does
not invalidate simulator build cache keys.

1. Declare the Simulator Recipe
-------------------------------

Create ``resources/simulators/<name>/`` (where ``<name>`` is 1 to 48 ASCII
letters, digits, underscores or hyphens) with at least ``recipe.toml`` and
``build.py``:

.. code-block:: toml

   # resources/simulators/<name>/recipe.toml
   schema = 1

   [source]
   path = "third_party/<name>"

   [build]
   entry = "build.py"
   config = "Release"
   binary = "<simulator-binary>"
   files = []
   arguments = []
   inputs = []

   [runtime]
   entry = "run.py"          # Optional: omit when the binary takes model_file directly
   binary = "python3"        # Optional: defaults to build.binary; set for wrapper interpreters
   needs_source = false      # Optional: set true if runtime imports modules from source.path
   shutdown = "lifeline"     # Optional: lifeline (default) or poweroff for graceful guest flush

``build.py`` exposes ``build(recipe, output, jobs, arguments, targets)``:

.. code-block:: python

   def build(recipe, output, jobs, arguments, targets):
       """Build recipe.source and place compiled outputs into output."""

- **Bring external simulator sources in uniformly under ``third_party/``**: add
  upstream simulator repositories as git submodules at ``third_party/<name>``
  (referenced via ``[source] path = "third_party/<name>"`` and registered in
  ``MAINTAINERS.yml``) rather than downloading upstream tarballs or loose files
  and patching them ad hoc inside ``build.py``. This keeps builds reproducible
  and lets ``resources/execution.py`` initialize submodules on demand while
  build caches and regression ``provenance.json`` track exact gitlink commits.
- Write compiled outputs into ``output`` (default
  ``build/<name>/<host_arch>/<config>/``), including ``recipe.binary`` and any
  extra files or directories (trailing ``/``) listed in ``build.files``. Private
  ELF shared libraries inside ``output`` referenced via ``DT_NEEDED`` and
  ``DT_RUNPATH`` (such as QEMU's ``libvfio-user.so.0``) are automatically
  discovered and packaged with the runtime artifact rather than hardcoded in
  ``recipe.toml``.
- When runtime startup needs to assemble configuration before exec, place
  ``run.py`` in the same directory and set ``[runtime] entry = "run.py"``. The
  launcher exports ``COSIM_SIMULATOR_BINARY`` pointing at the built binary.

See :ref:`ref-simulator-device-recipes` for the full schema reference.

2. Connect a Device Recipe and Runtime Initialization
-----------------------------------------------------

Maintain device identity and simulator bindings under
``resources/devices/<category>/<device>/``:

1. **Hardware and guest contract** (``device.toml``, ``schema = 1``):

   .. code-block:: toml

      schema = 1

      [pci]
      vendor_id = 0x1002
      device_id = 0x74a1
      rom = "third_party/..."          # Optional

      [compute]
      isa = "gfx942"                   # Optional: consumed by workload builds and checks
      hipflags = "--offload-arch=gfx942 -O2"

      [guest]
      initialize = "initialize.sh"     # Optional: staged and executed inside the guest
      unset = []                       # Optional: guest environment variables to unset

      [guest.files]
      # Device-local or workspace-relative firmware/config files staged into $COSIM_DEVICE_DIR

   Do not bake device firmware, discovery tables or device-specific systemd
   units into OS images. Declare them in ``[guest]`` and ``initialize.sh`` so
   OS images remain device-free.

2. **Simulator backend definition** (``<simulator>.yaml``, ``version: 1``):

   .. code-block:: yaml

      version: 1
      recipe:
        simulator: <name>
        kind: <device>-<name>
        model: <model-file>
        ready_log: "vfio-user server listening"
        runtime:
          command: |
            [
              "{{ entry }}",
              "--socket", "{{ socket }}",
              "--model", "{{ model_file }}"
            ]
        defaults:
          memory_regions:
            - {name: vram, size: 16G, align: 2M}
        requirements:
          memory_map: true
          regions:
            vram: {power_of_two: true}
        parameters: {}
        checks:
          sources: []
          commands: []

   - ``runtime.command`` renders a JSON string array with MiniJinja; see
     :ref:`ref-device-adapters` for template variables.
   - Optional ``checks`` declare standalone verification commands owned by this
     device implementation; sibling devices sharing the simulator do not
     inherit them.

3. Wire a Machine Topology and Regression
-----------------------------------------

1. Combine the device YAML and a vHost template in
   ``resources/machines/<machine>.yaml``:

   .. code-block:: yaml

      version: 1
      imports:
        - vhosts/qemu.yaml
        - devices/<category>/<device>/<simulator>.yaml
      machines:
        - id: m0
          vhost:
            use: vhost-x86
            image: ubuntu/24.04/x86_64/rocm/7.0
            root_bus: virtio
            cmdline: "console=ttyS0 root=/dev/vda1 rw nokaslr modprobe.blacklist=amdgpu"
          devices:
            - {use: <device-template>}

2. To add CI coverage, create a minimal profile in
   ``tests/regressions/<name>.toml`` (place CI sizing adjustments in
   ``tests/regressions/overlays/`` and reference them via ``overlays = [...]``):

   .. code-block:: toml

      machine = "resources/machines/<machine>.yaml"
      suite = "hip"

   Shared CI tests discover simulators, devices, image recipes and regressions
   directly from recipe directories and check optional ``[compute]`` and
   ``[guest]`` metadata from each device's declaration, so adding a new backend
   requires no edits to central test lists.

3. Register any new files or directories in ``MAINTAINERS.yml``.

4. Validate and Submit
----------------------

Start with fast checks that do not require building a guest image:

.. code-block:: bash

   just build-simulator <name>
   just export json resources/machines/<machine>.yaml
   just check-topology resources/machines/<machine>.yaml
   just build-all --machine resources/machines/<machine>.yaml --dry-run
   just check-rust
   just test-python
   just check-maintainers
   just docs-check

Verify the rendered command, environment, ``[compute]``/``[guest]`` metadata
and ``build-all --dry-run`` plan, then run an end-to-end session against a
built image:

.. code-block:: bash

   just build-guest-image <image-recipe>
   just run-topology resources/machines/<machine>.yaml

Related Pages
-------------

- Simulator and device recipe reference: :ref:`ref-simulator-device-recipes`
- Add a vHost and image recipe: :doc:`add_vhost_recipe`
- Device adapters and template variables: :ref:`ref-device-adapters`
- CI validation and selection: :doc:`ci`
- Maintainers ownership and checks: :doc:`maintainers`
