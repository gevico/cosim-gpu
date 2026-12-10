# SPDX-License-Identifier: Apache-2.0

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from resources.images import builder
from resources.images.errors import ImageError
from resources.images.recipe import list_recipes, load_recipe
from resources.images.toolchain import (
    ANSIBLE_CORE_VERSION,
    IMAGE_TOOL_DIR,
    PACKER_VERSION,
)
from resources.regression import list_regressions, load_regression
from scripts.ci.runtime_artifact import ROOT

SERIAL_CONSOLE_TASK = "resources/images/tasks/serial-console.yml"
DEFER_DRIVERS_TASK = "resources/images/tasks/defer-drivers.yml"
DISABLE_PERIODIC_APT_TASK = "resources/images/tasks/disable-periodic-apt.yml"
RESULT_FETCH_PLAYBOOK = "resources/images/ansible/fetch-results.yml"
PROVISION_FILE_REF = re.compile(
    r"^\{\{\s*cosim_provision_files\.([A-Za-z0-9_]+)\s*\}\}$"
)


def recipe_tasks(recipe):
    playbook = yaml.safe_load(recipe.playbook_file.read_text(encoding="utf-8"))
    return playbook[0]["tasks"]


def imported_task_paths(recipe):
    entries = {}
    for task in recipe_tasks(recipe):
        target = task.get("ansible.builtin.import_tasks")
        if not isinstance(target, str):
            continue
        match = PROVISION_FILE_REF.match(target.strip())
        if not match:
            continue
        alias = match.group(1)
        if alias in recipe.provision_files:
            relative = (
                recipe.provision_files[alias]
                .resolve()
                .relative_to(ROOT)
                .as_posix()
            )
            entries[relative] = task
    return entries


class GuestProvisioningTests(unittest.TestCase):
    def test_guest_build_directory_matches_the_makefile_targets(self):
        script = (ROOT / "tests/recipes/hip/run.sh").read_text()
        self.assertIn('make -j1 "BUILDDIR=build"', script)
        hip_entry = (ROOT / "tests/recipes/hip/run.sh").resolve()
        hip_regressions = [
            load_regression(ROOT, name)
            for name in list_regressions(ROOT)
            if load_regression(ROOT, name).entry.resolve() == hip_entry
        ]
        self.assertTrue(hip_regressions, "expected at least one HIP regression")
        programs = sorted(
            {
                item["name"]
                for profile in hip_regressions
                for item in profile.workloads
            }
        )
        for program in programs:
            with self.subTest(program=program):
                result = subprocess.run(
                    [
                        "make",
                        "--question",
                        "-C",
                        str(ROOT / "tests"),
                        "BUILDDIR=build",
                        f"build/{program}",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertIn(
                    result.returncode,
                    (0, 1),
                    f"make could not resolve build/{program}: {result.stderr}",
                )

    def test_all_image_recipes_reuse_shared_tasks_without_cross_recipe_files(
        self,
    ):
        recipes = list_recipes(ROOT)
        self.assertTrue(recipes, "expected at least one OS image recipe")
        recipes_root = (ROOT / "resources/images/recipes").resolve()
        for identifier in recipes:
            with self.subTest(recipe=identifier):
                recipe = load_recipe(ROOT, identifier)
                for name, path in recipe.provision_files.items():
                    resolved = path.resolve()
                    if resolved.is_relative_to(recipes_root):
                        self.assertTrue(
                            resolved.is_relative_to(recipe.directory.resolve()),
                            f"recipe {identifier} must not reference another "
                            f"recipe's file via provision.files.{name}: {path}",
                        )
                imports = imported_task_paths(recipe)
                expected_tasks = [SERIAL_CONSOLE_TASK]
                if recipe.distribution == "ubuntu":
                    expected_tasks.append(DISABLE_PERIODIC_APT_TASK)
                for relative_path in expected_tasks:
                    self.assertIn(relative_path, imports)
                self.assertFalse(
                    any(
                        "ansible.builtin.fetch" in task
                        for task in recipe_tasks(recipe)
                    ),
                    f"recipe {identifier} should rely on built-in "
                    f"{RESULT_FETCH_PLAYBOOK} instead of manual fetch tasks",
                )
                copy_destinations = {
                    task["ansible.builtin.copy"]["dest"]
                    for task in recipe_tasks(recipe)
                    if "ansible.builtin.copy" in task
                    and "dest" in task["ansible.builtin.copy"]
                }
                for dest in copy_destinations:
                    self.assertFalse(
                        dest.startswith("/etc/modprobe.d/")
                        and "blacklist" in dest,
                        f"recipe {identifier} should use {DEFER_DRIVERS_TASK} "
                        f"instead of writing {dest} directly",
                    )
                if recipe.software == "rocm":
                    self.assertIn(DEFER_DRIVERS_TASK, imports)
                    defer_task = imports[DEFER_DRIVERS_TASK]
                    drivers = defer_task.get("vars", {}).get(
                        "cosim_deferred_drivers", []
                    )
                    self.assertIn("amdgpu", drivers)
                if (
                    recipe.distribution == "ubuntu"
                    and recipe.software == "rocm"
                ):
                    self.assertIn(
                        "/etc/profile.d/cosim-rocm.sh", copy_destinations
                    )
                    self.assertIn(
                        "/etc/ld.so.conf.d/cosim-rocm.conf", copy_destinations
                    )

    def test_shared_task_definitions_implement_expected_contracts(self):
        serial = yaml.safe_load(
            (ROOT / SERIAL_CONSOLE_TASK).read_text(encoding="utf-8")
        )
        serial_copy = next(
            task["ansible.builtin.copy"]
            for task in serial
            if "ansible.builtin.copy" in task
        )
        self.assertIn("cosim_serial_device", serial_copy["dest"])
        self.assertIn("--autologin root", serial_copy["content"])

        defer = yaml.safe_load(
            (ROOT / DEFER_DRIVERS_TASK).read_text(encoding="utf-8")
        )
        defer_copy = next(
            task["ansible.builtin.copy"]
            for task in defer
            if "ansible.builtin.copy" in task
        )
        self.assertEqual(
            defer_copy["dest"],
            "/etc/modprobe.d/99-cosim-blacklist-{{ item }}.conf",
        )
        self.assertIn("blacklist {{ item }}", defer_copy["content"])
        assertions = [
            cond
            for task in defer
            if "ansible.builtin.assert" in task
            for cond in task["ansible.builtin.assert"]["that"]
        ]
        self.assertIn("cosim_deferred_drivers is not mapping", assertions)

        fetch_play = yaml.safe_load(
            (ROOT / RESULT_FETCH_PLAYBOOK).read_text(encoding="utf-8")
        )
        self.assertEqual(len(fetch_play), 1)
        self.assertEqual(fetch_play[0]["hosts"], "default")
        self.assertTrue(fetch_play[0]["become"])
        self.assertFalse(fetch_play[0]["gather_facts"])
        fetch_task = next(
            task
            for task in fetch_play[0]["tasks"]
            if "ansible.builtin.fetch" in task
        )
        self.assertEqual(fetch_task["loop"], "{{ cosim_result_files }}")
        self.assertTrue(fetch_task["ansible.builtin.fetch"]["flat"])

        apt = yaml.safe_load(
            (ROOT / DISABLE_PERIODIC_APT_TASK).read_text(encoding="utf-8")
        )
        apt_copy = next(
            task["ansible.builtin.copy"]
            for task in apt
            if "ansible.builtin.copy" in task
        )
        self.assertEqual(
            apt_copy["dest"],
            "/etc/apt/apt.conf.d/99cosim-no-periodic-updates",
        )

    def test_check_image_syntax_validates_all_recipes_and_fetch_playbook(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for rel in (
                "justfile",
                "scripts/ci/ci.just",
                "scripts/host/dev.sh",
                "scripts/host/cosim-image",
            ):
                dst = workspace / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            shutil.copytree(
                ROOT / "resources/images",
                workspace / "resources/images",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            (workspace / "resources/__init__.py").write_text("")
            log = workspace / "invocations.log"
            packer = (
                workspace
                / IMAGE_TOOL_DIR
                / "packer"
                / PACKER_VERSION
                / "packer"
            )
            packer.parent.mkdir(parents=True, exist_ok=True)
            packer.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "--version" ]; then\n'
                f'  echo "Packer v{PACKER_VERSION}"\n'
                "  exit 0\n"
                "fi\n"
                f'printf "packer %s\\n" "$*" >> "{log}"\n'
            )
            packer.chmod(0o755)
            ansible = (
                workspace
                / IMAGE_TOOL_DIR
                / "ansible"
                / ANSIBLE_CORE_VERSION
                / "bin/ansible-playbook"
            )
            ansible.parent.mkdir(parents=True, exist_ok=True)
            ansible.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "--version" ]; then\n'
                f'  echo "ansible-playbook [core {ANSIBLE_CORE_VERSION}]"\n'
                "  exit 0\n"
                "fi\n"
                f'printf "ansible %s\\n" "$*" >> "{log}"\n'
            )
            ansible.chmod(0o755)
            result = subprocess.run(
                ["just", "check-image-syntax"],
                cwd=workspace,
                env={**os.environ, "COSIM_ENV": "host"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            expected_recipes = list_recipes(workspace)
            self.assertTrue(expected_recipes)
            for recipe_id in expected_recipes:
                self.assertIn(f"Recipe is valid: {recipe_id}", result.stdout)
            calls = log.read_text(encoding="utf-8")
            self.assertIn("resources/images/ansible/fetch-results.yml", calls)
            for recipe_id in expected_recipes:
                self.assertIn(
                    f"resources/images/recipes/{recipe_id}/provision.yml", calls
                )


class BaseImageDownloadTests(unittest.TestCase):
    def test_prefetch_resumes_verifies_and_reuses_cached_base_image(self):
        payload = b"openruyi-base-cloud-image-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        recipe = SimpleNamespace(
            base_url="https://example.invalid/openRuyi-2026.09.qcow2",
            base_sha256=digest,
        )
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            calls = []

            def fake_curl(command, **kwargs):
                calls.append(command)
                output = Path(command[command.index("--output") + 1])
                if len(calls) == 1:
                    output.write_bytes(payload[:10])
                    return subprocess.CompletedProcess(
                        command, 28, stderr="operation timed out"
                    )
                self.assertEqual(output.read_bytes(), payload[:10])
                output.write_bytes(payload)
                return subprocess.CompletedProcess(command, 0, stderr="")

            with patch.object(
                builder.shutil, "which", return_value="/usr/bin/curl"
            ), patch.object(
                builder.subprocess, "run", side_effect=fake_curl
            ), patch.object(builder.time, "sleep"):
                uri = builder.ensure_base_image(
                    workspace, recipe, max_attempts=3
                )
            expected = (
                workspace / "build/cache/packer/base" / f"{digest}.qcow2"
            )
            self.assertEqual(uri, expected.resolve().as_uri())
            self.assertEqual(expected.read_bytes(), payload)
            self.assertEqual(len(calls), 2)
            self.assertIn("--continue-at", calls[0])
            with patch.object(builder.subprocess, "run") as run_mock:
                reused = builder.ensure_base_image(workspace, recipe)
            self.assertEqual(reused, uri)
            run_mock.assert_not_called()

    def test_prefetch_rejects_corrupt_download_and_passes_local_urls(self):
        recipe = SimpleNamespace(
            base_url="file:///local/base.qcow2",
            base_sha256="0" * 64,
        )
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self.assertEqual(
                builder.ensure_base_image(workspace, recipe),
                "file:///local/base.qcow2",
            )
            remote = SimpleNamespace(
                base_url="https://example.invalid/bad.qcow2",
                base_sha256="0" * 64,
            )

            def bad_curl(command, **kwargs):
                output = Path(command[command.index("--output") + 1])
                output.write_bytes(b"corrupt")
                return subprocess.CompletedProcess(command, 0, stderr="")

            with patch.object(
                builder.shutil, "which", return_value="/usr/bin/curl"
            ), patch.object(
                builder.subprocess, "run", side_effect=bad_curl
            ), patch.object(builder.time, "sleep"):
                with self.assertRaisesRegex(ImageError, "checksum mismatch"):
                    builder.ensure_base_image(
                        workspace, remote, max_attempts=2
                    )


if __name__ == "__main__":
    unittest.main()
