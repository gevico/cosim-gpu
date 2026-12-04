# cosim-gpu Agent Rules

## Scope

This repository hosts the QEMU + Device Model (gem5, rocjitsu, QEMU device)
GPU co-simulation source tree and its Rust topology orchestrator (`cosim`).

`AGENTS.md` contains the canonical rules. `CLAUDE.md` is a symbolic link to
`AGENTS.md` so Claude-compatible tools read the same rules.

## Build

All build, launch, test and check tasks are recipes in the top-level `justfile`
(`just --list`). Use the recipes instead of calling the scripts directly.
The QEMU, simulator, Rust and topology recipes run on the Host OS, or in a
temporary development container when `COSIM_ENV=container` (the default
outside Linux); `just dev-image` builds its image.

```bash
just build-all
just build-all --machine resources/machines/single-gpu.yaml
```

Individual steps when needed:

```bash
just build-simulator qemu
just build-simulator gem5
just build-simulator rocjitsu
just build-guest-image ubuntu/24.04/x86_64/rocm/7.0
just build-workloads
```

Use `just build-simulator gem5 1` for gem5 linking if the Host is OOM-killed.

The documentation site is built with `just docs-all` (Chinese primary, English
mirror); `just docs-serve` previews it at http://127.0.0.1:8010/ and
`just docs-check` runs the bilingual and site checks.

## Launch & Regression

```bash
just run-topology resources/machines/single-gpu.yaml
just export json resources/machines/single-gpu.yaml --overlay tests/regressions/overlays/mi300x-ci.yaml
just check-topology resources/machines/single-gpu.yaml --assets
just test-regression build/mi300x-regression build/images/ubuntu/24.04/x86_64/rocm/7.0 ubuntu-mi300x
```

OS images (`resources/images/recipes/`) are device-free and blacklist `amdgpu`
at boot. Each simulated device declares its runtime initialization script and
assets in `resources/devices/<category>/<device>/device.toml` (`[guest]` and
`[compute]`). For MI300X on gem5, `resources/devices/gpu/mi300x/initialize.sh`
copies the ROM and loads `amdgpu` with:

```text
ip_block_mask=0x67 ppfeaturemask=0 dpm=0 audio=0 ras_enable=0 discovery=2
```

## Architecture

- **vHost** (`resources/vhosts/`): Host-side QEMU (Q35+KVM or TCG) runs the
  guest OS. `third_party/qemu` tracks the `gevico/cosim-gpu` branch of
  `gevico/qemu`; `just build-qemu` builds QEMU executables and `qemu-img`
  under `build/qemu/`.
- **Simulators** (`resources/simulators/<name>/`): Declarative build and
  runtime recipes (`recipe.toml`, `build.py`, optional `run.py`) for gem5,
  rocjitsu, and QEMU.
- **Devices** (`resources/devices/<category>/<device>/`): Hardware identity,
  PCI/ROM metadata, `[compute]` ISA, `[guest]` runtime init assets
  (`device.toml`), and per-simulator backend definitions (`<simulator>.yaml`).
- **OS Images** (`resources/images/recipes/`): Device-free OS + ROCm/software
  images built with Packer and Ansible under `build/images/<id>/`.
- **Orchestrator** (`crates/cosim-{topology,runtime,cli}`): Pure-Rust topology
  loader (`--overlay`), validator, planner, and process-group supervisor.
  Communicates with simulated devices over vfio-user and shared memory pools
  under `/dev/shm`. BAR layout for MI300X: 0+1=VRAM, 2+3=Doorbell, 4=MSI-X,
  5=MMIO.
- **Workloads & Regressions** (`tests/kernels/hip/`, `tests/recipes/`,
  `tests/regressions/`): Decoupled workload suites and declarative regression
  profiles with optional `--overlay` layers.

## Commit Rules

- gem5: pre-commit hooks apply; use tags from `MAINTAINERS.yaml`.
- Top-level cosim-gpu: every non-merge commit must pass `just check-patch`
  (QEMU `checkpatch.pl` rules, enforced by the `Checkpatch` CI job). See
  `docs/zh/contributing/index.rst`.
- Every tracked file must belong to an area in `MAINTAINERS.yml`; update it
  in the same commit that adds files outside existing areas, and run
  `just check-maintainers`.
- Sign commits with `Signed-off-by` from `git config user.name` and
  `git config user.email`.

## Documentation Rules

- Sources are reStructuredText under `docs/`. Chinese is the primary language
  (`docs/zh/`); English (`docs/en/`) is a synchronized mirror with the same
  relative path and the same heading skeleton.
- There is no per-page first-line language link. The built site (GitHub Pages)
  is the only published form and provides the language switcher.
- When adding or modifying a page, update both language versions in the same
  change; run `just docs-check` (build + bilingual parity + site verification).
- Page format: chapter index pages are navigation only (short intro + toctree);
  details live in child pages; headings stay at H2/H3; use RST labels,
  `:doc:`/`:ref:`, `code-block`, and `list-table` as described in
  `docs/zh/contributing/documentation.rst`.
- Support status (Supported/Experimental/Planned, status columns, support
  matrix) is deferred: do not add status claims until the support-status
  refactor lands.
- Attribution to the Zephyr documentation lives only in source files
  (`docs/NOTICE.md`, `docs/conf.py` header and the theme CSS header), never on
  rendered pages.

## Agent Review Reports

- Agent-generated review reports must only report **P0** and **P1** findings.
  Do not report P2 or lower findings (nits, style preferences, optional
  improvements) at all, and do not relabel them as P0/P1 to keep them.
- **P0**: blocks merge or execution - correctness, security, data loss, a
  broken build/test gate, or a required check that cannot pass.
- **P1**: significant defect, regression, or spec violation that must be fixed
  before merge.
- If a finding does not meet P0 or P1, omit it from the report. If the context
  is required to explain a P0/P1 finding, include only that context.
