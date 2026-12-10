#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

program="$1"
test_timeout="$2"
share="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export TMPDIR=/root/cosim-ci/scratch
mkdir -p "$TMPDIR"
trap 'dmesg' EXIT

test -d /sys/module/amdgpu
test -c /dev/kfd
compgen -G '/dev/dri/renderD*' >/dev/null
timeout --kill-after=10 120 rocminfo 2>&1 | tee /root/cosim-ci/rocminfo.log
grep -Eq "Name:[[:space:]]+${COSIM_TEST_GPU_ISA}([[:space:]]|$)" \
    /root/cosim-ci/rocminfo.log
hipcc --version

cp -r "$share/kernels" "$share/common" /root/cosim-ci/
cp "$share/Makefile" /root/cosim-ci/
cd /root/cosim-ci
timeout --kill-after=10 300 make -j1 "BUILDDIR=build" \
    "HIPFLAGS=$COSIM_TEST_HIPFLAGS" "build/$program"
sha256sum "kernels/hip/$program.cpp" "build/$program"
timeout --kill-after=10 "$test_timeout" "./build/$program"
