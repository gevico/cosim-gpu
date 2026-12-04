#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Runtime guest initialization for MI300X co-simulation.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEVICE_DIR="${COSIM_DEVICE_DIR:-${SCRIPT_DIR}}"
IDENTITY_FILE="${DEVICE_DIR}/device.toml"

read -r VENDOR_HEX DEVICE_HEX < <(python3 - "$IDENTITY_FILE" <<'PYTHON'
import sys
import tomllib

with open(sys.argv[1], "rb") as source:
    pci = tomllib.load(source)["pci"]
print(f"0x{pci['vendor_id']:04x}", f"0x{pci['device_id']:04x}")
PYTHON
)

# Install device IP discovery firmware at runtime before loading amdgpu.
if [ -f "${DEVICE_DIR}/ip_discovery" ]; then
    mkdir -p /usr/lib/firmware/amdgpu
    cp "${DEVICE_DIR}/ip_discovery" /usr/lib/firmware/amdgpu/ip_discovery.bin
fi

# On x86_64, load the legacy VGA ROM at 0xC0000 and verify the PCI option ROM.
if [ "$(uname -m)" = x86_64 ] && [ -f "${DEVICE_DIR}/rom" ]; then
    dd "if=${DEVICE_DIR}/rom" of=/dev/mem bs=1k seek=768 count=128 2>/dev/null
    for device in /sys/bus/pci/devices/*; do
        [ "$(cat "$device/vendor")" = "$VENDOR_HEX" ] || continue
        [ "$(cat "$device/device")" = "$DEVICE_HEX" ] || continue
        if [ -e "$device/rom" ]; then
            (
                trap 'echo 0 > "$device/rom"' EXIT
                echo 1 > "$device/rom"
                cmp "${DEVICE_DIR}/rom" "$device/rom"
                sha256sum "$device/rom"
            )
        fi
    done
fi

AMDGPU_ARGS=(ip_block_mask=0x67 ppfeaturemask=0 dpm=0 audio=0 ras_enable=0 discovery=2)

# Kernel cmdline modprobe.blacklist=amdgpu creates a runtime blacklist that
# causes modprobe to silently skip the module.
rm -f /run/modprobe.d/*blacklist* 2>/dev/null || true

modprobe -v amdgpu "${AMDGPU_ARGS[@]}"

for device in /sys/bus/pci/devices/*; do
    if [ "$(cat "$device/vendor")" = "$VENDOR_HEX" ] &&
       [ "$(cat "$device/device")" = "$DEVICE_HEX" ] &&
       [ -L "$device/driver" ] &&
       [ "$(basename "$(readlink "$device/driver")")" = amdgpu ] &&
       [ -c /dev/kfd ]; then
        exit 0
    fi
done

echo "MI300X PCI device (${VENDOR_HEX}:${DEVICE_HEX})" \
    "did not bind to amdgpu with /dev/kfd" >&2
exit 1
