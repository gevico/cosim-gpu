# SPDX-License-Identifier: Apache-2.0
"""Check the TTSim runtime's relocatable library and dependency contract."""

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time
import tempfile
import unittest
from unittest.mock import patch

from resources.simulators.recipe import load_recipe

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "resources/simulators/ttsim"


class TTSimRecipeTests(unittest.TestCase):
    def test_relocated_runtime_uses_bundled_library(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "bundle/qemu-system-x86_64"
            binary.parent.mkdir()
            binary.touch()
            config = ROOT / (
                "resources/devices/accelerator/wormhole/ttsim.yaml"
            )
            argv = ["run.py", "--model-config", str(config),
                    "--vfio-socket", str(Path(directory) / "device.sock")]
            previous = Path.cwd()
            try:
                os.chdir(directory)
                with patch.dict(os.environ, {
                    "COSIM_SIMULATOR_BINARY": str(binary),
                }), patch("sys.argv", argv), patch("os.execv") as execute:
                    runpy.run_path(str(DIRECTORY / "run.py"),
                                   run_name="__main__")
                command = execute.call_args.args[1]
                device = json.loads(command[command.index("-device") + 1])
                self.assertEqual(device["lib"],
                                 str(binary.with_name("libttsim.so")))
                self.assertEqual(device["bar4-size"], 32 * 1024 * 1024)
                self.assertNotIn("bar2-size", device)
            finally:
                os.chdir(previous)

    def test_library_is_required_in_artifacts(self):
        recipe = load_recipe(ROOT, "ttsim")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory).resolve()
            (output / recipe.binary).write_bytes(b"executable")
            with self.assertRaisesRegex(ValueError, "missing or escaping"):
                recipe.artifact_paths(output)
            (output / "libttsim.so").write_bytes(b"library")
            self.assertEqual(set(recipe.artifact_paths(output)),
                             {recipe.binary, "libttsim.so"})

    @unittest.skipUnless(
        (ROOT / "build/ttsim/x86_64/Release/qemu-system-x86_64").is_file(),
        "run just build-simulator ttsim",
    )
    def test_real_device_starts_from_relocated_artifacts(self):
        recipe = load_recipe(ROOT, "ttsim")
        output = (ROOT / recipe.output()).resolve()
        with tempfile.TemporaryDirectory(prefix="tt-relocated-") as directory:
            bundle = Path(directory)
            for name, source in recipe.artifact_paths(output).items():
                destination = bundle / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            endpoint = bundle / "vfio.sock"
            config = ROOT / (
                "resources/devices/accelerator/wormhole/ttsim.yaml"
            )
            with (bundle / "output.log").open("w+") as log:
                process = subprocess.Popen([
                    sys.executable, str(DIRECTORY / "run.py"),
                    "--model-config", str(config),
                    "--vfio-socket", str(endpoint),
                ], cwd=bundle, stdout=log, stderr=log, env={
                    **os.environ,
                    "COSIM_SIMULATOR_BINARY": str(bundle / recipe.binary),
                })
                try:
                    deadline = time.monotonic() + 30
                    while (not endpoint.exists() and process.poll() is None
                           and time.monotonic() < deadline):
                        time.sleep(0.1)
                    log.seek(0)
                    self.assertTrue(endpoint.is_socket(), log.read())
                    self.assertIsNone(process.poll())
                    maps = Path(f"/proc/{process.pid}/maps").read_text()
                    self.assertIn(str(bundle / "libttsim.so"), maps)
                    self.assertNotIn(str(output), maps)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)

    def test_reject_modified_download_cache(self):
        download = runpy.run_path(str(DIRECTORY / "build.py"))["download"]
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "archive"
            archive.write_bytes(b"modified")
            spec = {"sha256": hashlib.sha256(b"expected").hexdigest()}
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                download(spec, archive)


if __name__ == "__main__":
    unittest.main()
