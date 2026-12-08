#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
program="$1"
test_timeout="$2"
share="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
test "$program" = brisc_add
mkdir -p /root/cosim-ci
cc -std=gnu11 -O2 -Wall -Wextra -Werror -I/usr/local/include/tenstorrent \
    "$share/brisc_add.c" -o /root/cosim-ci/brisc_add
sha256sum "$share/brisc_add.c" /root/cosim-ci/brisc_add
timeout --kill-after=10 "$test_timeout" /root/cosim-ci/brisc_add
