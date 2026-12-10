# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path
import shutil
import sys
from dataclasses import replace

from .errors import ImageError
from .fingerprint import digest_json, sha256_file
from .recipe import ImageRecipe
from .toolchain import (
    ANSIBLE_REQUIREMENTS,
    PACKER_ROOT,
    RESULT_FETCH_PLAYBOOK,
    ANSIBLE_CORE_VERSION,
    PACKER_VERSION,
    Toolchain,
)


def input_fingerprint(
    workspace: Path,
    recipe: ImageRecipe,
    tools: Toolchain,
) -> dict:
    files = input_files(workspace, recipe)
    file_hashes = {
        path.relative_to(workspace).as_posix(): sha256_file(path)
        for path in files
    }
    inputs = {
        "schema": 1,
        "recipe": recipe.identifier,
        "base": {
            "url": recipe.base_url,
            "sha256": recipe.base_sha256,
            "format": recipe.base_format,
        },
        "files": file_hashes,
        "toolchain": {
            "packer": PACKER_VERSION,
            "ansible_core": ANSIBLE_CORE_VERSION,
            "qemu": tools.qemu_version,
            "qemu_architecture": tools.qemu_architecture,
            "qemu_sha256": tools.qemu_sha256,
            "qemu_img": tools.qemu_img_version,
            "qemu_img_sha256": tools.qemu_img_sha256,
            "python": sys.version.split()[0],
        },
        "epoch": os.environ.get("COSIM_IMAGE_CACHE_EPOCH", "1"),
    }
    return {"inputs": inputs, "input_key": digest_json(inputs)}


def input_files(workspace: Path, recipe: ImageRecipe) -> list[Path]:
    files = [path for _, path in _input_candidates(workspace, recipe)]
    for path in files:
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            raise ImageError(f"image input escapes workspace: {path}")
        if not resolved.is_file():
            raise ImageError(f"missing image input: {path}")
    return sorted(set(path.resolve() for path in files))


def reusable_input_issues(
    workspace: Path,
    recipe: ImageRecipe,
    stored: object,
) -> list[str]:
    if not isinstance(stored, dict):
        return ["image manifest has no input record"]
    issues = []
    if stored.get("schema") != 1 or stored.get("recipe") != recipe.identifier:
        issues.append("recipe identity changed")
    expected_base = {
        "url": recipe.base_url,
        "sha256": recipe.base_sha256,
        "format": recipe.base_format,
    }
    if stored.get("base") != expected_base:
        issues.append("base image identity changed")
    if stored.get("epoch") != os.environ.get("COSIM_IMAGE_CACHE_EPOCH", "1"):
        issues.append("image build epoch changed")
    toolchain = stored.get("toolchain")
    if (
        not isinstance(toolchain, dict)
        or toolchain.get("packer") != PACKER_VERSION
        or toolchain.get("ansible_core") != ANSIBLE_CORE_VERSION
    ):
        issues.append("pinned image provisioning tool versions changed")
    stored_files = stored.get("files")
    if not isinstance(stored_files, dict):
        return issues + ["image manifest has no input file hashes"]
    current_files = set()
    for name, path in _input_candidates(workspace, recipe):
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            issues.append(f"image input escapes workspace ({name}): {path}")
            continue
        relative = resolved.relative_to(workspace).as_posix()
        current_files.add(relative)
        if not resolved.is_file():
            issues.append(f"missing image input ({name}): {path}")
            continue
        expected_hash = stored_files.get(relative)
        if expected_hash != sha256_file(resolved):
            issues.append(f"image input changed: {relative}")
    for removed in sorted(set(stored_files) - current_files):
        issues.append(f"image input removed: {removed}")
    return issues


_IMAGE_MODULES = (
    ("image builder", "resources/images/builder.py"),
    ("recipe loader", "resources/images/recipe.py"),
    ("process runner", "resources/images/process.py"),
    ("toolchain manager", "resources/images/toolchain.py"),
    ("bundle manager", "resources/images/bundle.py"),
    ("image errors", "resources/images/errors.py"),
    ("fingerprint helper", "resources/images/fingerprint.py"),
    ("identity helper", "resources/images/identity.py"),
    ("image CLI", "resources/images/cli.py"),
)


def _input_candidates(
    workspace: Path,
    recipe: ImageRecipe,
) -> list[tuple[str, Path]]:
    shared_directories = [workspace / PACKER_ROOT]
    candidates = [
        (path.relative_to(workspace).as_posix(), path)
        for directory in shared_directories
        for path in directory.rglob("*")
        if path.is_file()
    ]
    candidates.extend([
        ("resources/images/requirements.txt", workspace / ANSIBLE_REQUIREMENTS),
        (RESULT_FETCH_PLAYBOOK.as_posix(), workspace / RESULT_FETCH_PLAYBOOK),
        *((name, workspace / name) for _, name in _IMAGE_MODULES),
        *recipe_source_files(workspace, recipe),
        *recipe.provision_files.items(),
    ])
    return candidates


def missing_inputs(workspace: Path, recipe: ImageRecipe) -> list[str]:
    sources: list[tuple[str, Path]] = [
        ("Packer templates", workspace / PACKER_ROOT),
        ("result fetch playbook", workspace / RESULT_FETCH_PLAYBOOK),
        ("Ansible requirements", workspace / ANSIBLE_REQUIREMENTS),
        *((label, workspace / name) for label, name in _IMAGE_MODULES),
        ("recipe playbook", recipe.playbook_file),
        ("recipe metadata", recipe.recipe_file),
        *recipe.provision_files.items(),
    ]
    missing = []
    for label, path in sources:
        if label == "Packer templates":
            if not path.is_dir():
                missing.append(f"{label}: {path}")
            elif not path.resolve().is_relative_to(workspace):
                missing.append(f"input escapes workspace ({label}): {path}")
            continue
        if not path.is_file():
            missing.append(f"{label}: {path}")
            continue
        if not path.resolve().is_relative_to(workspace):
            missing.append(f"input escapes workspace ({label}): {path}")
    return missing


def missing_recipe_files(workspace: Path, recipe: ImageRecipe) -> list[str]:
    workspace = workspace.resolve()
    qemu_build = (workspace / "build/qemu").resolve()
    required = [
        workspace / PACKER_ROOT / "qemu.pkr.hcl",
        workspace / RESULT_FETCH_PLAYBOOK,
        workspace / ANSIBLE_REQUIREMENTS,
        recipe.recipe_file,
        recipe.playbook_file,
        *(workspace / name for _, name in _IMAGE_MODULES),
    ]
    missing = []
    for path in required:
        if not path.is_file():
            missing.append(str(path))
        elif not path.resolve().is_relative_to(workspace):
            missing.append(f"input escapes workspace: {path}")
    for path in recipe.provision_files.values():
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            missing.append(f"input escapes workspace: {path}")
        elif not resolved.is_file() and not resolved.is_relative_to(qemu_build):
            missing.append(str(path))
    return missing


def recipe_source_files(
    workspace: Path,
    recipe: ImageRecipe,
) -> list[tuple[str, Path]]:
    # Provisioning inputs are explicit; regression profiles and guest test setup
    # are runtime dependencies and must not invalidate a built image.
    workspace = workspace.resolve()
    recipe_directory = recipe.directory.resolve()
    paths = {recipe.recipe_file, recipe.playbook_file}
    paths.update(
        path
        for path in recipe.provision_files.values()
        if path.resolve().is_relative_to(recipe_directory)
    )
    return [
        (path.resolve().relative_to(workspace).as_posix(), path)
        for path in sorted(paths)
    ]


def stage_recipe(
    workspace: Path,
    recipe: ImageRecipe,
    destination: Path,
    *,
    require_inputs: bool = True,
) -> ImageRecipe:
    workspace = workspace.resolve()
    recipe_directory = recipe.directory.resolve()
    recipe_root = recipe_directory.relative_to(workspace)
    destination = destination.resolve()
    if destination == workspace or workspace.is_relative_to(destination):
        raise ImageError(f"unsafe staging destination: {destination}")
    shutil.rmtree(destination, ignore_errors=True)
    staged_directory = destination / recipe_root
    staged_directory.mkdir(parents=True)
    staged_files: dict[Path, Path] = {}

    def copy_input(label: str, path: Path, *, required: bool) -> Path:
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            raise ImageError(
                f"image input escapes workspace ({label}): {path}"
            )
        if not resolved.is_file():
            if required:
                raise ImageError(f"missing image input ({label}): {path}")
            return path
        if resolved not in staged_files:
            target = destination / resolved.relative_to(workspace)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resolved, target)
            staged_files[resolved] = target.resolve()
        return staged_files[resolved]

    staged_recipe_file = copy_input(
        "recipe metadata", recipe.recipe_file, required=True
    )
    staged_playbook_file = copy_input(
        "recipe playbook", recipe.playbook_file, required=True
    )
    staged_provision_files = {
        name: copy_input(name, path, required=require_inputs)
        for name, path in recipe.provision_files.items()
    }

    return replace(
        recipe,
        directory=staged_directory.resolve(),
        recipe_file=staged_recipe_file,
        playbook_file=staged_playbook_file,
        provision_files=staged_provision_files,
    )


def stage_result_fetch_playbook(workspace: Path, destination: Path) -> Path:
    workspace = workspace.resolve()
    destination = destination.resolve()
    source = (workspace / RESULT_FETCH_PLAYBOOK).resolve()
    if not source.is_relative_to(workspace):
        raise ImageError(
            f"result fetch playbook escapes workspace: {RESULT_FETCH_PLAYBOOK}"
        )
    if not source.is_file():
        raise ImageError(
            "missing result fetch playbook: "
            f"{workspace / RESULT_FETCH_PLAYBOOK}"
        )
    target = destination / source.relative_to(workspace)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target.resolve()
