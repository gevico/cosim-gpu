# SPDX-License-Identifier: Apache-2.0
#
# Task runner for cosim-gpu, the bridge that boots an AI infrastructure
# learning environment in QEMU and backs its accelerators with simulated
# GPU, NPU and TPU device models over vfio-user.
# Run `just` to list the developer recipes.

set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

host_arch_input := env("COSIM_HOST_ARCH", arch())
host_arch := if host_arch_input == "aarch64" { "aarch64" } else if host_arch_input == "arm64" { "aarch64" } else if host_arch_input == "x86_64" { "x86_64" } else if host_arch_input == "amd64" { "x86_64" } else { error("COSIM_HOST_ARCH must be aarch64 or x86_64") }
container_platform := if host_arch == "aarch64" { "linux/arm64" } else { "linux/amd64" }
dev_image := env("COSIM_DEV_IMAGE", "cosim-dev:local")
gpu_fs_image := env("GPU_APP_BUILD_IMAGE", "ghcr.io/gem5/gpu-fs:latest")
build_jobs := env("JOBS", num_cpus())

# Recipes that use {{ dev }} run on the Host or in a temporary development
# container, as selected by COSIM_ENV.
export COSIM_ENV := env("COSIM_ENV", if os() == "linux" { "host" } else { "container" })
export COSIM_DEV_IMAGE := dev_image
export COSIM_DEV_PLATFORM := container_platform
export COSIM_HOST_ARCH := host_arch
dev := "scripts/host/dev.sh"

# List the available developer recipes
[private]
default:
    @just --list --unsorted

# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

# Build all dependencies (simulators, launcher, guest image) for selected machines
[group('build')]
build-all *args:
    python3 -m resources.execution build "$@"

# Build a simulator backend (qemu, gem5, rocjitsu)
[group('build')]
build-simulator backend jobs=build_jobs *build_args:
    python3 -m resources.execution sources --simulator "$1"
    {{ dev }} python3 -m resources.simulators.cli build "$@"

# Build a guest OS image from its recipe
[group('build')]
build-guest-image recipe:
    python3 -m resources.execution sources --image "$1"
    {{ dev }} scripts/host/cosim-image build "$1"

# Compile the HIP guest test workloads in the ROCm container
[group('build')]
build-workloads:
    mkdir -p "$PWD/build/tests"
    docker run --rm -u "$(id -u):$(id -g)" \
        -v "$PWD/tests:/tests" -v "$PWD/build/tests:/build" -w /tests \
        {{ gpu_fs_image }} make BUILDDIR=/build

# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

# Launch a YAML machine topology
[group('run')]
run-topology topology="resources/machines/single-gpu.yaml" *args:
    {{ dev }} cargo run --locked --release -q -p cosim-cli -- run "$@"

# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

# Export a topology or schema: format is json, mermaid, or schema
[group('export')]
export format topology="resources/machines/single-gpu.yaml" *args:
    #!/usr/bin/env bash
    set -euo pipefail
    case "$1" in
        json)
            exec {{ dev }} cargo run --locked -q -p cosim-cli -- inspect "${@:2}"
            ;;
        mermaid)
            exec {{ dev }} cargo run --locked -q -p cosim-cli -- graph "${@:2}"
            ;;
        schema)
            exec {{ dev }} cargo run --locked -q -p cosim-cli -- schema
            ;;
        *)
            echo "export: format must be json, mermaid, or schema (got: $1)" >&2
            exit 2
            ;;
    esac

# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

# Run the Rust workspace unit tests
[group('test')]
test-rust *args:
    {{ dev }} cargo test --locked --workspace "$@"

# Run the Python tooling and recipe unit tests under scripts/ci
[group('test')]
test-python:
    python3 -m unittest discover -s scripts/ci -p 'test_*.py' -v

# Run an end-to-end guest regression scenario under tests/regressions
[group('test')]
test-regression output assets regression *args:
    #!/usr/bin/env bash
    set -euo pipefail
    command=({{ dev }} python3 -m scripts.ci.run_regression "$1" "$2" "${@:4}" --regression "$3")
    for argument in "${@:4}"; do
        case "$argument" in -h|--help) exec "${command[@]}" ;; esac
    done
    python3 -m resources.execution sources --regression "$3"
    exec "${command[@]}"

# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

# Run all local pre-commit checks (patch, shell, maintainers, Rust)
[group('check')]
check-all: check-patch check-shell check-maintainers check-rust

# Check Rust formatting, clippy warnings, and unit tests
[group('check')]
check-rust:
    {{ dev }} cargo fmt --all -- --check
    {{ dev }} cargo clippy --locked --workspace --all-targets -- -D warnings
    {{ dev }} cargo test --locked --workspace

# Validate a topology YAML (pass --assets to verify local files too)
[group('check')]
check-topology topology="resources/machines/single-gpu.yaml" *args:
    {{ dev }} cargo run --locked -q -p cosim-cli -- validate "$@"

# Validate a guest OS image recipe with real Packer and Ansible plugins
[group('check')]
check-guest-image recipe:
    {{ dev }} scripts/host/cosim-image validate "$1"

# Check commits against checkpatch.pl since BASE (default: merge base with origin/main)
[group('check')]
check-patch base="":
    ./scripts/host/check_patch.sh ${1:+"$1"}

# Validate MAINTAINERS.yml and require every tracked file to belong to an area
[group('check')]
check-maintainers:
    #!/usr/bin/env bash
    set -euo pipefail
    orphaned="$(python3 scripts/host/get_maintainer.py orphaned)"
    if [ -n "$orphaned" ]; then
        echo "Files not covered by any area in MAINTAINERS.yml:" >&2
        echo "$orphaned" >&2
        exit 1
    fi
    echo "MAINTAINERS.yml: valid, every tracked file belongs to an area"

# ---------------------------------------------------------------------------
# Docs
# ---------------------------------------------------------------------------

# Build the bilingual documentation site (Chinese primary, English mirror)
[group('docs')]
docs-all:
    docs/scripts/build.sh

# Build and serve the documentation site at http://127.0.0.1:8010/
[group('docs')]
docs-serve: docs-all
    docs/scripts/serve.sh

# Check formatting, bilingual parity, and the generated documentation site
[group('docs')]
docs-check: docs-format docs-all
    docs/scripts/check_i18n.py
    docs/scripts/verify_build.py

# ---------------------------------------------------------------------------
# Private aliases, environment helpers, and specialist checks
# ---------------------------------------------------------------------------

# Build the development container image
[private]
dev-image:
    docker build --platform {{ container_platform }} -t {{ dev_image }} -f scripts/host/Dockerfile.dev scripts/host

# Open a shell in a temporary development container
[private]
dev-shell:
    COSIM_ENV=container {{ dev }} --tty bash

# Initialize only source modules referenced by selected resources
[private]
dev-sources *args:
    python3 -m resources.execution sources "$@"

# Initialize gem5-resources for GPU applications and image firmware inputs
[private]
dev-workload-sources:
    if [ ! -e third_party/gem5-resources/.git ]; then git submodule update --init third_party/gem5-resources; fi

# Build QEMU with KVM and vfio-user support
[private]
build-qemu jobs=build_jobs target=host_arch:
    just build-simulator qemu "$1" "--target=qemu-system-$2"

# Build gem5; use jobs=1 if linking is OOM-killed
[private]
build-gem5 jobs=build_jobs *build_args:
    just build-simulator gem5 "$@" --output "${GEM5_BUILD_DIR:-$(python3 -m resources.simulators.cli value gem5 output)}"

# Build rocjitsu with its recipe-defined implementation
[private]
build-rocjitsu jobs=build_jobs *build_args:
    just build-simulator rocjitsu "$@"

# Build the Rust topology launcher
[private]
build-cosim:
    {{ dev }} cargo build --locked --release -p cosim-cli --bins

# Compatibility alias for build-guest-image
[private]
build-image recipe:
    just build-guest-image "$1"

# Compatibility alias for build-workloads
[private]
build-gpu-tests:
    just build-workloads

# Build a GPU application from third_party/gem5-resources/src/gpu
[private]
build-gpu-app name="square": dev-workload-sources
    app_src="$PWD/third_party/gem5-resources/src/gpu/$1"; \
    app_output="$PWD/build/apps/$1"; \
    test -d "$app_src"; \
    mkdir -p "$app_output"; \
    if command -v docker >/dev/null && docker info >/dev/null 2>&1; then \
        docker run --rm -u "$(id -u):$(id -g)" \
            -v "$PWD:$PWD" -w "$app_src" {{ gpu_fs_image }} \
            make -f Makefile.default "BIN_DIR=$app_output"; \
    elif command -v hipcc >/dev/null; then \
        make -C "$app_src" -f Makefile.default "BIN_DIR=$app_output"; \
    else \
        echo "Need Docker or hipcc (ROCm) to build GPU apps" >&2; \
        exit 1; \
    fi; \
    test -f "$app_output/$1.default"

# Inspect the input key or verify a locally built kernel/disk bundle
[private]
image operation *args:
    {{ dev }} scripts/host/cosim-image "$@"

# Launch a YAML topology with the development build
[private]
run-topology-dev topology="resources/machines/single-gpu.yaml" *args:
    {{ dev }} cargo run --locked -q -p cosim-cli -- run "$@"

# Inspect or operate a topology through any cosim subcommand
[private]
run-cli +args:
    {{ dev }} cargo run --locked -q -p cosim-cli -- "$@"

# Compatibility alias for test-rust
[private]
test-cosim *args:
    just test-rust "$@"

# Compatibility alias for test-python
[private]
test-ci:
    just test-python

# Run sessions with real QEMU processes and disk images
[private]
test-cosim-integration:
    {{ dev }} cargo test --locked -p cosim-cli --test sessions -- --ignored --skip vfio_user --skip bounded_memory_pool

# Verify competing sessions against a real, bounded shared-memory filesystem
[private]
test-cosim-memory:
    COSIM_ENV=container {{ dev }} --shm-size 96m cargo test --locked -p cosim-cli --test sessions \
        bounded_memory_pool -- --ignored --test-threads=1

# Run a vHost with a QEMU Device Model built by build-qemu
[private]
test-cosim-vfio-user: dev-workload-sources
    {{ dev }} cargo test --locked -p cosim-cli --test sessions -- --ignored vfio_user

# Verify CI cancellation through the real Rust launcher and QEMU
[private]
test-session-lifecycle: build-cosim
    {{ dev }} python3 -m unittest discover -s scripts/ci -p 'integration_*.py' -v

# Exercise MI300X pool ownership and its GPU_VIPER memory protocol
[private]
test-gem5-mi300x output case="all":
    mkdir -p "$1"
    gem5_output="${GEM5_BUILD_DIR:-$(python3 -m resources.simulators.cli value gem5 output)}"; \
    gem5_binary="$(python3 -m resources.simulators.cli value gem5 binary)"; \
    {{ dev }} --mount "$1" python3 third_party/gem5/tests/mi300x/verify.py --gem5 "$gem5_output/$gem5_binary" --output "$(cd "$1" && pwd)" --case "$2"

# Compatibility alias for check-all
[private]
check: check-all

# Compatibility alias for check-rust
[private]
check-cosim: check-rust

# Compatibility alias for check-guest-image
[private]
check-image recipe:
    just check-guest-image "$1"

# Check Packer HCL and Ansible syntax for one recipe, or all recipes when omitted
[private]
check-image-syntax recipe="":
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -n "${1:-}" ]; then
        {{ dev }} scripts/host/cosim-image validate "$1" --syntax-only
        exit 0
    fi
    found=0
    while IFS=$'\t' read -r id _; do
        [ -n "$id" ] || continue
        found=1
        {{ dev }} scripts/host/cosim-image validate "$id" --syntax-only
    done < <({{ dev }} scripts/host/cosim-image list)
    if [ "$found" -eq 0 ]; then
        echo "check-image-syntax: no image recipes found" >&2
        exit 1
    fi

# Check an uncommitted patch file before creating its signed commit
[private]
check-patch-file patch:
    perl scripts/host/checkpatch.pl --no-signoff --no-tree "$1"

# Run ShellCheck on the shell scripts
[private]
check-shell:
    #!/usr/bin/env bash
    set -euo pipefail
    files=(scripts/host/cosim-image)
    while IFS= read -r -d '' file; do files+=("$file"); done \
        < <(find scripts resources tests -type f -name '*.sh' -print0)
    shellcheck "${files[@]}"

# Check that cosim modprobe commands carry the required amdgpu parameters
[private]
check-modprobe-params:
    bash tests/test_modprobe_params.sh

# Validate the top-level GitHub Actions workflows
[private]
check-workflows:
    actionlint .github/workflows/*.yml

# Check gem5 source regions, or entire explicit files, with its style tool
[private]
[working-directory('third_party/gem5')]
check-gem5-style *files:
    if [ "$#" -gt 0 ]; then python3 util/style.py "$@" </dev/null; else python3 util/style.py -m $(git diff --name-only -- '*.cc' '*.hh' '*.py') </dev/null; fi

# Show the areas, maintainers and collaborators for PATHs
[private]
maint-paths +paths:
    @python3 scripts/host/get_maintainer.py path "$@"

# Show the areas touched by a commit range (default: HEAD~..)
[private]
maint-commits range="HEAD~..":
    @python3 scripts/host/get_maintainer.py commits "$1"

# List all areas with their maintainers and collaborators
[private]
maint-areas:
    @python3 scripts/host/get_maintainer.py areas

# Compatibility alias for docs-all
[private]
docs: docs-all

# Check RST syntax and repository documentation formatting rules
[private]
docs-format:
    docs/scripts/check_format.sh

import 'scripts/ci/ci.just'
