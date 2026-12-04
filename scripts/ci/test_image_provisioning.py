# SPDX-License-Identifier: Apache-2.0

import hashlib
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from resources.images import builder
from resources.images.errors import ImageError
from resources.images.recipe import load_recipe
from resources.regression import load_regression
from scripts.ci.runtime_artifact import ROOT


def recipe_tasks(recipe):
    playbook = yaml.safe_load(recipe.playbook_file.read_text(encoding="utf-8"))
    return playbook[0]["tasks"]


class GuestProvisioningTests(unittest.TestCase):
    def test_guest_build_directory_matches_the_makefile_targets(self):
        script = (ROOT / "tests/recipes/hip/run.sh").read_text()
        self.assertIn('make -j1 "BUILDDIR=build"', script)
        profile = load_regression(ROOT, "ubuntu-mi300x")
        for program in (item["name"] for item in profile.workloads):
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

    def test_ubuntu_images_configure_rocm_profile_and_defer_amdgpu(self):
        for identifier in (
            "ubuntu/24.04/x86_64/rocm/7.0",
            "ubuntu/24.04/x86_64/rocm/10.3",
        ):
            with self.subTest(recipe=identifier):
                recipe = load_recipe(ROOT, identifier)
                tasks = recipe_tasks(recipe)
                destinations = {
                    task["ansible.builtin.copy"]["dest"]
                    for task in tasks
                    if "ansible.builtin.copy" in task
                    and "dest" in task["ansible.builtin.copy"]
                }
                self.assertIn("/etc/profile.d/cosim-rocm.sh", destinations)
                self.assertIn("/etc/ld.so.conf.d/cosim-rocm.conf", destinations)
                self.assertIn(
                    "/etc/modprobe.d/99-cosim-blacklist-amdgpu.conf",
                    destinations,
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
            with patch.object(
                builder.subprocess, "run"
            ) as run_mock:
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
