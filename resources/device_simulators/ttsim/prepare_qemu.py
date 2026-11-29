# SPDX-License-Identifier: Apache-2.0
"""Apply the pinned upstream TT PCI model without overwriting local edits."""
from pathlib import Path
import subprocess
import shutil


def main():
    root = Path(__file__).resolve().parents[3]
    patch = Path(__file__).with_name("qemu-ttsim.patch")
    source = root / "third_party/qemu"
    command = ["git", "-C", str(source), "apply", "--unidiff-zero"]
    upstream = root / "third_party/ttsim-qemu/hw/misc/ttsim.c"
    target = source / "hw/misc/ttsim.c"
    if not target.exists():
        shutil.copyfile(upstream, target)
    applied = subprocess.run(command + ["--reverse", "--check", str(patch)],
                             capture_output=True)
    if applied.returncode == 0:
        return
    subprocess.run(command + ["--check", str(patch)], check=True)
    subprocess.run(command + [str(patch)], check=True)


if __name__ == "__main__":
    main()
