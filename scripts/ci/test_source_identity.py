# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.ci import runtime_artifact


class SourceIdentityTests(unittest.TestCase):
    def test_inline_backend_source_is_identified_by_its_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backend = root / "resources/simulators/fixture"
            backend.mkdir(parents=True)
            (backend / "recipe.toml").write_text("""schema=1
[source]
path="implementation"
[build]
entry="build.py"
config="default"
binary="model"
[runtime]
""")
            (backend / "build.py").write_text("")
            source = root / "implementation"
            source.mkdir()
            (source / "main.py").write_text("print('model')\n")

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(root), *args], text=True
                ).strip()

            git("init", "--quiet")
            git("add", ".")
            git(
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "fixture",
            )
            expected = git("rev-parse", "HEAD:implementation")
            with patch.object(runtime_artifact, "ROOT", root):
                identity = runtime_artifact.source_identity("fixture")
            self.assertEqual(
                identity,
                {"project": git("rev-parse", "HEAD"), "simulator": expected},
            )


if __name__ == "__main__":
    unittest.main()
