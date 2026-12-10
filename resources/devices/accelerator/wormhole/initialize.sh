#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
modprobe tenstorrent
test -c /dev/tenstorrent/0
lspci -nnk -d 1e52:401e
