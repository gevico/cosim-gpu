# SPDX-License-Identifier: Apache-2.0

from dataclasses import replace
import os
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

from resources.images.builder import inspect_recipe
from resources.images.bundle import (
    _stamp_matches, mark_verified_bundle, verify_bundle, write_manifest,
)
from resources.images.errors import ImageError
from resources.images.fingerprint import digest_json, sha256_file
from resources.images.identity import input_fingerprint
from resources.images.recipe import ResultFile, list_recipes, load_recipe
from resources.images.toolchain import Toolchain, qemu_img_binary


WORKSPACE = Path(__file__).resolve().parents[2]


def _discover_x86_kernel_recipe() -> str:
    for identifier in list_recipes(WORKSPACE):
        recipe = load_recipe(WORKSPACE, identifier)
        if recipe.architecture == "x86_64" and recipe.kernel_file is not None:
            return identifier
    raise AssertionError("no x86_64 direct-kernel OS image recipe found")


RECIPE_ID = _discover_x86_kernel_recipe()


class ImageBundleVerificationStampTests(unittest.TestCase):
    def test_stamp_rejects_replaced_artifact_with_preserved_timestamp(self):
        recipe = load_recipe(WORKSPACE, RECIPE_ID)
        with tempfile.TemporaryDirectory() as name:
            temporary = Path(name)
            workspace = temporary / "workspace"
            bundle = temporary / "bundle"
            workspace.mkdir()
            bundle.mkdir()
            disk = bundle / "disk"
            disk.write_bytes(b"original image")
            inputs = {"schema": 1, "recipe": RECIPE_ID}
            manifest = {
                "schema": 1,
                "recipe": RECIPE_ID,
                "input_key": digest_json(inputs),
                "inputs": inputs,
                "disk_format": "qcow2",
                "files": {
                    "disk": {
                        "sha256": sha256_file(disk),
                        "size": disk.stat().st_size,
                    },
                },
            }
            (bundle / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            mark_verified_bundle(workspace, recipe, bundle, manifest)
            self.assertTrue(_stamp_matches(workspace, bundle, manifest))

            original_state = disk.stat()
            replacement = bundle / "replacement"
            replacement.write_bytes(b"tampered image")
            os.utime(
                replacement,
                ns=(original_state.st_atime_ns, original_state.st_mtime_ns),
            )
            replacement.replace(disk)

            self.assertFalse(_stamp_matches(workspace, bundle, manifest))


class RuntimeImageInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        shutil.copytree(WORKSPACE / "resources/images",
                        self.workspace / "resources/images",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.recipe = load_recipe(self.workspace, RECIPE_ID)
        self.bundle = self.recipe.output_path(self.workspace)
        self.bundle.mkdir(parents=True)
        for name in ["disk", *(item.name for item in self.recipe.result_files)]:
            (self.bundle / name).write_bytes(b"original image")
        shutil.copyfile("/bin/true", self.bundle / self.recipe.kernel_file)
        qemu_img = self.workspace / "build/qemu/qemu-img"
        qemu_img.parent.mkdir(parents=True)
        qemu_img.write_text(
            '#!/bin/sh\ncase "$1" in\n'
            'info) printf \'{"format":"qcow2"}\\n\' ;;\n'
            'check) exit 0 ;;\n*) exit 1 ;;\nesac\n'
        )
        qemu_img.chmod(0o755)
        tools = Toolchain(
            self.workspace / "qemu", "x86_64", self.workspace / "qemu-img",
            "fixture QEMU", "0" * 64, "fixture qemu-img", "1" * 64,
        )
        self.manifest = write_manifest(
            self.recipe,
            input_fingerprint(self.workspace, self.recipe, tools),
            self.bundle,
        )
        mark_verified_bundle(self.workspace, self.recipe, self.bundle,
                             self.manifest)

    def inspect(self, *, write_cache=False):
        return inspect_recipe(self.workspace, RECIPE_ID, runtime=True,
                              cache_verification=write_cache)

    def test_valid_build_stamp_skips_payload_reads(self):
        hashed = []

        def hash_file(path):
            hashed.append(path)
            return sha256_file(path)

        with patch("resources.images.bundle.sha256_file",
                   side_effect=hash_file):
            state = self.inspect()
        self.assertEqual(state["status"], "ready")
        self.assertNotIn(self.bundle / "disk", hashed)
        self.assertNotIn(self.bundle / "kernel", hashed)

    def test_same_size_corruption_invalidates_the_build_stamp(self):
        (self.bundle / "disk").write_bytes(b"tampered image")
        state = self.inspect(write_cache=True)
        self.assertEqual(state["status"], "invalid")
        self.assertIn("checksum mismatch: disk", state["reasons"][0])
        self.assertFalse(_stamp_matches(self.workspace, self.bundle,
                                        self.manifest))

    def test_read_only_inspection_does_not_create_a_cache(self):
        cache = self.workspace / "build/cache/image-verification"
        shutil.rmtree(cache)
        state = self.inspect()
        self.assertEqual(state["status"], "ready")
        self.assertFalse(cache.exists())

    def test_successful_reverification_refreshes_the_cache(self):
        disk = self.bundle / "disk"
        disk.touch()
        self.assertFalse(_stamp_matches(self.workspace, self.bundle,
                                        self.manifest))
        self.assertEqual(self.inspect(write_cache=True)["status"], "ready")
        self.assertTrue(_stamp_matches(self.workspace, self.bundle,
                                       self.manifest))
        with patch("resources.images.bundle.sha256_file",
                   wraps=sha256_file) as hashed:
            self.assertEqual(self.inspect(write_cache=True)["status"], "ready")
        self.assertNotIn(call(disk), hashed.call_args_list)

    def test_changes_during_verification_never_receive_a_valid_stamp(self):
        disk = self.bundle / "disk"
        disk.touch()
        helper = self.workspace / "build/qemu/qemu-img"
        helper.write_text(
            '#!/bin/sh\ncase "$1" in\n'
            'info) printf \'{"format":"qcow2"}\\n\' ;;\n'
            'check) printf "tampered image" > "$5" ;;\n'
            '*) exit 1 ;;\nesac\n'
        )

        state = self.inspect(write_cache=True)

        self.assertEqual(state["status"], "invalid")
        self.assertIn("changed during verification", state["reasons"][0])
        self.assertFalse(_stamp_matches(self.workspace, self.bundle,
                                        self.manifest))
        self.assertEqual(self.inspect()["status"], "invalid")

    def test_symlinked_manifest_is_rejected(self):
        manifest = self.bundle / "manifest.json"
        outside = self.workspace / "outside-manifest.json"
        manifest.rename(outside)
        manifest.symlink_to(outside)
        state = self.inspect()
        self.assertEqual(state["status"], "invalid")
        self.assertIn("manifest must be a regular file", state["reasons"][0])

    def test_changed_recipe_warns_without_rejecting_the_existing_image(self):
        playbook = self.recipe.playbook_file
        playbook.write_text(playbook.read_text() + "\n# changed recipe\n")
        state = self.inspect()
        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["reasons"], [])
        self.assertTrue(any("provision.yml" in item
                            for item in state["warnings"]))
        self.assertEqual(state["input_key"], self.manifest["input_key"])

    def test_changed_output_contract_keeps_the_original_bundle_runnable(self):
        kernel = self.recipe.kernel_file
        metadata = self.recipe.recipe_file
        metadata.write_text(
            metadata.read_text()
            .replace('disk_format = "qcow2"', 'disk_format = "raw"')
            .replace(f'kernel = "{kernel}"', 'kernel = "new-kernel"')
            .replace(f'name = "{kernel}"', 'name = "new-kernel"')
            + '\n[[result.files]]\nname = "new-evidence"\n'
            'guest_path = "/new-evidence"\n'
        )

        state = self.inspect()

        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["disk_format"], "qcow2")
        self.assertEqual(state["kernel"], str(self.bundle / kernel))
        self.assertTrue(any("recipe.toml" in item
                            for item in state["warnings"]))
        with self.assertRaisesRegex(ImageError, "disk format does not match"):
            verify_bundle(self.workspace,
                          load_recipe(self.workspace, RECIPE_ID), self.bundle,
                          use_stamp=True)

    def test_legacy_bundles_without_a_kernel_record_remain_usable(self):
        self.manifest.pop("kernel", None)
        (self.bundle / "manifest.json").write_text(json.dumps(self.manifest))
        mark_verified_bundle(self.workspace, self.recipe, self.bundle,
                             self.manifest)
        state = self.inspect()
        self.assertEqual(state["status"], "ready")
        self.assertEqual(
            state["kernel"], str(self.bundle / self.recipe.kernel_file)
        )

    def test_launcher_reports_stale_inputs_and_rejects_corrupted_payload(self):
        topology = self.workspace / "machine.yaml"
        topology.write_text(
            "version: 1\nimports: ["
            + str(WORKSPACE / "resources/vhosts/qemu.yaml")
            + "]\nmachines:\n  - id: m0\n    vhost:\n"
            "      use: vhost-x86\n"
            "      runtime: {binary: /bin/true}\n"
            f"      image: {RECIPE_ID}\n"
            "      memory: 64M\n      root_bus: virtio\n"
            "      cmdline: console=ttyS0 root=/dev/vda1 rw\n"
        )
        playbook = self.recipe.playbook_file
        playbook.write_text(playbook.read_text() + "\n# changed recipe\n")
        command = ["just", "run-cli", "run", str(topology),
                   "--run-dir", str(self.workspace / "r")]
        environment = {**os.environ, "COSIM_ENV": "host",
                       "COSIM_WORKSPACE": str(self.workspace)}
        preview = subprocess.run(
            [*command, "--dry-run"], cwd=WORKSPACE, env=environment,
            text=True, capture_output=True, check=True,
        )
        state = json.loads(preview.stdout)["images"][0]
        self.assertEqual(state["status"], "ready")
        self.assertTrue(any("provision.yml" in item
                            for item in state["warnings"]))
        self.assertFalse((self.workspace / "r").exists())

        (self.bundle / "disk").write_bytes(b"tampered image")
        launch = subprocess.run(
            command, cwd=WORKSPACE, env=environment,
            text=True, capture_output=True,
        )
        self.assertNotEqual(launch.returncode, 0)
        self.assertIn("checksum mismatch: disk", launch.stderr)
        self.assertFalse((self.workspace / "r").exists())


class ImageBootArtifactTests(unittest.TestCase):
    def test_bundle_accepts_elf_and_riscv_boot_images(self):
        qemu_img = qemu_img_binary(WORKSPACE)
        if qemu_img is None or shutil.which("readelf") is None:
            self.skipTest("qemu-img and readelf are required")
        header = bytearray(64)
        header[:2] = b"MZ"
        header[16:24] = (64).to_bytes(8, "little")
        header[56:60] = b"RSC\x05"
        for architecture in ["x86_64", "riscv64"]:
            with self.subTest(architecture=architecture):
                with tempfile.TemporaryDirectory() as name:
                    workspace = Path(name)
                    tools = workspace / "build/qemu"
                    tools.mkdir(parents=True)
                    (tools / "qemu-img").symlink_to(qemu_img)
                    bundle = workspace / "bundle"
                    bundle.mkdir()
                    recipe = replace(
                        load_recipe(WORKSPACE, RECIPE_ID),
                        architecture=architecture,
                        result_files=(
                            ResultFile("kernel", "/kernel"),
                        ),
                    )
                    subprocess.run(
                        [str(qemu_img), "create", "-q", "-f", "qcow2",
                         str(bundle / "disk"), "1M"], check=True,
                    )
                    if architecture == "riscv64":
                        (bundle / "kernel").write_bytes(header)
                    else:
                        shutil.copyfile("/bin/true", bundle / "kernel")
                    inputs = {"recipe": recipe.identifier}
                    write_manifest(recipe, {
                        "inputs": inputs, "input_key": digest_json(inputs),
                    }, bundle)
                    verify_bundle(workspace, recipe, bundle)


if __name__ == "__main__":
    unittest.main()
