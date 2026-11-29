# SPDX-License-Identifier: Apache-2.0
"""Apply the portable host compiler option without overwriting local edits."""
from pathlib import Path
import subprocess


def main():
    root = Path(__file__).resolve().parents[3]
    patch = Path(__file__).with_name("host-march.patch")
    source = root / "third_party/ttsim"
    command = ["git", "-C", str(source), "apply", "--unidiff-zero"]
    applied = subprocess.run(command + ["--reverse", "--check", str(patch)],
                             capture_output=True)
    if applied.returncode == 0:
        return
    subprocess.run(command + ["--check", str(patch)], check=True)
    subprocess.run(command + [str(patch)], check=True)


if __name__ == "__main__":
    main()
