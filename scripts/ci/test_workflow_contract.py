# SPDX-License-Identifier: Apache-2.0

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from resources.execution import dependencies, inspect
from resources.images.recipe import list_recipes, load_recipe
from resources.regression import list_regressions, load_regression
from scripts.ci.plan import catalog, runtime_artifact_root, select
from scripts.ci.run_regression import resolve_regression, runtime_environment

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return yaml.load(
        (ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def debug_launcher() -> Path:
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


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.launcher = debug_launcher()
        cls.index = catalog(ROOT, launcher=cls.launcher)

    def test_every_image_recipe_is_covered_by_at_least_one_regression(self):
        covered = {
            image
            for row in self.index.values()
            for image in row["images"]
        }
        self.assertEqual(covered, set(list_recipes(ROOT)))

    def test_manual_selection_builds_only_the_machine_dependencies(self):
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions)
        for name in regressions:
            with self.subTest(requested=name):
                profile = load_regression(ROOT, name)
                plan = dependencies(
                    inspect(
                        profile.machine,
                        ROOT,
                        launcher=self.launcher,
                        overlays=profile.overlays,
                    )
                )
                result = select(self.index, [], requested=name)
                self.assertEqual(result["regressions"], [name])
                self.assertEqual(result["recipes"], plan["images"])
                builds = result["simulators"]["include"]
                self.assertEqual(
                    {row["simulator"] for row in builds},
                    set(plan["simulators"]),
                )
                self.assertEqual(len(builds), len(plan["simulators"]))

        for image in list_recipes(ROOT):
            with self.subTest(requested=image):
                expected_regressions = sorted(
                    name
                    for name, row in self.index.items()
                    if image in row["images"]
                )
                expected_simulators = {
                    sim
                    for name in expected_regressions
                    for sim in self.index[name]["builds"]
                }
                result = select(self.index, [], requested=image)
                self.assertEqual(result["regressions"], expected_regressions)
                self.assertEqual(result["recipes"], [image])
                builds = result["simulators"]["include"]
                self.assertEqual(
                    {row["simulator"] for row in builds},
                    expected_simulators,
                )

    def test_cross_recipe_input_selects_all_its_consumers(self):
        consumers: dict[str, set[str]] = {}
        for name, row in self.index.items():
            for identifier in row["images"]:
                recipe = load_recipe(ROOT, identifier)
                for path in recipe.provision_files.values():
                    relative = path.resolve().relative_to(ROOT).as_posix()
                    consumers.setdefault(relative, set()).add(name)

        shared = {
            path: sorted(names)
            for path, names in sorted(consumers.items())
            if len(names) >= 2
        }
        self.assertTrue(shared, "expected shared image inputs across recipes")
        self.assertIn("resources/images/tasks/serial-console.yml", shared)
        self.assertEqual(
            shared["resources/images/tasks/serial-console.yml"],
            sorted(self.index),
        )
        self.assertIn("resources/images/tasks/disable-periodic-apt.yml", shared)
        self.assertLess(
            len(shared["resources/images/tasks/disable-periodic-apt.yml"]),
            len(self.index),
        )
        for path, expected_regressions in shared.items():
            with self.subTest(shared_input=path):
                result = select(self.index, [path])
                self.assertEqual(result["regressions"], expected_regressions)
        self.assertEqual(
            select(
                self.index, ["resources/images/ansible/fetch-results.yml"]
            )["regressions"],
            sorted(self.index),
        )

    def test_unrelated_device_changes_do_not_select_other_simulators(self):
        owners: dict[str, set[str]] = {}
        for name, row in self.index.items():
            for item in row["inputs"]:
                if item.startswith("resources/devices/") and (
                    ROOT / item
                ).is_file():
                    owners.setdefault(item, set()).add(name)
        scoped_device_inputs = [
            (path, sorted(names))
            for path, names in sorted(owners.items())
            if 0 < len(names) < len(self.index)
        ]
        self.assertTrue(
            scoped_device_inputs,
            "expected at least one device file scoped to a subset of "
            "regressions",
        )
        for path, expected_regressions in scoped_device_inputs:
            with self.subTest(
                device_input=path, regressions=expected_regressions
            ):
                result = select(self.index, [path])
                self.assertEqual(result["regressions"], expected_regressions)
                simulators = {
                    row["simulator"]
                    for row in result["simulators"]["include"]
                }
                expected_simulators = {
                    sim
                    for name in expected_regressions
                    for sim in self.index[name]["builds"]
                }
                self.assertEqual(simulators, expected_simulators)

    def test_multiple_regressions_sharing_one_image_group_into_one_job(self):
        image = list_recipes(ROOT)[0]
        index = {
            "case-dev-a": {
                "images": [image],
                "inputs": ["resources/devices/a"],
                "builds": {"qemu": ["qemu-system-x86_64"], "sim-a": ["a"]},
            },
            "case-dev-b": {
                "images": [image],
                "inputs": ["resources/devices/b"],
                "builds": {"qemu": ["qemu-system-x86_64"], "sim-b": ["b"]},
            },
        }
        result = select(index, [], full=True)
        self.assertEqual(
            result["regressions"], ["case-dev-a", "case-dev-b"]
        )
        self.assertEqual(
            result["groups"]["include"],
            [
                {
                    "recipe": image,
                    "regressions": '["case-dev-a", "case-dev-b"]',
                }
            ],
        )

    def test_all_recipes_share_one_build_per_simulator_with_all_qemu_targets(
        self,
    ):
        result = select(self.index, [], full=True)
        builds = result["simulators"]["include"]
        expected_targets: dict[str, set[str]] = {}
        for row in self.index.values():
            for simulator, targets in row["builds"].items():
                expected_targets.setdefault(simulator, set()).update(targets)
        self.assertEqual(
            [row["simulator"] for row in builds], sorted(expected_targets)
        )
        for row in builds:
            self.assertEqual(
                set(json.loads(row["targets"])),
                expected_targets[row["simulator"]],
            )
        expected_qemu_targets = {
            f"qemu-system-{load_recipe(ROOT, image).architecture}"
            for row in self.index.values()
            for image in row["images"]
        }
        qemu = next(row for row in builds if row["simulator"] == "qemu")
        self.assertTrue(
            expected_qemu_targets <= set(json.loads(qemu["targets"]))
        )

    def test_new_non_amd_backend_is_discovered_end_to_end_by_catalog_and_select(
        self,
    ):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            shutil.copytree(
                ROOT / "resources/vhosts", root / "resources/vhosts"
            )
            shutil.copytree(
                ROOT / "resources/images/tasks",
                root / "resources/images/tasks",
            )
            shutil.copytree(
                ROOT / "resources/images/ansible",
                root / "resources/images/ansible",
            )
            (root / ".gitmodules").write_text("")
            qemu_sim = root / "resources/simulators/qemu"
            qemu_sim.mkdir(parents=True)
            shutil.copy2(
                ROOT / "resources/simulators/qemu/recipe.toml", qemu_sim
            )
            (qemu_sim / "build.py").write_text("")
            (root / "third_party/qemu").mkdir(parents=True)

            tt_sim = root / "resources/simulators/tt-model"
            tt_sim.mkdir(parents=True)
            (root / "third_party/tt-model").mkdir(parents=True)
            (tt_sim / "recipe.toml").write_text(
                'schema = 1\n[source]\npath = "third_party/tt-model"\n'
                '[build]\nentry = "build.py"\nconfig = "Release"\n'
                'binary = "tt-sim"\n[runtime]\n'
            )
            (tt_sim / "build.py").write_text("")

            device_dir = root / "resources/devices/accelerator/tt-card"
            device_dir.mkdir(parents=True)
            (device_dir / "device.toml").write_text(
                "schema = 1\n[pci]\nvendor_id = 0x1e52\ndevice_id = 0x401e\n"
            )
            (device_dir / "model.json").write_text('{"card": "tt"}\n')
            (device_dir / "tt-model.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "recipe": {
                            "simulator": "tt-model",
                            "kind": "tt-card",
                            "model": "model.json",
                            "ready_log": "ready",
                            "runtime": {
                                "command": (
                                    '["{{ entry }}", "--sock", "{{ socket }}",'
                                    ' "--model", "{{ model_file }}"]'
                                )
                            },
                            "defaults": {"memory_regions": []},
                            "requirements": {
                                "memory_map": False,
                                "regions": {},
                            },
                            "parameters": {},
                        },
                        "templates": {
                            "tt-card": {
                                "recipe": "accelerator/tt-card/tt-model",
                            }
                        },
                    }
                )
            )

            image_id = "debian/13/x86_64/tt-kmd/1.0"
            image_dir = root / "resources/images/recipes" / image_id
            image_dir.mkdir(parents=True)
            (image_dir / "recipe.toml").write_text(
                "schema = 2\n"
                '[base]\nurl = "https://example.invalid/debian.qcow2"\n'
                f'sha256 = "{"0" * 64}"\nformat = "qcow2"\n'
                '[provision]\nimage_name = "tt"\ndisk_size = "8000M"\n'
                'disk_format = "qcow2"\ncpus = 2\nmemory_mb = 2048\n'
                'ssh_username = "debian"\naccelerator = "kvm"\n'
                'machine_type = "q35"\ncpu_model = "host"\n'
                'playbook = "provision.yml"\n'
                "[provision.variables]\n"
                "[provision.files]\n"
                'serial_console = "resources/images/tasks/serial-console.yml"\n'
                'defer_drivers = "resources/images/tasks/defer-drivers.yml"\n'
                "[result]\n"
            )
            (image_dir / "provision.yml").write_text(
                "- name: Provision tt\n  hosts: default\n  tasks: []\n"
            )

            machines = root / "resources/machines"
            machines.mkdir(parents=True)
            (machines / "tt-card.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "imports": [
                            "vhosts/qemu.yaml",
                            "devices/accelerator/tt-card/tt-model.yaml",
                        ],
                        "machines": [
                            {
                                "id": "m0",
                                "vhost": {
                                    "use": "vhost-x86",
                                    "image": image_id,
                                },
                                "devices": [{"use": "tt-card"}],
                            }
                        ],
                    }
                )
            )

            suite = root / "tests/recipes/tt"
            suite.mkdir(parents=True)
            (suite / "run.sh").write_text("echo TT_OK\n")
            (suite / "recipe.toml").write_text(
                'entry = "run.sh"\n[files]\n[[workloads]]\nname = "add"\n'
                'source = "tests/recipes/tt/run.sh"\npass_pattern = "TT_OK"\n'
            )

            regressions = root / "tests/regressions"
            regressions.mkdir(parents=True)
            (regressions / "tt-case.toml").write_text(
                'machine = "resources/machines/tt-card.yaml"\nsuite = "tt"\n'
            )

            with patch("scripts.ci.run_regression.ROOT", root), patch.dict(
                os.environ, {"COSIM_WORKSPACE": str(root)}
            ):
                index = catalog(root, launcher=self.launcher)
                profile, resolved, recipe = resolve_regression(
                    "tt-case", self.launcher
                )
            self.assertEqual(list(index), ["tt-case"])
            self.assertEqual(profile.name, "tt-case")
            self.assertEqual(recipe.identifier, image_id)
            self.assertEqual(
                dependencies(resolved),
                {"simulators": ["qemu", "tt-model"], "images": [image_id]},
            )
            env, unset, shutdown = runtime_environment(profile, resolved)
            self.assertNotIn("COSIM_TEST_GPU_ISA", env)
            self.assertNotIn("COSIM_TEST_HIPFLAGS", env)
            self.assertEqual(unset, [])
            self.assertEqual(shutdown, "lifeline")
            (device,) = resolved["machines"][0]["devices"]
            self.assertIsNone((device.get("guest") or {}).get("initialize"))
            for changed in (
                "resources/devices/accelerator/tt-card/model.json",
                "resources/images/tasks/serial-console.yml",
                "resources/images/ansible/fetch-results.yml",
            ):
                with self.subTest(changed=changed):
                    result = select(index, [changed])
                    self.assertEqual(result["regressions"], ["tt-case"])
                    self.assertEqual(result["recipes"], [image_id])
                    self.assertEqual(
                        [
                            row["simulator"]
                            for row in result["simulators"]["include"]
                        ],
                        ["qemu", "tt-model"],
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

    def test_ci_static_checks_validate_image_recipe_syntax(self):
        steps = workflow("ci.yml")["jobs"]["static-checks"]["steps"]
        commands = [step.get("run", "") for step in steps]
        self.assertTrue(
            any("just check-image-syntax" in command for command in commands)
        )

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
