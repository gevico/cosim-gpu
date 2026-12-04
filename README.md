<div align="center">
  <h1 align="center">Cosim-GPU</h1>
  <p><strong>YAML-driven QEMU + gem5 co-simulation for AMD MI300X</strong></p>
</div>

<p align="center">
  <img alt="Linux x86_64 and ARM64" src="https://img.shields.io/badge/Linux-x86%5F64%20%7C%20ARM64-FCC624?logo=linux&amp;logoColor=black">
  <img alt="Rust 1.95+" src="https://img.shields.io/badge/Rust-1.95%2B-orange?logo=rust&amp;logoColor=white">
  <img alt="QEMU Device Models" src="https://img.shields.io/badge/QEMU-vfio--user-FF6600">
  <img alt="gem5 MI300X" src="https://img.shields.io/badge/gem5-MI300X-6f42c1">
  <img alt="ROCm HIP" src="https://img.shields.io/badge/ROCm-HIP-ED1C24">
  <img alt="Apache 2.0 license" src="https://img.shields.io/badge/license-Apache--2.0-34a853">
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.zh.md">简体中文</a>
</p>

<p align="center">
  <a href="https://gevico.github.io/cosim-gpu/en/getting_started/">Getting started</a> ·
  <a href="https://gevico.github.io/cosim-gpu/en/topology/">Topology and hardware support</a> ·
  <a href="https://gevico.github.io/cosim-gpu/en/architecture/">Architecture</a>
</p>

Define QEMU and Device Model settings in YAML, then launch a session with the
Rust <code>cosim</code> CLI. The Host runs Host-side QEMU and separate gem5 or
QEMU Device Model processes. QEMU uses KVM or TCG to run the vHost OS and
presents each vGPU/vGPGPU through the **vfio-user** interface backed by
libvfio-user.

## Architecture in motion

Describe one machine or a group of machines in YAML. Each vHost has its own
QEMU process, GPU Device Models and shared memory pool on the Host.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <h3>Single-node multi-GPU</h3>
      <p><strong>1 vHost · 8 MI300X<br>96 GiB pool</strong></p>
      <img src="docs/images/readme/single-node-multi-gpu.gif" width="440"
           alt="One QEMU vHost connects to eight gem5 MI300X processes,
                with 32 GiB of RAM and eight 8 GiB VRAM regions.">
      <p><a href="resources/machines/gpu-8.yaml">gpu-8.yaml</a> gives each
         GPU its own gem5 process.</p>
    </td>
    <td width="50%" align="center" valign="top">
      <h3>Multi-node multi-GPU</h3>
      <p><strong>4 vHosts · 32 MI300X<br>4 × 96 GiB pools</strong></p>
      <img src="docs/images/readme/multi-node-multi-gpu.gif" width="440"
           alt="The topology expands into four independent QEMU vHosts,
                each with eight gem5 MI300X processes and its own memory pool.">
      <p><a href="resources/clusters/cluster-4x8.yaml">cluster-4x8.yaml</a>
         uses <code>count: 4</code> to create four independent machines
         in one local session.</p>
    </td>
  </tr>
</table>

### QEMU ↔ gem5: control messages and shared memory

Register and Doorbell accesses travel over a **vfio-user Unix socket**.
QEMU and gem5 map the same pool file for vHost RAM and VRAM; **file descriptors
and mmap** give both processes access to the shared data. The animation shows
an 8 GiB RAM region and a 16 GiB VRAM region in one 24 GiB pool.

<p align="center">
  <img src="docs/images/readme/qemu-gem5-shared-memory.gif" width="864"
       alt="QEMU and gem5 exchange control messages through vfio-user while
            data flows through their shared RAM and VRAM mappings.">
</p>

Explore [multi-machine topologies](https://gevico.github.io/cosim-gpu/en/topology/multi_machine.html)
and the [shared memory model](https://gevico.github.io/cosim-gpu/en/architecture/memory_model.html).

## Architecture

~~~mermaid
flowchart LR
    YAML[Topology YAML] --> CLI[Rust cosim launcher]

    subgraph Host OS
        CLI --> H[Host-side QEMU]
        CLI --> G[gem5 MI300X Device Model]
        CLI --> Q[QEMU Device Model]
        H <-->|vfio-user / libvfio-user| G
        H <-->|vfio-user| Q
        H --- P[Machine memory pool]
        G --- P
        Q --- P
    end
    H -->|KVM or TCG| V[vHost OS · Linux · ROCm/HIP]
~~~

The launcher prepares shared memory and disk overlays, starts Device Models
before Host-side QEMU, and cleans up the session. Device Models implement the
simulated vGPU/vGPGPU behavior and timing.

## Quick start

~~~bash
# Build the toolchain and x86_64 vHost image on the Host with KVM
just build-all
just run-topology resources/machines/single-gpu.yaml
~~~

The first image build uses the selected vHost recipe under
`resources/images/recipes/` and stores its verified disk and kernel under
`build/images/`. Inspect the resolved recipe and launch commands without
building or starting processes:

~~~bash
just run-topology resources/machines/single-gpu.yaml --dry-run
~~~

### Sample topologies

- <code>resources/machines/single-gpu.yaml</code> — start a single-GPU vHost.
- <code>resources/machines/mixed-models.yaml</code> — combine gem5 and QEMU Device Models.
- <code>resources/machines/gpu-8.yaml</code> — inspect an eight-GPU machine with a 96 GiB memory pool.
- <code>resources/machines/host-only-aarch64.yaml</code> — check an ARM64 vHost without a Device Model.

<details>
<summary>Example: one machine with gem5 and QEMU devices</summary>

~~~yaml
version: 1
imports:
  - vhosts/qemu.yaml
  - devices/gpu/mi300x/gem5.yaml
  - devices/pci/qemu-edu.yaml
machines:
  - id: m0
    vhost:
      use: vhost-x86
      image: ubuntu/24.04/x86_64/rocm/7.0
      root_bus: virtio
      cmdline: "console=ttyS0 root=/dev/vda1 rw nokaslr modprobe.blacklist=amdgpu"
      memory: 32G
    devices:
      - {use: mi300x, count: 2}
      - {use: qemu-edu}
~~~

The selected vHost profile includes its image recipe and boot inputs. Build
outputs are stored under `build/`.

The QEMU Device Model example serves the real <code>edu</code> PCI model through
<code>x-vfio-user-server</code> from the QEMU built by <code>just build-qemu</code>.

</details>

## Host and build environment

### Launcher and configuration tools

Use Rust 1.95+, Cargo and just for the launcher. QEMU and gem5 builds, topology
runs and Rust checks use <code>scripts/host/dev.sh</code>. On
non-Linux Hosts or with <code>COSIM_ENV=container</code>, they use a temporary
container from <code>scripts/host/Dockerfile.dev</code>. vHost image builds and HIP
kernel builds use their own Packer/Docker workflows.

### Linux Host sessions

- glibc and <code>setpriv</code> from util-linux.
- <code>just build-qemu</code> builds QEMU for the Host architecture,
  <code>qemu-img</code> and <code>qemu-io</code> from the pinned source into
  <code>build/qemu/</code>.
- x86_64 Hosts use <code>qemu-system-x86_64</code>; ARM64 Hosts use
  <code>qemu-system-aarch64</code>.
- <code>COSIM_HOST_ARCH</code> selects the build architecture and defaults to
  the current Host. gem5 builds into
  <code>build/gem5/x86_64/VEGA_X86</code> on x86_64 and
  <code>build/gem5/aarch64/VEGA_X86</code> on ARM64.

### MI300X and QEMU Device Models

- MI300X co-simulation needs gem5 VEGA_X86, QEMU with vfio-user support,
  vHost image inputs, and KVM for the Ubuntu vHost.
- QEMU device servers need a build with
  <code>--enable-vfio-user-server</code>.
- The supplied Ubuntu/ROCm vHost image builder targets x86_64.
- vHost image builds and simulator artifacts need sufficient disk space. The
  memory-pool filesystem must accommodate the complete machine layout.

## Repository map

- **Rust workspace:** <code>crates/cosim-topology/</code>,
  <code>crates/cosim-runtime/</code> and <code>crates/cosim-cli/</code>.
- **Simulation models:** <code>third_party/gem5/</code>,
  <code>third_party/qemu/</code> and <code>configs/sst/</code>.
- **GPU workloads and vHost firmware inputs:** <code>third_party/gem5-resources/</code>.
- **Machine configurations:** <code>resources/vhosts/</code>, <code>resources/devices/</code>,
  <code>resources/machines/</code> and <code>resources/clusters/</code>.
- **Example programs:** <code>samples/</code> is reserved for programs run after a vHost boots.
- **Project tools:** <code>scripts/</code> and <code>justfile</code>.
- **vHost image recipes:** <code>resources/images/recipes/</code> with
  device-free Packer/QEMU metadata, Ansible playbooks and OS-specific files.
- **Simulator and device recipes:** <code>resources/simulators/</code> and
  <code>resources/devices/</code> (PCI identity, compute ISA, runtime guest init).
- **Host and CI scripts:** <code>scripts/host/</code> for Host tools called by
  just, and <code>scripts/ci/</code> for workflow-only helpers and tests.

## More documentation

- [Documentation home](https://gevico.github.io/cosim-gpu/en/)
- [Reference](https://gevico.github.io/cosim-gpu/en/reference/)
- [Contributing](https://gevico.github.io/cosim-gpu/en/contributing/)

The top-level project uses the [Apache 2.0 license](LICENSE). Submodules retain
their respective licenses.
