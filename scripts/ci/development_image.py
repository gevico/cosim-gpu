# SPDX-License-Identifier: Apache-2.0

"""Publish one verified development environment shared by all simulators."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from scripts.ci.runtime_artifact import ROOT, image_id, sha256


def key() -> str:
    inputs = {
        name: sha256(ROOT / name)
        for name in (
            "scripts/host/Dockerfile.dev",
            "scripts/host/dev.sh",
            "scripts/ci/development_image.py",
        )
    }
    recipes = json.loads(
        subprocess.check_output(
            [
                "just",
                "--justfile",
                str(ROOT / "justfile"),
                "--dump",
                "--dump-format",
                "json",
            ]
        )
    )
    inputs["recipe"] = recipes["recipes"]["dev-image"]
    inputs["assignments"] = {
        name: recipes["assignments"][name]
        for name in (
            "dev_image",
            "container_platform",
            "host_arch",
            "host_arch_input",
        )
    }
    inputs["image"] = os.environ.get("COSIM_DEV_IMAGE", "cosim-dev:local")
    inputs["epoch"] = os.environ.get("COSIM_ENVIRONMENT_CACHE_EPOCH", "1")
    inputs["platform"] = os.environ.get("COSIM_DEV_PLATFORM", "linux/amd64")
    return hashlib.sha256(
        json.dumps(inputs, sort_keys=True).encode()
    ).hexdigest()


def package(output: Path, image: str) -> None:
    output.mkdir(parents=True, exist_ok=False)
    archive = output / "image.tar.gz"
    with gzip.open(archive, "wb", compresslevel=1) as stream:
        with subprocess.Popen(
            ["docker", "image", "save", image], stdout=subprocess.PIPE
        ) as process:
            shutil.copyfileobj(process.stdout, stream)
            if process.wait() != 0:
                raise RuntimeError("development image save failed")
    manifest = {
        "version": 1,
        "key": key(),
        "image": image,
        "image_id": image_id(image),
        "sha256": sha256(archive),
        "build_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
        "build_run": os.environ.get("GITHUB_RUN_ID", "local"),
        "build_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "local"),
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def restore(source: Path, image: str) -> str:
    manifest = json.loads((source / "manifest.json").read_text())
    if (
        manifest["version"] != 1
        or manifest["key"] != key()
        or manifest["image"] != image
    ):
        raise ValueError("development environment input mismatch")
    archive = source / "image.tar.gz"
    if sha256(archive) != manifest["sha256"]:
        raise ValueError("development image checksum mismatch")
    subprocess.run(
        ["docker", "image", "load", "--input", str(archive)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    if image_id(image) != manifest["image_id"]:
        raise ValueError(
            "loaded development environment differs from the build image"
        )
    return manifest["image_id"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("key", "package", "restore"))
    parser.add_argument("directory", type=Path, nargs="?")
    args = parser.parse_args()
    image = os.environ.get("COSIM_DEV_IMAGE", "cosim-dev:local")
    if args.operation == "key":
        print(key())
    elif args.operation == "package":
        package(args.directory, image)
    else:
        print(restore(args.directory, image))


if __name__ == "__main__":
    main()
