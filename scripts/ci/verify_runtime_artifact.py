# SPDX-License-Identifier: Apache-2.0

import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile

from scripts.ci.runtime_artifact import reuse, verify_payload


def check(simulator: str, source: Path, publication: Path, targets=()) -> None:
    original = json.loads((source / "manifest.json").read_text())
    published = json.loads((publication / "manifest.json").read_text())
    verify_payload(publication, published)
    for field in (
        "build_source",
        "build_run",
        "build_attempt",
        "build_key",
        "image_id",
        "files",
    ):
        if published[field] != original[field]:
            raise AssertionError(f"publication changed original {field}")
    image = original["image"]
    with tempfile.TemporaryDirectory(
        prefix="runtime-integrity-", dir=source.parent
    ) as name:
        directory = Path(name)
        previous = os.environ.get("COSIM_SIMULATOR_CACHE_EPOCH")
        try:
            os.environ["COSIM_SIMULATOR_CACHE_EPOCH"] = (
                previous or "1"
            ) + "-check"
            try:
                reuse(
                    source,
                    directory / "different-inputs",
                    simulator,
                    image,
                    targets,
                )
            except ValueError as error:
                if "build_key" not in str(error):
                    raise
            else:
                raise AssertionError("different build inputs reused the cache")
        finally:
            if previous is None:
                os.environ.pop("COSIM_SIMULATOR_CACHE_EPOCH", None)
            else:
                os.environ["COSIM_SIMULATOR_CACHE_EPOCH"] = previous
        invalid = directory / "invalid"
        shutil.copytree(source, invalid)
        payload = next(iter(original["files"]))
        path = invalid / payload
        with path.open("r+b") as stream:
            stream.truncate(path.stat().st_size - 1)
        destination = directory / "invalid-publication"
        try:
            reuse(invalid, destination, simulator, image, targets)
        except ValueError as error:
            if "checksum mismatch" not in str(error):
                raise
        else:
            raise AssertionError("a corrupted runtime was accepted")
        if destination.exists():
            raise AssertionError("corrupt inputs published a partial artifact")
    print(json.dumps({"status": "PASS", "build_key": original["build_key"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Verify cache gates with actual build artifacts"
    )
    parser.add_argument("simulator")
    parser.add_argument("source", type=Path)
    parser.add_argument("publication", type=Path)
    parser.add_argument("--targets-json", default="[]")
    args = parser.parse_args()
    check(
        args.simulator,
        args.source.resolve(),
        args.publication.resolve(),
        json.loads(args.targets_json),
    )
