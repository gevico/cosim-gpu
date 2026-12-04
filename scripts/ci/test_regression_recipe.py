# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import tempfile
import subprocess
import shutil
import re

from scripts.ci.run_regression import guest_command
import unittest

from resources.regression import load_profile


class RegressionRecipeTests(unittest.TestCase):
    def test_non_amd_suite_needs_no_vendor_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile.toml"
            suite = root / "tests/recipes/tt-fixture"
            suite.mkdir(parents=True)
            (root / "machine.yaml").write_text("version: 1\n")
            (root / "prepare.sh").write_text("true\n")
            (root / "kernel.py").write_text("print('TT verified')\n")
            (suite / "run.sh").write_text(
                'test "$1" = matmul\npython3 "$(dirname "$0")/kernel.py"\n'
            )
            (suite / "recipe.toml").write_text("""entry = "run.sh"
[files]
"kernel.py" = "kernel.py"
[[workloads]]
name = "matmul"
source = "kernel.py"
pass_pattern = "(?m)^TT verified$"
""")
            profile.write_text("""machine = "machine.yaml"
prepare = "prepare.sh"
suite = "tt-fixture"
shutdown = "lifeline"
""")
            loaded = load_profile(root, profile)
            self.assertEqual(loaded.workloads[0]["name"], "matmul")
            self.assertEqual(loaded.environment, {})
            self.assertEqual(loaded.files["kernel.py"], root / "kernel.py")
            self.assertEqual(loaded.entry, suite / "run.sh")
            share = root / "shared path"
            share.mkdir()
            shutil.copy2(loaded.entry, share / "entry.sh")
            shutil.copy2(loaded.prepare, share / "prepare.sh")
            shutil.copy2(root / "kernel.py", share / "kernel.py")
            output = subprocess.check_output(
                [
                    "bash",
                    "-c",
                    guest_command(loaded, str(share), "matmul", 10),
                ],
                text=True,
            )
            self.assertRegex(output, loaded.workloads[0]["pass_pattern"])

    def test_prepare_exit_trap_runs_when_entry_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile.toml"
            suite = root / "tests/recipes/tt-fixture"
            suite.mkdir(parents=True)
            (root / "machine.yaml").write_text("version: 1\n")
            (root / "prepare.sh").write_text(
                "trap 'echo PREPARE_DIAGNOSTICS' EXIT\n"
            )
            (root / "kernel.py").write_text("exit(1)\n")
            (suite / "run.sh").write_text("exit 7\n")
            (suite / "recipe.toml").write_text(
                'entry = "run.sh"\n[files]\n[[workloads]]\n'
                'name = "matmul"\nsource = "kernel.py"\npass_pattern = "ok"\n'
            )
            profile.write_text(
                'machine = "machine.yaml"\nprepare = "prepare.sh"\n'
                'suite = "tt-fixture"\nshutdown = "lifeline"\n'
            )
            loaded = load_profile(root, profile)
            share = root / "share"
            share.mkdir()
            shutil.copy2(loaded.entry, share / "entry.sh")
            shutil.copy2(loaded.prepare, share / "prepare.sh")
            result = subprocess.run(
                ["bash", "-c", guest_command(loaded, str(share), "matmul", 10)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 7)
            self.assertIn("PREPARE_DIAGNOSTICS", result.stdout)

    def test_suite_cannot_escape_library(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile.toml"
            profile.write_text(
                'machine="m"\nprepare="p"\nsuite="../outside"\nshutdown="lifeline"\n'
            )
            with self.assertRaises(ValueError):
                load_profile(root, profile)


if __name__ == "__main__":
    unittest.main()
