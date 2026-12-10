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

from resources.execution import inspect
from resources.images.recipe import list_recipes, load_recipe
from resources.regression import list_regressions
from scripts.ci.run_regression import (
    Inputs,
    prepare,
    resolve_regression,
    runtime_environment,
    runtime_overlay,
)
from scripts.ci.runtime_artifact import ROOT


def _debug_launcher() -> Path:
    launcher = ROOT / "build/cargo/host/debug/cosim"
    if not launcher.is_file():
        subprocess.run(
            ["just", "run-cli", "--version"],
            cwd=ROOT,
            env={**os.environ, "COSIM_ENV": "host"},
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return launcher


def _discover_recipe_for_arch(architecture: str) -> str:
    for identifier in list_recipes(ROOT):
        if load_recipe(ROOT, identifier).architecture == architecture:
            return identifier
    raise AssertionError(
        f"no OS image recipe found for architecture {architecture!r}"
    )


def _copy_recipe_tree(workspace: Path, recipe_id: str) -> None:
    source = load_recipe(ROOT, recipe_id)
    destination = workspace / "resources/images/recipes" / recipe_id
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source.directory, destination)
    for path in source.provision_files.values():
        if not path.is_file():
            continue
        target = workspace / path.relative_to(ROOT)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _expected_runtime_environment(profile, resolved):
    expected_env = {}
    expected_unset = set()
    expected_shutdown = profile.shutdown
    for machine in resolved["machines"]:
        for device in machine["devices"]:
            compute = device.get("compute") or {}
            if compute.get("isa"):
                expected_env.setdefault("COSIM_TEST_GPU_ISA", compute["isa"])
            if compute.get("hipflags"):
                expected_env.setdefault(
                    "COSIM_TEST_HIPFLAGS", compute["hipflags"]
                )
            guest = device.get("guest") or {}
            expected_unset.update(guest.get("unset", ()))
            if (
                expected_shutdown is None
                and device.get("shutdown") == "poweroff"
            ):
                expected_shutdown = "poweroff"
    expected_env.update(profile.environment)
    expected_unset.update(profile.unset)
    expected_unset -= set(expected_env)
    return expected_env, sorted(expected_unset), expected_shutdown or "lifeline"


class RegressionProfileTests(unittest.TestCase):
    def test_preparation_records_selected_qemu_without_requiring_default(self):
        launcher = _debug_launcher()
        fixture_image = _discover_recipe_for_arch("x86_64")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            _copy_recipe_tree(root, fixture_image)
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
                                    "image": fixture_image,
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
                launcher,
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
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions)
        result = subprocess.run(
            [
                "just",
                "test-regression",
                "unused-output",
                "unused-assets",
                regressions[0],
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
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions, "expected at least one regression profile")
        launcher = _debug_launcher()
        for name in regressions:
            with self.subTest(regression=name):
                profile, resolved, _ = resolve_regression(name, launcher)
                self.assertEqual(profile.name, name)
                self.assertTrue(profile.machine.is_file())
                for overlay in profile.overlays:
                    self.assertTrue(overlay.is_file())
                subprocess.run(["bash", "-n", str(profile.entry)], check=True)
                if profile.prepare is not None:
                    subprocess.run(
                        ["bash", "-n", str(profile.prepare)], check=True
                    )
                env, unset, shutdown = runtime_environment(profile, resolved)
                expected = _expected_runtime_environment(profile, resolved)
                self.assertEqual((env, unset, shutdown), expected)
                for machine in resolved["machines"]:
                    for device in machine["devices"]:
                        guest = device.get("guest") or {}
                        init = guest.get("initialize")
                        if init is not None:
                            self.assertTrue(Path(init).is_file())
                            subprocess.run(["bash", "-n", init], check=True)

    def test_runtime_overlay_preserves_machine_defaults_and_applies_overrides(
        self,
    ):
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions)
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            launcher = _debug_launcher()
            for regression_name in regressions:
                with self.subTest(regression=regression_name):
                    profile, resolved, recipe = resolve_regression(
                        regression_name, launcher
                    )
                    default_memory = resolved["machines"][0]["vhost"]["memory"]
                    default_cpus = resolved["machines"][0]["vhost"]["cpus"]
                    expected_models = [
                        device["model"]
                        for device in resolved["machines"][0]["devices"]
                    ]
                    inputs_default = Inputs(
                        output=directory,
                        assets=directory / "verified",
                        launcher=launcher,
                        qemu=directory / "qemu",
                        regression=regression_name,
                        boot_timeout=600,
                        test_timeout=300,
                    )
                    overlay_default = (
                        directory / f"{regression_name}-default.yaml"
                    )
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
                    self.assertEqual(
                        [
                            device["model"]
                            for device in resolved_override["devices"]
                        ],
                        expected_models,
                    )
                    if recipe.kernel_file:
                        self.assertEqual(
                            vhost["boot"]["kernel"],
                            str(inputs.assets / recipe.kernel_file),
                        )
                    else:
                        self.assertIsNone(vhost["boot"])


if __name__ == "__main__":
    unittest.main()
