# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from resources.images.errors import ImageError
from resources.images.fingerprint import sha256_file
from resources.images.identity import (
    _input_candidates,
    input_fingerprint,
    missing_recipe_files,
    recipe_source_files,
    reusable_input_issues,
    stage_recipe,
    stage_result_fetch_playbook,
)
from resources.images.recipe import list_recipes, load_recipe
from resources.images.toolchain import (
    ANSIBLE_CORE_VERSION, PACKER_VERSION, Toolchain,
)


WORKSPACE = Path(__file__).resolve().parents[2]


def _copy_recipe_inputs(
    workspace: Path, recipe_id: str, *, include_candidates: bool = False
) -> Path:
    source_recipe = load_recipe(WORKSPACE, recipe_id)
    target = workspace / "resources/images/recipes" / recipe_id
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_recipe.directory, target)
    for path in source_recipe.provision_files.values():
        relative = path.relative_to(WORKSPACE)
        destination = workspace / relative
        if destination.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            shutil.copyfile(path, destination)
        elif include_candidates:
            destination.write_bytes(b"fixture firmware")
    if include_candidates:
        recipe = load_recipe(workspace, recipe_id)
        for _, path in _input_candidates(workspace, recipe):
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            source = WORKSPACE / path.relative_to(workspace)
            if source.is_file():
                shutil.copyfile(source, path)
            else:
                path.write_bytes(b"fixture firmware")
    return target


def _discover_recipe(distribution: str | None = None) -> str:
    for identifier in list_recipes(WORKSPACE):
        recipe = load_recipe(WORKSPACE, identifier)
        if distribution is None or recipe.distribution == distribution:
            return identifier
    raise AssertionError(f"no image recipe found for {distribution!r}")


class ReusableImageInputTests(unittest.TestCase):
    def test_cmodel_commits_and_ci_runs_preserve_the_image_key(self):
        recipe_id = _discover_recipe()
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            shutil.copytree(WORKSPACE / "resources/images/packer",
                            workspace / "resources/images/packer")
            _copy_recipe_inputs(workspace, recipe_id, include_candidates=True)
            subprocess.run(
                ["git", "init", "--quiet"], cwd=workspace, check=True
            )
            recipe = load_recipe(workspace, recipe_id)
            cmodel = workspace / "third_party/gem5/src/gpu-compute/model.cc"
            cmodel.parent.mkdir(parents=True)
            cmodel.write_text("model version 1\n")
            subprocess.run(["git", "add", "."], cwd=workspace, check=True)
            commit = ["git", "-c", "user.name=Fixture", "-c",
                      "user.email=fixture@example.invalid", "commit", "--quiet"]
            subprocess.run([*commit, "-m", "initial inputs"],
                           cwd=workspace, check=True)
            old_head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=workspace, text=True
            ).strip()
            tools = Toolchain(
                workspace / "qemu", recipe.architecture, workspace / "qemu-img",
                "fixture QEMU", "0" * 64, "fixture qemu-img", "1" * 64,
            )
            with patch.dict(os.environ, {
                "GITHUB_RUN_ID": "10", "GITHUB_SHA": old_head,
            }):
                first = input_fingerprint(workspace, recipe, tools)
            cmodel.write_text("model version 2\n")
            subprocess.run([*commit, "-am", "change only CModel"],
                           cwd=workspace, check=True)
            new_head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=workspace, text=True
            ).strip()
            self.assertNotEqual(old_head, new_head)
            with patch.dict(os.environ, {
                "GITHUB_RUN_ID": "11", "GITHUB_SHA": new_head,
            }):
                second = input_fingerprint(workspace, recipe, tools)
            self.assertEqual(first["input_key"], second["input_key"])
            extra = recipe.directory / "extra-runtime-note.txt"
            extra.write_text("runtime-only file outside provision.files\n")
            self.assertEqual(
                second["input_key"],
                input_fingerprint(workspace, recipe, tools)["input_key"],
            )
            with recipe.playbook_file.open("a") as source:
                source.write("\n# changed image provisioning\n")
            self.assertNotEqual(
                second["input_key"],
                input_fingerprint(workspace, recipe, tools)["input_key"],
            )

    def test_recipe_sources_exclude_deleted_worktree_files(self):
        recipe_id = _discover_recipe()
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            relative_recipe = Path("resources/images/recipes") / recipe_id
            recipe_directory = _copy_recipe_inputs(workspace, recipe_id)
            deleted = recipe_directory / "deleted-input.txt"
            deleted.write_text("tracked then deleted\n", encoding="utf-8")
            subprocess.run(
                ["git", "init", "--quiet"], cwd=workspace, check=True
            )
            subprocess.run(
                ["git", "add", str(relative_recipe)],
                cwd=workspace,
                check=True,
            )
            deleted.unlink()
            recipe = load_recipe(workspace, recipe_id)

            sources = recipe_source_files(workspace, recipe)

            self.assertTrue(sources)
            self.assertNotIn(deleted, [path for _, path in sources])
            for _, path in sources:
                self.assertTrue(
                    path.is_file(), f"missing recipe source: {path}"
                )

    def test_staging_snapshots_local_and_external_inputs_for_builds(self):
        recipe_id = _discover_recipe("ubuntu")
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            relative_recipe = Path("resources/images/recipes") / recipe_id
            recipe_directory = _copy_recipe_inputs(workspace, recipe_id)
            (recipe_directory / ".gitignore").write_text(
                "ignored-input.txt\n", encoding="utf-8"
            )
            subprocess.run(
                ["git", "init", "--quiet"], cwd=workspace, check=True
            )
            subprocess.run(
                ["git", "add", str(relative_recipe)],
                cwd=workspace,
                check=True,
            )
            untracked = recipe_directory / "local-input.txt"
            untracked.write_text("untracked input\n", encoding="utf-8")
            external = workspace / "resources/shared-input.txt"
            external.parent.mkdir(parents=True, exist_ok=True)
            external.write_text("external input\n", encoding="utf-8")
            (recipe_directory / "ignored-input.txt").write_text(
                "ignored input\n", encoding="utf-8"
            )

            declaration = recipe_directory / "recipe.toml"
            declaration.write_text(
                declaration.read_text().replace(
                    "[provision.files]",
                    '[provision.files]\nlocal_input = "'
                    + (relative_recipe / "local-input.txt").as_posix()
                    + '"\nexternal_input = "resources/shared-input.txt"',
                )
            )
            recipe = load_recipe(workspace, recipe_id)
            paths = {
                relative
                for relative, _ in recipe_source_files(workspace, recipe)
            }

            self.assertIn(untracked.relative_to(workspace).as_posix(), paths)
            self.assertNotIn(
                (recipe_directory / "ignored-input.txt")
                .relative_to(workspace)
                .as_posix(),
                paths,
            )
            staging = workspace / "build/staging"
            staged = stage_recipe(workspace, recipe, staging)

            self.assertTrue((staged.directory / "local-input.txt").is_file())
            self.assertFalse((staged.directory / "ignored-input.txt").exists())
            self.assertTrue(staged.playbook_file.is_file())
            staged_external = staged.provision_files["external_input"]
            self.assertTrue(staged_external.is_relative_to(staging.resolve()))
            self.assertEqual(
                staged_external.relative_to(staging.resolve()).as_posix(),
                "resources/shared-input.txt",
            )
            self.assertEqual(
                staged_external.read_text(encoding="utf-8"),
                "external input\n",
            )
            staged_task = staged.provision_files["serial_console"]
            self.assertTrue(staged_task.is_relative_to(staging.resolve()))
            original_task = staged_task.read_text(encoding="utf-8")

            # Workspace edits after staging must not mutate the snapshot.
            external.write_text("mutated after staging\n", encoding="utf-8")
            recipe.provision_files["serial_console"].write_text(
                "# mutated shared task\n", encoding="utf-8"
            )
            self.assertEqual(
                staged_external.read_text(encoding="utf-8"),
                "external input\n",
            )
            self.assertEqual(
                staged_task.read_text(encoding="utf-8"),
                original_task,
            )

    def test_staging_rejects_escapes_and_allows_unbuilt_qemu_validation(self):
        recipe_id = _discover_recipe("openruyi")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            workspace = root / "workspace"
            outside = root / "outside.yml"
            outside.write_text("- name: escaped\n", encoding="utf-8")
            shutil.copytree(
                WORKSPACE / "resources/images/packer",
                workspace / "resources/images/packer",
            )
            recipe_directory = _copy_recipe_inputs(workspace, recipe_id)
            shutil.rmtree(workspace / "build/qemu", ignore_errors=True)
            recipe = load_recipe(workspace, recipe_id)
            staging = workspace / "build/staging"
            self.assertFalse(
                recipe.provision_files["efi_firmware_code"].exists()
            )

            # Unbuilt QEMU firmware files block strict build staging, while
            # validation staging still snapshots every existing shared task.
            with self.assertRaisesRegex(ImageError, "missing image input"):
                stage_recipe(workspace, recipe, staging)
            staged = stage_recipe(
                workspace, recipe, staging, require_inputs=False
            )
            self.assertTrue(
                staged.provision_files["serial_console"].is_relative_to(
                    staging.resolve()
                )
            )
            self.assertFalse(
                staged.provision_files["efi_firmware_code"].is_file()
            )

            # A symlink escaping the workspace must fail both checks.
            escaped = workspace / "resources/images/tasks/escaped.yml"
            escaped.symlink_to(outside)
            declaration = recipe_directory / "recipe.toml"
            declaration.write_text(
                declaration.read_text().replace(
                    "[provision.files]",
                    '[provision.files]\nescaped = '
                    '"resources/images/tasks/escaped.yml"',
                )
            )
            escaped_recipe = load_recipe(workspace, recipe_id)
            self.assertTrue(
                any(
                    "escapes workspace" in item
                    for item in missing_recipe_files(workspace, escaped_recipe)
                )
            )
            with self.assertRaisesRegex(ImageError, "escapes workspace"):
                stage_recipe(
                    workspace, escaped_recipe, staging, require_inputs=False
                )

    def test_shared_task_changes_invalidate_only_consuming_recipes(self):
        recipes_by_distro = {
            distro: _discover_recipe(distro)
            for distro in ("ubuntu", "openruyi")
        }
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            shutil.copytree(
                WORKSPACE / "resources/images/packer",
                workspace / "resources/images/packer",
            )
            loaded = {}
            tools = {}
            for distro, recipe_id in recipes_by_distro.items():
                _copy_recipe_inputs(
                    workspace, recipe_id, include_candidates=True
                )
                recipe = load_recipe(workspace, recipe_id)
                loaded[distro] = recipe
                tools[distro] = Toolchain(
                    workspace / f"qemu-{recipe.architecture}",
                    recipe.architecture,
                    workspace / "qemu-img",
                    "fixture QEMU",
                    "0" * 64,
                    "fixture qemu-img",
                    "1" * 64,
                )
            staged_fetch = stage_result_fetch_playbook(
                workspace, workspace / "build/fetch-stage"
            )
            original_fetch = staged_fetch.read_text(encoding="utf-8")

            for relative, affected in (
                ("resources/images/tasks/disable-periodic-apt.yml", {"ubuntu"}),
                (
                    "resources/images/tasks/serial-console.yml",
                    {"ubuntu", "openruyi"},
                ),
                (
                    "resources/images/ansible/fetch-results.yml",
                    {"ubuntu", "openruyi"},
                ),
            ):
                before = {
                    distro: input_fingerprint(
                        workspace, loaded[distro], tools[distro]
                    )
                    for distro in loaded
                }
                with (workspace / relative).open("a", encoding="utf-8") as out:
                    out.write(f"\n# touch {relative}\n")
                for distro, recipe in loaded.items():
                    after = input_fingerprint(workspace, recipe, tools[distro])
                    issues = reusable_input_issues(
                        workspace, recipe, before[distro]["inputs"]
                    )
                    if distro in affected:
                        self.assertNotEqual(
                            before[distro]["input_key"], after["input_key"]
                        )
                        self.assertEqual(
                            issues, [f"image input changed: {relative}"]
                        )
                    else:
                        self.assertEqual(
                            before[distro]["input_key"], after["input_key"]
                        )
                        self.assertEqual(issues, [])

            self.assertEqual(
                staged_fetch.read_text(encoding="utf-8"), original_fetch
            )

    def test_removed_recipe_file_invalidates_a_previous_bundle(self):
        recipe = load_recipe(WORKSPACE, _discover_recipe("ubuntu"))
        files = {}
        for _, path in _input_candidates(WORKSPACE, recipe):
            resolved = path.resolve()
            if resolved.is_file():
                files[resolved.relative_to(WORKSPACE).as_posix()] = (
                    sha256_file(resolved)
                )
        stored = {
            "schema": 1,
            "recipe": recipe.identifier,
            "base": {
                "url": recipe.base_url,
                "sha256": recipe.base_sha256,
                "format": recipe.base_format,
            },
            "epoch": os.environ.get("COSIM_IMAGE_CACHE_EPOCH", "1"),
            "toolchain": {
                "packer": PACKER_VERSION,
                "ansible_core": ANSIBLE_CORE_VERSION,
            },
            "files": files,
        }
        baseline_issues = reusable_input_issues(WORKSPACE, recipe, stored)

        removed_path = "resources/images/packer/removed-template.pkr.hcl"
        stored["files"][removed_path] = "0" * 64

        issues = reusable_input_issues(WORKSPACE, recipe, stored)
        self.assertEqual(
            issues,
            [*baseline_issues, f"image input removed: {removed_path}"],
        )


if __name__ == "__main__":
    unittest.main()
