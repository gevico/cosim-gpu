# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts.ci.run_regression import (
    Inputs,
    prepare,
    resolve_regression,
    runtime_environment,
    runtime_overlay,
)
from resources.execution import inspect
from resources.regression import list_regressions, load_regression
from scripts.ci.runtime_artifact import ROOT

RECIPES = (
    "ubuntu/24.04/x86_64/rocm/7.0",
    "openruyi/2026.09/riscv64/rocm/7.2.4",
)
REGRESSIONS = (
    ("ubuntu-mi300x", "gem5"),
    ("openruyi-mi300x", "gem5"),
    ("ubuntu-mi455x", "rocjitsu"),
    ("ubuntu-wormhole", "ttsim"),
)


class RegressionProfileTests(unittest.TestCase):
    def test_preparation_records_selected_qemu_without_requiring_default(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            image = root / "resources/images/recipes" / RECIPES[0]
            shutil.copytree(ROOT / image.relative_to(root), image)
            vhosts = root / "resources/vhosts"
            vhosts.mkdir(parents=True)
            shutil.copy2(ROOT / "resources/vhosts/qemu.yaml", vhosts)
            simulator = root / "resources/simulators/qemu"
            simulator.mkdir(parents=True)
            shutil.copy2(
                ROOT / "resources/simulators/qemu/recipe.toml", simulator
            )
            (simulator / "build.py").write_text("")
            suite = root / "tests/recipes/fixture"
            suite.mkdir(parents=True)
            (suite / "recipe.toml").write_text(
                'entry="run.sh"\n[files]\n[[workloads]]\nname="test"\n'
                'source="tests/recipes/fixture/run.sh"\npass_pattern="ok"\n'
            )
            (suite / "run.sh").write_text("true\n")
            regressions = root / "tests/regressions"
            regressions.mkdir(parents=True)
            (regressions / "fixture-case.toml").write_text(
                'machine="machine.yaml"\nprepare="prepare.sh"\n'
                'suite="fixture"\nshutdown="lifeline"\n'
            )
            (regressions / "prepare.sh").write_text("true\n")
            (root / "machine.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "imports": [str(vhosts / "qemu.yaml")],
                        "machines": [
                            {
                                "id": "m0",
                                "vhost": {
                                    "use": "vhost-x86",
                                    "accel": "tcg",
                                    "image": RECIPES[0],
                                },
                            }
                        ],
                    }
                )
            )
            (root / ".gitignore").write_text("build/\n")
            (root / ".gitmodules").write_text("")
            qemu = root / "selected-qemu"
            qemu.write_text("#!/bin/sh\nexit 0\n")
            qemu.chmod(0o755)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "fixture",
                ],
                check=True,
            )
            output = root / "build/result"
            output.mkdir(parents=True)
            inputs = Inputs(
                output,
                root / "verified",
                ROOT / "build/cargo/host/debug/cosim",
                qemu,
                "fixture-case",
                300,
                300,
            )
            with patch("scripts.ci.run_regression.ROOT", root), patch.dict(
                os.environ, {"COSIM_WORKSPACE": str(root)}
            ), patch(
                "scripts.ci.run_regression.verify_bundle", return_value={}
            ):
                prepare(inputs)
            provenance = json.loads((output / "provenance.json").read_text())
            default = str(root / "build/qemu/qemu-system-x86_64")
            self.assertFalse(Path(default).exists())
            self.assertIn(str(qemu), provenance["binaries"])
            self.assertNotIn(str(qemu), provenance["regression"]["files"])
            self.assertNotIn(default, provenance["binaries"])
            self.assertNotIn(default, provenance["regression"]["files"])

    def test_production_entry_point_works_without_pythonpath(self):
        result = subprocess.run(
            [
                "just",
                "test-regression",
                "unused-output",
                "unused-assets",
                "ubuntu-mi300x",
                "--help",
            ],
            cwd=ROOT,
            env={**os.environ, "COSIM_ENV": "host", "PYTHONPATH": ""},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--regression", result.stdout)
        self.assertNotIn("--backend", result.stdout)

    def test_each_profile_uses_its_machine_and_device_metadata(self):
        self.assertEqual(
            list_regressions(ROOT),
            sorted(name for name, _ in REGRESSIONS),
        )
        launcher = ROOT / "build/cargo/host/debug/cosim"
        for name, _ in REGRESSIONS:
            with self.subTest(regression=name):
                profile, resolved, _ = resolve_regression(name, launcher)
                self.assertEqual(profile.name, name)
                self.assertTrue(profile.machine.is_file())
                for overlay in profile.overlays:
                    self.assertTrue(overlay.is_file())
                subprocess.run(["bash", "-n", str(profile.entry)], check=True)
                env, unset, shutdown = runtime_environment(profile, resolved)
                if name == "ubuntu-wormhole":
                    self.assertNotIn("COSIM_TEST_GPU_ISA", env)
                    self.assertNotIn("COSIM_TEST_HIPFLAGS", env)
                else:
                    self.assertIn("COSIM_TEST_GPU_ISA", env)
                    self.assertIn("COSIM_TEST_HIPFLAGS", env)
                if name == "ubuntu-mi455x":
                    self.assertEqual(shutdown, "poweroff")
                    self.assertIn("HSA_ENABLE_SDMA", unset)
                else:
                    self.assertEqual(shutdown, "lifeline")
                for device in resolved["machines"][0]["devices"]:
                    init = device["guest"]["initialize"]
                    self.assertTrue(Path(init).is_file())
                    subprocess.run(["bash", "-n", init], check=True)

    def test_runtime_overlay_preserves_machine_defaults_and_applies_overrides(
        self,
    ):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            launcher = ROOT / "build/cargo/host/debug/cosim"
            for regression_name, simulator in REGRESSIONS:
                with self.subTest(regression=regression_name):
                    profile, resolved, recipe = resolve_regression(
                        regression_name, launcher
                    )
                    default_memory = resolved["machines"][0]["vhost"]["memory"]
                    default_cpus = resolved["machines"][0]["vhost"]["cpus"]
                    # Omitting memory/cpus preserves machine + overlay defaults.
                    inputs_default = Inputs(
                        output=directory,
                        assets=directory / "verified",
                        launcher=launcher,
                        qemu=directory / "qemu",
                        regression=regression_name,
                        boot_timeout=600,
                        test_timeout=300,
                    )
                    overlay_default = directory / f"{regression_name}-default.yaml"
                    overlay_default.write_text(
                        yaml.safe_dump(
                            runtime_overlay(
                                inputs_default,
                                directory,
                                "raw",
                                profile,
                                resolved,
                                recipe,
                            )
                        )
                    )
                    (resolved_default,) = inspect(
                        profile.machine,
                        launcher=launcher,
                        overlays=[*profile.overlays, overlay_default],
                    )["machines"]
                    self.assertEqual(
                        resolved_default["vhost"]["memory"], default_memory
                    )
                    self.assertEqual(
                        resolved_default["vhost"]["cpus"], default_cpus
                    )

                    # Explicit CLI overrides still apply.
                    inputs = Inputs(
                        output=directory,
                        assets=directory / "verified",
                        launcher=launcher,
                        qemu=directory / "qemu",
                        regression=regression_name,
                        boot_timeout=600,
                        test_timeout=300,
                        memory="3G",
                        cpus=1,
                    )
                    overlay_file = directory / f"{regression_name}.yaml"
                    overlay_file.write_text(
                        yaml.safe_dump(
                            runtime_overlay(
                                inputs,
                                directory,
                                "raw",
                                profile,
                                resolved,
                                recipe,
                            )
                        )
                    )
                    (resolved_override,) = inspect(
                        profile.machine,
                        launcher=launcher,
                        overlays=[*profile.overlays, overlay_file],
                    )["machines"]
                    vhost = resolved_override["vhost"]
                    self.assertIsNone(vhost["image"])
                    self.assertEqual(vhost["memory"], 3 << 30)
                    self.assertEqual(vhost["cpus"], 1)
                    self.assertEqual(
                        vhost["program"]["binary"], str(inputs.qemu)
                    )
                    (disk,) = vhost["disks"]
                    self.assertEqual(disk["format"], "raw")
                    self.assertEqual(
                        disk["source"], str(inputs.assets / "disk")
                    )
                    (device,) = resolved_override["devices"]
                    self.assertEqual(device["model"], simulator)
                    if recipe.kernel_file:
                        self.assertEqual(
                            vhost["boot"]["kernel"],
                            str(inputs.assets / recipe.kernel_file),
                        )
                    else:
                        self.assertIsNone(vhost["boot"])


if __name__ == "__main__":
    unittest.main()
