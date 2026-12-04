# SPDX-License-Identifier: Apache-2.0

"""Transfer recipe-selected simulator builds with verified source and tools."""

import argparse
import errno
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib

from resources.simulators.recipe import host_architecture, load_recipe, relative

ROOT = Path(__file__).resolve().parents[2]


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_identity(
    simulator: str, *, require_checkout: bool = True
) -> dict[str, str]:
    recipe = load_recipe(ROOT, simulator)
    from resources.execution import submodule_paths

    project = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--quiet", "HEAD", "--"], check=True
    )
    modules = submodule_paths(ROOT, [recipe.source])
    source = (
        modules[0] if modules else recipe.source.relative_to(ROOT).as_posix()
    )
    expected = subprocess.check_output(
        [
            "git",
            "-C",
            str(ROOT),
            "rev-parse",
            f"HEAD:{source}",
        ],
        text=True,
    ).strip()
    if modules and require_checkout:
        directory = ROOT / source
        revision = subprocess.check_output(
            ["git", "-C", str(directory), "rev-parse", "HEAD"], text=True
        ).strip()
        subprocess.run(
            ["git", "-C", str(directory), "diff", "--quiet", "HEAD", "--"],
            check=True,
        )
        if revision != expected:
            raise ValueError(
                "simulator checkout differs from the project's gitlink"
            )
    return {"project": project, "simulator": expected}


def image_id(image: str) -> str:
    return subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
    ).strip()


def build_key(
    simulator: str, targets=(), *, require_checkout: bool = True
) -> str:
    import yaml

    recipe = load_recipe(ROOT, simulator)
    identity = source_identity(simulator, require_checkout=require_checkout)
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
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/build.yml").read_text()
    )
    declaration = tomllib.loads((recipe.directory / "recipe.toml").read_text())
    files = [
        ROOT / name
        for name in (
            "scripts/host/dev.sh",
            "scripts/ci/runtime_artifact.py",
            ".gitmodules",
            "resources/simulators/__init__.py",
            "resources/simulators/cli.py",
            "resources/simulators/recipe.py",
            "resources/simulators/builder.py",
        )
    ]
    files += [recipe.build_entry, *recipe.inputs]
    inputs = {
        "simulator": simulator,
        "source": identity["simulator"],
        "architecture": host_architecture(),
        "targets": sorted(set(targets)),
        "image_id": os.environ["COSIM_BUILD_IMAGE_ID"],
        "declaration": {key: declaration[key] for key in ("source", "build")},
        "job": workflow["jobs"]["build-simulators"],
        "workflow_env": workflow.get("env", {}),
        "workflow_defaults": workflow.get("defaults", {}),
        "recipes": {
            "build-simulator": recipes["recipes"]["build-simulator"],
        },
        "assignments": {
            name: recipes["assignments"][name]
            for name in (
                "host_arch_input",
                "host_arch",
                "container_platform",
                "dev",
                "dev_image",
                "COSIM_ENV",
                "COSIM_DEV_IMAGE",
                "COSIM_DEV_PLATFORM",
            )
        },
        "settings": recipes["settings"],
        "files": {str(path.relative_to(ROOT)): sha256(path) for path in files},
        "epoch": os.environ.get("COSIM_SIMULATOR_CACHE_EPOCH", "1"),
        "environment": {
            name: os.environ.get(name)
            for name in (
                "COSIM_HOST_ARCH",
                "COSIM_DEV_PLATFORM",
                "COSIM_ENV",
                "COSIM_DEV_IMAGE",
            )
        },
    }
    return hashlib.sha256(
        json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def build_files(simulator: str, targets=()) -> dict[str, Path]:
    recipe = load_recipe(ROOT, simulator)
    output = recipe.build_directory(recipe.output())
    recorded = json.loads((output / "build-targets.json").read_text())
    paths = recipe.artifact_paths(output, targets)
    if set(recorded) != set(paths):
        raise ValueError(
            "build target manifest differs from declared artifacts"
        )
    return {f"payload/{name}.gz": path for name, path in paths.items()}


def verify_payload(source: Path, manifest: dict) -> None:
    if manifest["version"] != 3 or not manifest["files"]:
        raise ValueError("unsupported runtime artifact")
    for name, digest in manifest["files"].items():
        path = source / relative(name)
        if not path.resolve().is_relative_to(source.resolve()):
            raise ValueError("artifact payload escapes directory")
        if sha256(path) != digest:
            raise ValueError(f"artifact checksum mismatch: {name}")


def _is_shared_library_path(name: str) -> bool:
    path = relative(name)
    return bool(re.search(r"\.so(\.[0-9]+)*$", path.name))


def validate(
    source: Path, simulator: str, image: str, targets=(), *, publication=False
) -> dict:
    manifest = json.loads((source / "manifest.json").read_text())
    require_checkout = not publication
    identity = source_identity(simulator, require_checkout=require_checkout)
    expected = {
        "version": 3,
        "simulator": simulator,
        "build_key": build_key(
            simulator,
            manifest["targets"] if publication else targets,
            require_checkout=require_checkout,
        ),
        "architecture": host_architecture(),
        "image": image,
    }
    if publication:
        expected.update(
            source=identity, run_id=os.environ.get("GITHUB_RUN_ID", "local")
        )
    for key, value in expected.items():
        if manifest[key] != value:
            raise ValueError(f"artifact {key} mismatch")
    if manifest["image_id"] != os.environ.get(
        "COSIM_BUILD_IMAGE_ID", manifest["image_id"]
    ):
        raise ValueError("artifact environment mismatch")
    if manifest["build_source"]["simulator"] != identity["simulator"]:
        raise ValueError(
            "cached binary has a different simulator source revision"
        )
    recipe = load_recipe(ROOT, simulator)
    if publication and not set(targets) <= set(manifest["targets"]):
        raise ValueError("artifact omits requested build targets")
    selected = manifest["targets"] if publication else targets
    required = {
        recipe.binary,
        *selected,
        *(name for name in recipe.files if not name.endswith("/")),
    }
    directories = [name for name in recipe.files if name.endswith("/")]
    shared_libraries = manifest.get("shared_libraries", [])
    if not isinstance(shared_libraries, list) or any(
        not isinstance(item, str) or not _is_shared_library_path(item)
        for item in shared_libraries
    ):
        raise ValueError("invalid artifact shared_libraries list")
    shared_set = set(shared_libraries)
    artifacts = set(manifest["artifacts"])
    if not shared_set <= artifacts:
        raise ValueError("artifact shared_libraries missing from artifacts")
    declared_artifacts = artifacts - shared_set
    if (
        not required <= declared_artifacts
        or any(
            name not in required
            and not any(name.startswith(prefix) for prefix in directories)
            for name in declared_artifacts
        )
        or any(
            not any(name.startswith(prefix) for name in declared_artifacts)
            for prefix in directories
        )
    ):
        raise ValueError("artifact build targets mismatch")
    if set(manifest["files"]) != {f"payload/{name}.gz" for name in artifacts}:
        raise ValueError("artifact payload list mismatch")
    verify_payload(source, manifest)
    return manifest


def package(output: Path, simulator: str, image: str, targets=()) -> None:
    identity = source_identity(simulator)
    environment_id = image_id(image)
    if environment_id != os.environ["COSIM_BUILD_IMAGE_ID"]:
        raise ValueError(
            "development image differs from selected build environment"
        )
    payload = build_files(simulator, targets)
    artifacts = sorted(
        name.removeprefix("payload/").removesuffix(".gz") for name in payload
    )
    recipe = load_recipe(ROOT, simulator)
    declared_fixed = {
        recipe.binary,
        *targets,
        *(name for name in recipe.files if not name.endswith("/")),
    }
    declared_dirs = [name for name in recipe.files if name.endswith("/")]
    shared_libraries = sorted(
        name
        for name in artifacts
        if name not in declared_fixed
        and not any(name.startswith(prefix) for prefix in declared_dirs)
    )
    output.mkdir(parents=True, exist_ok=False)
    for name, path in payload.items():
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as source, gzip.open(
            destination, "wb", compresslevel=1
        ) as stream:
            shutil.copyfileobj(source, stream)
    manifest = {
        "version": 3,
        "simulator": simulator,
        "source": identity,
        "build_source": identity,
        "build_run": os.environ.get("GITHUB_RUN_ID", "local"),
        "build_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "local"),
        "build_key": build_key(simulator, targets),
        "artifacts": artifacts,
        "shared_libraries": shared_libraries,
        "targets": sorted(set(targets)),
        "architecture": host_architecture(),
        "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "local"),
        "image": image,
        "image_id": environment_id,
        "files": {name: sha256(output / name) for name in payload},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def reuse(
    source: Path, output: Path, simulator: str, image: str, targets=()
) -> None:
    manifest = validate(source, simulator, image, targets)
    output.mkdir(parents=True, exist_ok=False)
    for name in manifest["files"]:
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(source / name, destination)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            shutil.copy2(source / name, destination)
    manifest.update(
        source=source_identity(simulator),
        run_id=os.environ.get("GITHUB_RUN_ID", "local"),
        run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", "local"),
    )
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def restore(source: Path, simulator: str, image: str, targets=()) -> None:
    manifest = validate(source, simulator, image, targets, publication=True)
    recipe = load_recipe(ROOT, simulator)
    output = recipe.build_directory(recipe.output(host_architecture()))
    if image_id(image) != manifest["image_id"]:
        raise ValueError(
            "development image differs from the simulator build image"
        )
    data_dirs = [name for name in recipe.files if name.endswith("/")]
    for target in manifest["artifacts"]:
        path = output / relative(target)
        if not path.resolve().is_relative_to(output):
            raise ValueError("artifact destination escapes build directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(
            source / f"payload/{target}.gz", "rb"
        ) as compressed, path.open("wb") as destination:
            shutil.copyfileobj(compressed, destination)
        if any(target.startswith(prefix) for prefix in data_dirs):
            path.chmod(0o644)
        else:
            path.chmod(0o755)
    (output / "build-targets.json").write_text(
        json.dumps(manifest["artifacts"]) + "\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation", choices=("key", "package", "reuse", "restore")
    )
    parser.add_argument("simulator")
    parser.add_argument("paths", type=Path, nargs="*")
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--targets-json")
    args = parser.parse_args()
    if args.targets_json is not None:
        args.target.extend(json.loads(args.targets_json))
    image = os.environ.get("COSIM_DEV_IMAGE", "cosim-dev:local")
    count = {"key": 0, "package": 1, "reuse": 2, "restore": 1}[args.operation]
    if len(args.paths) != count:
        parser.error(f"{args.operation} requires {count} path arguments")
    if args.operation == "key":
        print(build_key(args.simulator, args.target))
    elif args.operation == "package":
        package(args.paths[0], args.simulator, image, args.target)
    elif args.operation == "reuse":
        reuse(*args.paths, args.simulator, image, args.target)
    else:
        restore(args.paths[0], args.simulator, image, args.target)


if __name__ == "__main__":
    main()
