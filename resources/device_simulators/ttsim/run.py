#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Resolve TT model paths from the workspace."""
import os
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[3]
qemu = root / "build/qemu/qemu-system-x86_64"
os.chdir(root)
os.execv(qemu, [str(qemu), *sys.argv[1:]])
