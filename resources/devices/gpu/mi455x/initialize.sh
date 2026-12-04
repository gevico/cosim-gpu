#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Runtime guest initialization for MI455X co-simulation.

set -eu

DEVICE_DIR="${COSIM_DEVICE_DIR:-$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)}"
IDENTITY_FILE="${DEVICE_DIR}/device.toml"

identity="$(python3 - "$IDENTITY_FILE" <<'PYTHON'
import sys
import tomllib
with open(sys.argv[1], "rb") as source:
    pci = tomllib.load(source)["pci"]
print(f"0x{pci['vendor_id']:04x}:0x{pci['device_id']:04x}")
PYTHON
)"
vendor="${identity%:*}"
model="${identity#*:}"

mkdir -p /etc/modprobe.d /usr/lib/firmware/amdgpu
if [ -f "${DEVICE_DIR}/amdgpu.conf" ]; then
    cp "${DEVICE_DIR}/amdgpu.conf" /etc/modprobe.d/99-cosim-device.conf
fi
if [ -f "${DEVICE_DIR}/ip_discovery.bin" ]; then
    cp "${DEVICE_DIR}/ip_discovery.bin" \
        /usr/lib/firmware/amdgpu/ip_discovery.bin
fi
if [ -f "${DEVICE_DIR}/gen_imu_metadata.py" ]; then
    python3 "${DEVICE_DIR}/gen_imu_metadata.py" \
        /usr/lib/firmware/amdgpu/gc_12_1_0_imu.bin
fi

rm -f /run/modprobe.d/*blacklist* 2>/dev/null || true
modprobe amdgpu

for device in /sys/bus/pci/devices/*; do
    if [ "$(cat "$device/vendor")" = "$vendor" ] &&
       [ "$(cat "$device/device")" = "$model" ] &&
       [ -L "$device/driver" ] &&
       [ "$(basename "$(readlink "$device/driver")")" = amdgpu ] &&
       [ -c /dev/kfd ]; then
        exit 0
    fi
done

echo "MI455X PCI device did not bind to amdgpu with /dev/kfd" >&2
exit 1
