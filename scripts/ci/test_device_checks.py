# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

from scripts.ci.plan import check_devices


class DeviceCheckTests(unittest.TestCase):
    def test_checks_follow_the_device_not_its_shared_simulator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = root / "scripts/host/dev.sh"
            runner.parent.mkdir(parents=True)
            runner.write_text('#!/bin/sh\nexec "$@"\n')
            runner.chmod(0o755)
            checker = root / "check.py"
            checker.write_text("""import json, os
from pathlib import Path
context = json.loads(os.environ["COSIM_DEVICE_CONTEXT"])
with Path("checks.jsonl").open("a") as output:
    output.write(json.dumps({"recipe": context["recipe"], "simulator": context["model"],
                             "binary": os.environ["COSIM_SIMULATOR_BINARY"]}) + "\\n")
""")
            tested = {
                "recipe": "tt/first/native",
                "model": "shared",
                "program": {
                    "env": {"COSIM_SIMULATOR_BINARY": "/selected/model"}
                },
                "checks": {
                    "commands": [[sys.executable, str(checker)]],
                    "sources": [],
                },
            }
            other = {
                "recipe": "tt/second/native",
                "model": "shared",
                "program": {"env": {}},
                "checks": {"commands": [], "sources": []},
            }
            topology = {
                "machines": [
                    {
                        "id": "m0",
                        "devices": [
                            {**tested, "id": "first"},
                            {**tested, "id": "another-instance"},
                            {**other, "id": "different-model"},
                            {
                                **tested,
                                "id": "other-build",
                                "program": {
                                    "env": {
                                        "COSIM_SIMULATOR_BINARY": "/other/model"
                                    }
                                },
                            },
                        ],
                    }
                ]
            }
            check_devices(topology, root)
            records = [
                json.loads(line)
                for line in (root / "checks.jsonl").read_text().splitlines()
            ]
            self.assertEqual(
                records,
                [
                    {
                        "recipe": "tt/first/native",
                        "simulator": "shared",
                        "binary": "/selected/model",
                    },
                    {
                        "recipe": "tt/first/native",
                        "simulator": "shared",
                        "binary": "/other/model",
                    },
                ],
            )

    def test_native_check_uses_selected_program_and_keeps_device_evidence(self):
        repository = Path(__file__).resolve().parents[2]
        declaration = yaml.safe_load(
            (repository / "resources/devices/gpu/mi300x/gem5.yaml").read_text()
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = root / "scripts/host/dev.sh"
            runner.parent.mkdir(parents=True)
            runner.write_text('#!/bin/sh\nexec "$@"\n')
            runner.chmod(0o755)
            checker = root / "resources/devices/gpu/mi300x/check_gem5.py"
            checker.parent.mkdir(parents=True)
            checker.write_text(
                (repository / "resources/devices/gpu/mi300x/check_gem5.py").read_text()
            )
            verifier = root / "third_party/gem5/tests/mi300x/verify.py"
            verifier.parent.mkdir(parents=True)
            verifier.write_text(
                "import json,sys\nfrom pathlib import Path\n"
                'Path("arguments.json").write_text(json.dumps(sys.argv[1:]))\n'
            )
            device = {
                "id": "selected-device",
                "recipe": "gpu/mi300x/gem5",
                "model": "gem5",
                "program": {
                    "binary": "/selected/gem5.opt",
                    "env": {
                        "COSIM_SIMULATOR_BINARY": "/different/default-output"
                    },
                },
                "checks": {
                    "commands": [
                        declaration["recipe"]["checks"]["commands"][0]
                    ],
                    "sources": [],
                },
            }
            check_devices(
                {"machines": [{"id": "m0", "devices": [device]}]}, root
            )
            arguments = json.loads((root / "arguments.json").read_text())
            self.assertEqual(
                arguments[arguments.index("--gem5") + 1], "/selected/gem5.opt"
            )
            self.assertEqual(
                arguments[arguments.index("--output") + 1],
                "artifacts/regression/model/selected-device",
            )


if __name__ == "__main__":
    unittest.main()
