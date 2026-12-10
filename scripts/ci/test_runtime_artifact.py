# SPDX-License-Identifier: Apache-2.0

from contextlib import contextmanager
import os
import json
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from resources.images.recipe import list_recipes
from scripts.ci import runtime_artifact


RECIPE = f"resources/images/recipes/{list_recipes(runtime_artifact.ROOT)[0]}"


@unittest.skipUnless(shutil.which("just"), "requires just")
class RuntimeArtifactTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in (
            "justfile",
            "scripts/ci/ci.just",
            ".github/workflows/build.yml",
            ".gitmodules",
            "scripts/host/dev.sh",
            "scripts/host/Dockerfile.dev",
            "scripts/ci/runtime_artifact.py",
            f"{RECIPE}/recipe.toml",
            f"{RECIPE}/provision.yml",
            "resources/vhosts/qemu.yaml",
            "resources/devices/gpu/mi300x/gem5.yaml",
            "resources/devices/gpu/mi300x/gem5.py",
        ):
            destination = self.root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(runtime_artifact.ROOT / name, destination)
        shutil.copytree(
            runtime_artifact.ROOT / "resources/simulators",
            self.root / "resources/simulators",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        self.identity = {"project": "project-a", "simulator": "source-a"}
        self.enterContext(patch.object(runtime_artifact, "ROOT", self.root))
        self.enterContext(
            patch.object(
                runtime_artifact, "source_identity", return_value=self.identity
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "COSIM_ENV": "container",
                    "COSIM_DEV_IMAGE": "cosim-dev:ci",
                    "COSIM_BUILD_IMAGE_ID": "sha256:environment",
                },
            )
        )

    def payload(self, extra=()):
        output = self.root / "build/gem5" / platform.machine() / "VEGA_X86"
        names = ["gem5.opt", "ext/libvfio-user/libvfio-user.a", *extra]
        for number, name in enumerate(names):
            path = output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"compiled-output-{number}".encode())
        (output / "build-targets.json").write_text(json.dumps(names))
        return output

    def test_package_reuse_preserves_original_build_and_checks_every_file(self):
        self.payload()
        source, publication = self.root / "cache", self.root / "publication"
        with patch.object(
            runtime_artifact, "image_id", return_value="sha256:environment"
        ):
            runtime_artifact.package(source, "gem5", "cosim-dev:ci")
        original = json.loads((source / "manifest.json").read_text())
        self.identity["project"] = "new-project"
        runtime_artifact.reuse(source, publication, "gem5", "cosim-dev:ci")
        published = json.loads((publication / "manifest.json").read_text())
        self.assertEqual(published["build_source"], original["build_source"])
        self.assertEqual(published["source"]["project"], "new-project")
        runtime_artifact.verify_payload(publication, published)
        corrupt = source / "payload/ext/libvfio-user/libvfio-user.a.gz"
        corrupt.write_bytes(b"corrupted")
        destination = self.root / "corrupt-publication"
        with self.assertRaisesRegex(ValueError, "checksum"):
            runtime_artifact.reuse(source, destination, "gem5", "cosim-dev:ci")
        self.assertFalse(destination.exists())

    def test_consumer_restores_requested_targets_from_a_shared_build(self):
        output = self.payload(["other-target"])
        source = self.root / "publication"
        with patch.object(
            runtime_artifact, "image_id", return_value="sha256:environment"
        ):
            runtime_artifact.package(
                source, "gem5", "cosim-dev:ci", ["gem5.opt", "other-target"]
            )
            shutil.rmtree(output)
            runtime_artifact.restore(
                source, "gem5", "cosim-dev:ci", ["gem5.opt"]
            )
        self.assertEqual(
            (output / "other-target").read_bytes(), b"compiled-output-2"
        )
        self.assertTrue(os.access(output / "gem5.opt", os.X_OK))
        with patch.object(
            runtime_artifact, "image_id", return_value="sha256:different"
        ):
            with self.assertRaisesRegex(ValueError, "development image"):
                runtime_artifact.restore(
                    source, "gem5", "cosim-dev:ci", ["gem5.opt"]
                )
        with self.assertRaisesRegex(ValueError, "omits requested"):
            runtime_artifact.restore(
                source, "gem5", "cosim-dev:ci", ["missing-target"]
            )

    def test_runtime_data_directory_survives_restore_to_an_empty_build(self):
        output = self.payload()
        declaration = self.root / "resources/simulators/gem5/recipe.toml"
        declaration.write_text(
            declaration.read_text().replace(
                'files = ["ext/libvfio-user/libvfio-user.a"]',
                'files = ["ext/libvfio-user/libvfio-user.a", "pc-bios/"]',
            )
        )
        source_data = self.root / "third_party/gem5/firmware"
        source_data.mkdir(parents=True)
        firmware = source_data / "edk2-riscv-code.fd"
        firmware.write_bytes(b"source-owned firmware bytes")
        bios = output / "pc-bios"
        bios.mkdir()
        (bios / firmware.name).symlink_to(firmware)
        (bios / "edk2-riscv-vars.fd").write_bytes(b"generated firmware bytes")
        keymaps = source_data / "keymaps"
        keymaps.mkdir()
        (keymaps / "en-us").write_bytes(b"keyboard data")
        (bios / "keymaps").symlink_to(keymaps, target_is_directory=True)
        names = json.loads((output / "build-targets.json").read_text())
        names += [
            "pc-bios/edk2-riscv-code.fd",
            "pc-bios/edk2-riscv-vars.fd",
            "pc-bios/keymaps/en-us",
        ]
        (output / "build-targets.json").write_text(json.dumps(names))
        publication = self.root / "firmware-publication"
        with patch.object(
            runtime_artifact, "image_id", return_value="sha256:environment"
        ):
            runtime_artifact.package(publication, "gem5", "cosim-dev:ci")
            shutil.rmtree(output)
            shutil.rmtree(source_data)
            runtime_artifact.restore(publication, "gem5", "cosim-dev:ci")
        self.assertEqual(
            (output / "pc-bios/edk2-riscv-code.fd").read_bytes(),
            b"source-owned firmware bytes",
        )
        self.assertEqual(
            (output / "pc-bios/edk2-riscv-vars.fd").read_bytes(),
            b"generated firmware bytes",
        )
        self.assertEqual(
            (output / "pc-bios/keymaps/en-us").read_bytes(), b"keyboard data"
        )

    def test_backend_build_implementation_and_environment_invalidate_cache(
        self,
    ):
        original = runtime_artifact.build_key("gem5")
        with self.changed(
            "resources/simulators/gem5/build.py", "# changed build contract\n"
        ):
            self.assertNotEqual(original, runtime_artifact.build_key("gem5"))
        self.assertEqual(
            original, runtime_artifact.build_key("gem5")
        )
        with patch.dict(os.environ, {"JOBS": "1"}):
            self.assertEqual(
                original, runtime_artifact.build_key("gem5")
            )
        with patch.dict(
            os.environ, {"COSIM_BUILD_IMAGE_ID": "sha256:different"}
        ):
            self.assertNotEqual(original, runtime_artifact.build_key("gem5"))
        self.assertNotEqual(
            original, runtime_artifact.build_key("gem5", ["new-target"])
        )

    @contextmanager
    def changed(self, name, contents):
        path = self.root / name
        original = path.read_text()
        self.assertNotEqual(original, contents)
        path.write_text(contents)
        try:
            yield
        finally:
            path.write_text(original)

    def test_vhost_just_settings_keep_the_gem5_key(self):
        original_key = runtime_artifact.build_key("gem5")
        original = (self.root / "justfile").read_text()
        changes = {
            "vhost option": original
            + '\nvhost_image_variant := "another-image"\n',
            "unrelated recipe default": original.replace(
                'test-gem5-mi300x output case="all":',
                'test-gem5-mi300x output case="smoke":',
            ),
        }
        for label, contents in changes.items():
            with self.subTest(change=label):
                with self.changed("justfile", contents):
                    self.assertEqual(
                        original_key, runtime_artifact.build_key("gem5")
                    )

    def test_vhost_source_changes_keep_the_gem5_key(self):
        original_key = runtime_artifact.build_key("gem5")
        for name, updated in (
            (
                f"{RECIPE}/recipe.toml",
                lambda text: text + "\n# vhost recipe edit\n",
            ),
            (
                f"{RECIPE}/provision.yml",
                lambda text: text + "\n# vhost playbook edit\n",
            ),
            (
                "resources/vhosts/qemu.yaml",
                lambda text: text.replace("memory: 8G", "memory: 16G"),
            ),
        ):
            with self.subTest(file=name):
                original = (self.root / name).read_text()
                with self.changed(name, updated(original)):
                    self.identity["project"] = "project-with-vhost-change"
                    self.assertEqual(
                        original_key, runtime_artifact.build_key("gem5")
                    )

    def test_device_configuration_does_not_rebuild_the_simulator(self):
        original_key = runtime_artifact.build_key("gem5")
        for name in (
            "resources/devices/gpu/mi300x/gem5.yaml",
            "resources/devices/gpu/mi300x/gem5.py",
            "resources/simulators/gem5/run.py",
        ):
            with self.subTest(file=name):
                original = (self.root / name).read_text()
                with self.changed(name, original + "\n# Runtime edit\n"):
                    self.assertEqual(
                        original_key, runtime_artifact.build_key("gem5")
                    )

    def test_gem5_build_inputs_still_invalidate_the_key(self):
        original_key = runtime_artifact.build_key("gem5")
        self.identity["simulator"] = "gem5-b"
        self.assertNotEqual(original_key, runtime_artifact.build_key("gem5"))
        self.identity["simulator"] = "gem5-a"
        for name, before, after in (
            (
                "resources/simulators/gem5/recipe.toml",
                'binary = "gem5.opt"',
                'binary = "gem5.fast"',
            ),
            (
                "resources/simulators/cli.py",
                '"build_args"',
                '"backend_args"',
            ),
            (
                "resources/simulators/builder.py",
                "build jobs must be positive",
                "build jobs must exceed zero",
            ),
            (
                "justfile",
                'dev := "scripts/host/dev.sh"',
                'dev := "scripts/host/other-dev.sh"',
            ),
            (
                ".github/workflows/build.yml",
                "$(nproc)",
                "1",
            ),
        ):
            with self.subTest(file=name):
                original = (self.root / name).read_text()
                with self.changed(name, original.replace(before, after)):
                    self.assertNotEqual(
                        original_key, runtime_artifact.build_key("gem5")
                    )

    @unittest.skipUnless(
        shutil.which("cc") and shutil.which("readelf"),
        "requires cc and readelf",
    )
    def test_output_local_shared_libraries_are_packaged_without_recipe_listing(
        self,
    ):
        output = self.root / "build/gem5" / platform.machine() / "VEGA_X86"
        libdir = output / "subprojects/libpriv/lib"
        libdir.mkdir(parents=True)
        lib_src = self.root / "priv.c"
        lib_src.write_text("int priv_value(void) { return 42; }\n")
        soname = "libpriv.so.0"
        real_lib = libdir / "libpriv.so.0.0.1"
        subprocess.run(
            [
                "cc",
                "-shared",
                "-fPIC",
                f"-Wl,-soname,{soname}",
                str(lib_src),
                "-o",
                str(real_lib),
            ],
            check=True,
        )
        (libdir / soname).symlink_to(real_lib.name)
        main_src = self.root / "main.c"
        main_src.write_text(
            "#include <stdio.h>\n"
            "int priv_value(void);\n"
            'int main(void) { printf("%d\\n", priv_value()); return 0; }\n'
        )
        binary = output / "gem5.opt"
        subprocess.run(
            [
                "cc",
                str(main_src),
                f"-L{libdir}",
                f"-l:{soname}",
                "-Wl,-rpath,$ORIGIN/subprojects/libpriv/lib",
                "-o",
                str(binary),
            ],
            check=True,
        )
        static_lib = output / "ext/libvfio-user/libvfio-user.a"
        static_lib.parent.mkdir(parents=True)
        static_lib.write_bytes(b"static-lib")
        (output / "build-targets.json").write_text(
            json.dumps(
                [
                    "ext/libvfio-user/libvfio-user.a",
                    "gem5.opt",
                    "subprojects/libpriv/lib/libpriv.so.0",
                ]
            )
        )
        publication = self.root / "elf-publication"
        with patch.object(
            runtime_artifact, "image_id", return_value="sha256:environment"
        ):
            runtime_artifact.package(publication, "gem5", "cosim-dev:ci")
            manifest = json.loads((publication / "manifest.json").read_text())
            self.assertEqual(
                manifest["shared_libraries"],
                ["subprojects/libpriv/lib/libpriv.so.0"],
            )
            shutil.rmtree(output)
            runtime_artifact.restore(publication, "gem5", "cosim-dev:ci")
        result = subprocess.check_output([str(binary)], text=True)
        self.assertEqual(result.strip(), "42")
        bad = self.root / "bad-shared-lib"
        shutil.copytree(publication, bad)
        bad_manifest = json.loads((bad / "manifest.json").read_text())
        bad_manifest["shared_libraries"] = ["not-a-shared-library.txt"]
        (bad / "manifest.json").write_text(json.dumps(bad_manifest))
        with self.assertRaisesRegex(ValueError, "shared_libraries"):
            runtime_artifact.validate(bad, "gem5", "cosim-dev:ci")


if __name__ == "__main__":
    unittest.main()
