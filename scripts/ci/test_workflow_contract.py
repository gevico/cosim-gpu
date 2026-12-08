# SPDX-License-Identifier: Apache-2.0

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from resources.images.recipe import list_recipes
from scripts.ci.plan import catalog, runtime_artifact_root, select

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return yaml.load(
        (ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = catalog()

    def test_every_image_recipe_is_covered_by_at_least_one_regression(self):
        covered = {
            image
            for row in self.index.values()
            for image in row["images"]
        }
        self.assertEqual(covered, set(list_recipes(ROOT)))

    def test_manual_selection_builds_only_the_machine_dependencies(self):
        expectations = {
            "ubuntu-mi300x": (
                ["ubuntu/24.04/x86_64/rocm/7.0"],
                {"qemu", "gem5"},
            ),
            "ubuntu-mi455x": (
                ["ubuntu/24.04/x86_64/rocm/10.3"],
                {"qemu", "rocjitsu"},
            ),
            "ubuntu-wormhole": (
                ["ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre"],
                {"qemu", "ttsim"},
            ),
            "openruyi-mi300x": (
                ["openruyi/2026.09/riscv64/rocm/7.2.4"],
                {"qemu", "gem5"},
            ),
            "ubuntu/24.04/x86_64/rocm/7.0": (
                ["ubuntu/24.04/x86_64/rocm/7.0"],
                {"qemu", "gem5"},
            ),
        }
        for requested, (recipes, expected) in expectations.items():
            with self.subTest(requested=requested):
                result = select(self.index, [], requested=requested)
                self.assertEqual(result["recipes"], recipes)
                builds = result["simulators"]["include"]
                self.assertEqual({row["simulator"] for row in builds}, expected)
                self.assertEqual(len(builds), len(expected))

    def test_cross_recipe_input_selects_all_its_consumers(self):
        result = select(
            self.index,
            [
                "resources/images/recipes/ubuntu/24.04/x86_64/rocm/7.0/files/serial-getty-override.conf"
            ],
        )
        self.assertEqual(
            result["regressions"],
            ["ubuntu-mi300x", "ubuntu-mi455x", "ubuntu-wormhole"],
        )

    def test_unrelated_device_changes_do_not_select_other_simulators(self):
        result = select(
            self.index, ["resources/devices/gpu/mi455x/rocjitsu-model.yaml"]
        )
        self.assertEqual(result["regressions"], ["ubuntu-mi455x"])
        self.assertEqual(
            {row["simulator"] for row in result["simulators"]["include"]},
            {"qemu", "rocjitsu"},
        )

    def test_multiple_regressions_sharing_one_image_group_into_one_job(self):
        index = {
            "ubuntu-dev-a": {
                "images": ["ubuntu/24.04/x86_64/rocm/7.0"],
                "inputs": ["resources/devices/a"],
                "builds": {"qemu": ["qemu-system-x86_64"], "sim-a": ["a"]},
            },
            "ubuntu-dev-b": {
                "images": ["ubuntu/24.04/x86_64/rocm/7.0"],
                "inputs": ["resources/devices/b"],
                "builds": {"qemu": ["qemu-system-x86_64"], "sim-b": ["b"]},
            },
        }
        result = select(index, [], full=True)
        self.assertEqual(
            result["regressions"], ["ubuntu-dev-a", "ubuntu-dev-b"]
        )
        self.assertEqual(
            result["groups"]["include"],
            [
                {
                    "recipe": "ubuntu/24.04/x86_64/rocm/7.0",
                    "regressions": '["ubuntu-dev-a", "ubuntu-dev-b"]',
                }
            ],
        )

    def test_all_recipes_share_one_build_per_simulator_with_all_qemu_targets(
        self,
    ):
        result = select(self.index, [], full=True)
        builds = result["simulators"]["include"]
        self.assertEqual(
            [row["simulator"] for row in builds],
            ["gem5", "qemu", "rocjitsu", "ttsim"]
        )
        qemu = next(row for row in builds if row["simulator"] == "qemu")
        self.assertEqual(
            set(json.loads(qemu["targets"])),
            {"qemu-system-x86_64", "qemu-system-riscv64"},
        )

    def test_new_non_amd_backend_needs_only_resource_records(self):
        index = {
            "tt-case": {
                "images": ["os/1/riscv64/tt/1"],
                "inputs": ["resources/devices/tt/card", "third_party/tt"],
                "builds": {"tt-model": ["tt-sim"], "vm": ["vm-riscv64"]},
            }
        }
        result = select(index, ["resources/devices/tt/card/model.json"])
        self.assertEqual(result["regressions"], ["tt-case"])
        self.assertEqual(
            [row["simulator"] for row in result["simulators"]["include"]],
            ["tt-model", "vm"],
        )

    def test_docs_and_meta_skip_while_shared_changes_require_complete_gate(self):
        for skipped in (
            "docs/en/index.rst",
            "AGENTS.md",
            "README.md",
            "MAINTAINERS.yml",
        ):
            with self.subTest(path=skipped):
                self.assertFalse(select(self.index, [skipped])["regression"])
        for path in (
            "scripts/ci/plan.py",
            "tests/regressions/removed.toml",
        ):
            self.assertEqual(
                select(self.index, [path])["regressions"], sorted(self.index)
            )
        with self.assertRaisesRegex(ValueError, "unknown regression or image"):
            select(self.index, [], requested="absent")


class WorkflowContracts(unittest.TestCase):
    def test_all_selected_producers_and_consumers_gate_success(self):
        jobs = workflow("build.yml")["jobs"]
        self.assertEqual(
            set(jobs["regression"]["needs"]),
            {"changes", "environment", "recipes", "build-simulators"},
        )
        self.assertEqual(
            jobs["build-simulators"]["name"], "${{ matrix.label }}"
        )
        self.assertIn(
            "outputs.simulators", jobs["build-simulators"]["strategy"]["matrix"]
        )
        self.assertIn(
            "outputs.groups", jobs["recipes"]["strategy"]["matrix"]
        )
        self.assertNotIn("build-simulators", jobs["recipes"]["needs"])
        publication = next(
            step
            for step in jobs["build-simulators"]["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact@")
        )
        self.assertEqual(
            publication["with"]["name"],
            "${{ matrix.simulator }}-runtime-${{ github.run_id }}-${{ github.run_attempt }}",
        )

    def test_gate_rejects_skipped_required_producers(self):
        command = workflow("build.yml")["jobs"]["regression"]["steps"][0]["run"]
        for required, builds, recipes, environment, expected in (
            ("true", "success", "success", "success", 0),
            ("true", "skipped", "success", "success", 1),
            ("true", "success", "skipped", "success", 1),
            ("false", "skipped", "skipped", "skipped", 0),
        ):
            with self.subTest(
                required=required, builds=builds, recipes=recipes
            ):
                result = subprocess.run(
                    ["bash", "-e", "-c", command],
                    env={
                        **os.environ,
                        "FAILED": "false",
                        "REQUIRED": required,
                        "BUILDS": builds,
                        "RECIPES": recipes,
                        "ENVIRONMENT": environment,
                    },
                )
                self.assertEqual(result.returncode, expected)

    def test_images_prepare_before_waiting_for_device_builds(self):
        job = workflow("image.yml")["jobs"]["image"]
        self.assertEqual(job["env"]["COSIM_ENV"], "container")
        steps = job["steps"]
        commands = [step.get("run", "") for step in steps]

        def position(fragment):
            return next(
                i for i, command in enumerate(commands) if fragment in command
            )

        self.assertLess(position("--role vhost"), position("just build-image"))
        self.assertLess(position("just build-image"), position("--role device"))
        self.assertLess(
            position("just ci-restore-runtimes"),
            position("just test-regression"),
        )
        for step in steps:
            if "just test-regression" in step.get("run", ""):
                self.assertNotIn("if", step)
                self.assertNotIn("--backend", step["run"])
                effective = step.get("env", {}).get(
                    "COSIM_ENV", job["env"]["COSIM_ENV"]
                )
                self.assertEqual(effective, "container")
        self.assertEqual(steps[-1]["if"], "always()")

    def test_runtime_artifact_root_supports_flat_and_nested_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "manifest.json").write_text("{}\n")
            self.assertEqual(
                runtime_artifact_root(root, "qemu-runtime-1-1", 1), root
            )
            self.assertEqual(
                runtime_artifact_root(root, "qemu-runtime-1-1", 2),
                root / "qemu-runtime-1-1",
            )
            nested = root / "gem5-runtime-1-1"
            nested.mkdir()
            (nested / "manifest.json").write_text("{}\n")
            self.assertEqual(
                runtime_artifact_root(root, "gem5-runtime-1-1", 1), nested
            )
            self.assertEqual(
                runtime_artifact_root(root, "gem5-runtime-1-1", 2), nested
            )


if __name__ == "__main__":
    unittest.main()
