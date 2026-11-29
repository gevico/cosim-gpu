# SPDX-License-Identifier: Apache-2.0
"""Gitlinks have no source text in which to put an SPDX header."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]


class GitlinkLicenseTests(unittest.TestCase):
    def check(self, name, mode, contents):
        patch = (f"diff --git a/{name} b/{name}\nnew file mode {mode}\n"
                 f"index 0000000..1234567\n--- /dev/null\n+++ b/{name}\n"
                 f"@@ -0,0 +1 @@\n+{contents}\n")
        return subprocess.run(
            ["perl", str(ROOT / "scripts/host/checkpatch.pl"),
             "--no-signoff", "--no-tree", "-"], input=patch,
            text=True, capture_output=True)

    def test_gitlink_does_not_require_a_source_license_header(self):
        result = self.check("third_party/example", "160000",
                            "Subproject commit " + "a" * 40)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_regular_source_still_requires_spdx(self):
        result = self.check("example.py", "100644", "print(1)")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires 'SPDX-License-Identifier'", result.stdout)
