#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""Run gem5 MI300X host-side model verification for the selected device."""

import json
import os
from pathlib import Path
import subprocess
import sys


def main() -> None:
    device = json.loads(os.environ["COSIM_DEVICE_CONTEXT"])
    output = Path("artifacts/regression/model") / device["id"]
    output.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "third_party/gem5/tests/mi300x/verify.py",
            "--gem5",
            device["program"]["binary"],
            "--output",
            str(output),
            "--case",
            "all",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
