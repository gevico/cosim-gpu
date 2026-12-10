# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts.ci import development_image
from scripts.ci.runtime_artifact import sha256


class DevelopmentEnvironmentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in (
            "justfile",
            "scripts/ci/ci.just",
            "scripts/host/Dockerfile.dev",
            "scripts/host/dev.sh",
            "scripts/ci/development_image.py",
        ):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(development_image.ROOT / name, target)
        self.enterContext(patch.object(development_image, "ROOT", self.root))

    def test_build_command_and_implementation_invalidate_environment_cache(
        self,
    ):
        original = development_image.key()
        path = self.root / "justfile"
        path.write_text(
            path.read_text().replace(
                "docker build --platform", "docker build --pull --platform"
            )
        )
        self.assertNotEqual(development_image.key(), original)
        changed = development_image.key()
        path = self.root / "scripts/host/Dockerfile.dev"
        path.write_text(path.read_text() + "\nRUN true\n")
        self.assertNotEqual(development_image.key(), changed)

    def test_archive_checksum_is_required_before_loading_the_image(self):
        archive = self.root / "image.tar.gz"
        archive.write_bytes(b"opaque archived container image")
        manifest = {
            "version": 1,
            "key": development_image.key(),
            "image": "test-image",
            "image_id": "sha256:known",
            "sha256": sha256(archive),
        }
        (self.root / "manifest.json").write_text(json.dumps(manifest))
        with patch.object(
            development_image.subprocess, "run"
        ) as docker, patch.object(
            development_image, "image_id", return_value="sha256:known"
        ), patch.object(
            development_image, "key", return_value=manifest["key"]
        ):
            self.assertEqual(
                development_image.restore(self.root, "test-image"),
                "sha256:known",
            )
            self.assertEqual(docker.call_count, 1)
            archive.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum"):
                development_image.restore(self.root, "test-image")
            self.assertEqual(docker.call_count, 1)


if __name__ == "__main__":
    unittest.main()
