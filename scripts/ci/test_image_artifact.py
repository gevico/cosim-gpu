# SPDX-License-Identifier: Apache-2.0

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts.ci import image_artifact
from scripts.ci import verify_image_artifact
from scripts.ci.ci_lifecycle import Lifecycle
from scripts.ci.image_artifact import (
    Scope,
    find_image,
    image_bundle_root,
    image_manifest_member,
    verify_image,
)
from resources.images.bundle import write_manifest
from resources.images.errors import ImageError
from resources.images.fingerprint import digest_json, sha256_file
from resources.images.recipe import list_recipes, load_recipe


WORKSPACE = Path(__file__).resolve().parents[2]
RECIPE_ID = list_recipes(WORKSPACE)[0]
BUILD_IMAGE_ROOT = f"build/images/{RECIPE_ID}"
IMAGE_ROOT = f"images/{RECIPE_ID}"


class PublishedImageReadinessTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.scope = Scope("owner/repo", 7, "topic")
        inputs = {"recipe": RECIPE_ID}
        self.key = digest_json(inputs)
        self.image = image_artifact.PublishedImage(31, 10, {
            "schema": 1, "recipe": RECIPE_ID, "inputs": inputs,
            "input_key": self.key,
        })
        self.enterContext(patch.object(
            verify_image_artifact.time, "monotonic",
            side_effect=lambda: self.now,
        ))
        self.sleep = self.enterContext(patch.object(
            verify_image_artifact.time, "sleep", side_effect=self.advance,
        ))
        self.lookup = self.enterContext(patch.object(
            verify_image_artifact, "find_image", return_value=self.image,
        ))

    def advance(self, seconds):
        self.now += seconds

    def wait(self, lifecycle=None, timeout=12):
        return verify_image_artifact.wait_for_image(
            self.key, self.scope, lifecycle or Lifecycle(), RECIPE_ID,
            timeout=timeout,
        )

    def test_visible_image_returns_without_waiting(self):
        self.assertEqual(self.wait(), self.image)
        self.sleep.assert_not_called()

    def test_publication_delay_retries_the_same_selection(self):
        self.lookup.side_effect = [None, None, self.image]
        self.assertEqual(self.wait(), self.image)
        self.assertGreater(self.now, 0)
        self.assertLess(self.now, 12)
        for call in self.lookup.call_args_list:
            self.assertEqual(call.args[:2], (self.key, self.scope))
            self.assertEqual(call.args[3], RECIPE_ID)

    def test_missing_image_times_out_without_starting_another_lookup(self):
        def missing(*_args):
            self.assertLess(self.now, 12)
            return None

        self.lookup.side_effect = missing
        with self.assertRaisesRegex(TimeoutError, RECIPE_ID):
            self.wait()
        self.assertEqual(self.now, 12)
        self.assertGreater(self.lookup.call_count, 1)

    def test_cancellation_during_lookup_stops_without_sleeping(self):
        lifecycle = Lifecycle()

        def cancel(*_args):
            lifecycle.request("cancelled")
            return None

        self.lookup.side_effect = cancel
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.wait(lifecycle)
        self.sleep.assert_not_called()
        self.assertEqual(self.lookup.call_count, 1)

    def test_lookup_errors_are_not_treated_as_publication_delay(self):
        for error in (ValueError("invalid manifest"), RuntimeError("HTTP 403")):
            with self.subTest(error=error):
                self.lookup.side_effect = error
                with self.assertRaisesRegex(type(error), str(error)):
                    self.wait()
                self.sleep.assert_not_called()

    def test_only_the_positive_publication_check_waits(self):
        self.lookup.side_effect = [None, self.image, None, None, None]
        with tempfile.TemporaryDirectory() as name, patch.object(
            verify_image_artifact.Scope, "environment", return_value=self.scope,
        ), patch.object(
            verify_image_artifact, "github",
            side_effect=image_artifact.ArtifactMissing("HTTP 404"),
        ):
            output = Path(name) / "evidence"
            verify_image_artifact.check(self.key, output, RECIPE_ID)
            verdict = json.loads((output / "verdict.json").read_text())
        self.assertEqual(verdict["status"], "PASS")
        self.assertEqual(self.lookup.call_count, 5)
        self.assertEqual(self.sleep.call_count, 1)


class HistoricalImageReuseTests(unittest.TestCase):
    def records(self, **scope_changes):
        scope = {
            "id": 10,
            "head_repository_id": 7,
            "head_branch": "topic",
            **scope_changes,
        }
        return [
            {
                "id": 31,
                "name": "guest-tag-10-1",
                "expired": False,
                "workflow_run": scope,
            },
            {
                "id": 32,
                "name": "image-logs-tag-10-1",
                "expired": False,
                "size_in_bytes": 1024,
                "workflow_run": scope,
            },
        ]

    def test_later_ci_run_selects_the_earlier_matching_image(self):
        inputs = {"recipe": RECIPE_ID, "files": {"provision.yml": "fixture"}}
        key = digest_json(inputs)
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("manifest.json", json.dumps({
                "schema": 1, "recipe": RECIPE_ID, "inputs": inputs,
                "input_key": key,
            }))
        with patch.dict(os.environ, GITHUB_RUN_ID="11"), patch.object(
            image_artifact, "github", side_effect=[
                json.dumps([{"artifacts": self.records()}]).encode(),
                content.getvalue(),
            ],
        ):
            result = find_image(key, Scope("owner/repo", 7, "topic"),
                                Lifecycle(), RECIPE_ID)
        self.assertIsNotNone(result)
        self.assertEqual(result.run_id, 10)
        self.assertEqual(result.artifact_id, 31)

    def test_history_lookup_preserves_source_and_expiry_isolation(self):
        for records in (self.records(head_branch="another"),
                        self.records(head_repository_id=8), [
                            {**record, "expired": True}
                            for record in self.records()
                        ]):
            with self.subTest(records=records), patch.object(
                image_artifact, "github",
                return_value=json.dumps([{"artifacts": records}]).encode(),
            ) as api:
                self.assertIsNone(find_image(
                    "unused-key", Scope("owner/repo", 7, "topic"),
                    Lifecycle(), RECIPE_ID,
                ))
                self.assertEqual(api.call_count, 1)


class ImageManifestMemberTests(unittest.TestCase):
    def archive_with(self, path: str) -> zipfile.ZipFile:
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr(path, "{}")
        return zipfile.ZipFile(io.BytesIO(content.getvalue()))

    def test_finds_manifest_in_build_rooted_diagnostic_artifact(self):
        path = f"{BUILD_IMAGE_ROOT}/manifest.json"
        with self.archive_with(path) as archive:
            member = image_manifest_member(archive, RECIPE_ID)
        self.assertIsNotNone(member)
        self.assertEqual(member.filename, path)

    def test_finds_manifest_in_existing_diagnostic_artifact(self):
        path = f"{IMAGE_ROOT}/manifest.json"
        with self.archive_with(path) as archive:
            member = image_manifest_member(archive, RECIPE_ID)
        self.assertIsNotNone(member)
        self.assertEqual(member.filename, path)

    def test_finds_manifest_at_the_artifact_root(self):
        with self.archive_with("manifest.json") as archive:
            member = image_manifest_member(archive, RECIPE_ID)
        self.assertIsNotNone(member)
        self.assertEqual(member.filename, "manifest.json")

    def test_missing_manifest_is_ignored(self):
        with self.archive_with(f"{BUILD_IMAGE_ROOT}/build.log") as archive:
            self.assertIsNone(image_manifest_member(archive, RECIPE_ID))

    def test_finds_only_the_requested_recipe_manifest(self):
        recipe = "debian/13/x86_64/rocm/7.1"
        path = f"build/images/{recipe}/manifest.json"
        with self.archive_with(path) as archive:
            member = image_manifest_member(archive, recipe)
            self.assertEqual(member.filename,
                             f"build/images/{recipe}/manifest.json")
            self.assertIsNone(image_manifest_member(archive, RECIPE_ID))


class RecipeArtifactVerificationTests(unittest.TestCase):
    def test_disk_only_recipe_verification_preserves_original_artifacts(self):
        recipe_id = "debian/13/x86_64/rocm/7.1"
        source = Path(__file__).resolve().parents[2]
        qemu_img = source / "build/qemu/qemu-img"
        self.assertTrue(qemu_img.is_file(), "run just build-qemu")
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            helper = workspace / "build/qemu/qemu-img"
            helper.parent.mkdir(parents=True)
            helper.symlink_to(qemu_img)
            directory = workspace / "resources/images/recipes" / recipe_id
            shutil.copytree(source / "resources/images/recipes" / RECIPE_ID,
                            directory)
            metadata = directory / "recipe.toml"
            metadata.write_text(metadata.read_text().split("[result]")[0]
                                + "[result]\n")
            recipe = load_recipe(workspace, recipe_id)
            output = recipe.output_path(workspace)
            output.mkdir(parents=True)
            subprocess.run([helper, "create", "-q", "-f", "qcow2",
                            str(output / "disk"), "1M"], check=True)
            inputs = {"recipe": recipe_id}
            key = digest_json(inputs)
            write_manifest(recipe, {"inputs": inputs, "input_key": key}, output)
            original = sha256_file(output / "disk")
            manifest = (output / "manifest.json").read_bytes()
            with patch.object(image_artifact, "ROOT", workspace):
                self.assertEqual(
                    verify_image(output, key, recipe_id)[0], output
                )
                with self.assertRaises(ImageError):
                    verify_image(output, "different-key", recipe_id)
            self.assertEqual(sha256_file(output / "disk"), original)
            self.assertEqual((output / "manifest.json").read_bytes(), manifest)


class ImageBundleRootTests(unittest.TestCase):
    def test_uses_manifest_at_download_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            download = Path(temporary)
            (download / "manifest.json").write_text("{}\n")

            self.assertEqual(image_bundle_root(download), download)

    def test_finds_manifest_in_nested_download_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            download = Path(temporary)
            bundle = download / "guest-38995128420-1"
            bundle.mkdir()
            (bundle / "manifest.json").write_text("{}\n")

            self.assertEqual(image_bundle_root(download), bundle)

    def test_rejects_ambiguous_nested_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            download = Path(temporary)
            first = download / "first"
            second = download / "second"
            first.mkdir()
            second.mkdir()
            (first / "manifest.json").write_text("{}\n")
            (second / "manifest.json").write_text("{}\n")

            with self.assertRaisesRegex(
                ValueError, "expected one image artifact manifest"
            ):
                image_bundle_root(download)

    def test_github_retries_transient_5xx_and_fails_fast_on_4xx(self):
        sleeps = []
        with patch.object(
            image_artifact.time, "sleep", side_effect=sleeps.append
        ), patch.object(
            image_artifact,
            "_github_once",
            side_effect=[
                image_artifact.TransientGitHubError(
                    "gh: Server Error (HTTP 502)"
                ),
                b'{"ok": true}',
            ],
        ) as once:
            result = image_artifact.github(
                ["repos/owner/repo"], Lifecycle(), attempts=3, base_delay=1.5
            )
        self.assertEqual(result, b'{"ok": true}')
        self.assertEqual(once.call_count, 2)
        self.assertEqual(sleeps, [1.5])
        with patch.object(
            image_artifact.time, "sleep"
        ) as sleep, patch.object(
            image_artifact,
            "_github_once",
            side_effect=image_artifact.ArtifactMissing("HTTP 404"),
        ) as once:
            with self.assertRaises(image_artifact.ArtifactMissing):
                image_artifact.github(["repos/owner/repo"], Lifecycle())
        self.assertEqual(once.call_count, 1)
        sleep.assert_not_called()
