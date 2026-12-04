# SPDX-License-Identifier: Apache-2.0
#
# CI workflow plumbing recipes imported by the top-level justfile.
# Marked [private] so `just --list` stays focused on developer tasks.

# Prepare a CI host and build the pinned QEMU, including image tools
[private]
ci-build-qemu target=host_arch:
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends build-essential ninja-build pkg-config python3-venv python3-pip libglib2.0-dev libpixman-1-dev libslirp-dev libfdt-dev libjson-c-dev libcmocka-dev zlib1g-dev
    git config --global url."https://github.com/".insteadOf "git@github.com:"
    python3 -m resources.execution sources --simulator qemu
    COSIM_ENV=host just build-qemu {{ build_jobs }} "$1"

# Prepare disk capacity and minimal host tools on a disposable CI runner
[private]
ci-prepare-image-host recipe:
    #!/usr/bin/env bash
    set -euo pipefail
    bash scripts/ci/prepare_image_host.sh "$1"

# Transfer the shared development environment once per CI job
[private]
ci-environment operation *args:
    python3 -m scripts.ci.development_image "$@"

# Wait for regression-selected runtimes without delaying image preparation
[private]
ci-select-runtimes regressions selection *args:
    python3 -m scripts.ci.plan wait "$1" "$2" "${@:3}"

# Restore the verified selected runtimes
[private]
ci-restore-runtimes regressions source selection *args:
    python3 -m scripts.ci.plan restore "$1" "$2" "$3" "${@:4}"

# Transfer or inspect a simulator build and its exact development environment
[private]
ci-runtime operation simulator *args:
    python3 -m scripts.ci.runtime_artifact "$1" "$2" "${@:3}"

# Find a retained image from the same source repository and branch
[private]
ci-find-image-artifact key record recipe:
    python3 -m scripts.ci.image_artifact find "$1" "$2" --recipe "$3"

# Publish a fully verified downloaded image into the build output directory
[private]
ci-adopt-image-artifact source output key recipe:
    {{ dev }} python3 -m scripts.ci.image_artifact adopt "$1" "$2" "$3" --recipe "$4"

# Remove only the failed download directory recorded by artifact selection
[private]
ci-discard-image-download record:
    python3 -m scripts.ci.image_artifact discard "$1"

# Run host model checks declared by the selected regression devices
[private]
test-regression-models regressions:
    python3 -m scripts.ci.plan check-regression "$1"

# Exercise image selection and isolation against actual published artifacts
[private]
test-image-artifact key output recipe:
    python3 -m scripts.ci.verify_image_artifact "$1" "$2" --recipe "$3"

# Check cache invalidation, corruption rejection and original provenance
[private]
test-runtime-artifact simulator source output *args:
    python3 -m scripts.ci.verify_runtime_artifact "$1" "$2" "$3" "${@:4}"
