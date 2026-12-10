# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest

from resources.images.recipe import RecipeError, list_recipes, load_recipe


WORKSPACE = Path(__file__).resolve().parents[2]


def _discover_kernel_recipe() -> str:
    for identifier in list_recipes(WORKSPACE):
        if load_recipe(WORKSPACE, identifier).kernel_file is not None:
            return identifier
    raise AssertionError("no direct-kernel OS image recipe found")


RECIPE = _discover_kernel_recipe()


class ImageRecipeTests(unittest.TestCase):
    def test_recipe_identity_comes_from_its_directory(self):
        self.assertIn(RECIPE, list_recipes(WORKSPACE))
        recipe = load_recipe(WORKSPACE, RECIPE)
        (
            distribution,
            release,
            architecture,
            software,
            software_release,
        ) = RECIPE.split("/")
        self.assertEqual(recipe.distribution, distribution)
        self.assertEqual(recipe.release, release)
        self.assertEqual(recipe.architecture, architecture)
        self.assertEqual(recipe.software, software)
        self.assertEqual(recipe.software_release, software_release)
        self.assertEqual(len(recipe.base_sha256), 64)
        self.assertIsNotNone(recipe.kernel_file)

        metadata = tomllib.loads(
            recipe.recipe_file.read_text(encoding="utf-8")
        )
        for duplicate in (
            "id", "role", "distribution", "release", "architecture",
        ):
            with self.subTest(duplicate=duplicate):
                self.assertNotIn(duplicate, metadata)
        self.assertNotIn("rocm_release", metadata["provision"]["variables"])

    def test_recipe_outputs_and_sources_stay_in_the_workspace(self):
        recipe = load_recipe(WORKSPACE, RECIPE)
        self.assertTrue(
            recipe.output_path(WORKSPACE).is_relative_to(WORKSPACE)
        )
        self.assertTrue(recipe.playbook_file.is_relative_to(WORKSPACE))
        for path in recipe.provision_files.values():
            self.assertTrue(path.is_relative_to(WORKSPACE))

    def test_recipe_image_inputs_are_present_and_device_free(self):
        for identifier in list_recipes(WORKSPACE):
            recipe = load_recipe(WORKSPACE, identifier)
            for name, path in recipe.provision_files.items():
                with self.subTest(recipe=identifier, input_name=name):
                    self.assertFalse(
                        path.is_relative_to(WORKSPACE / "resources/devices"),
                        f"OS image recipe must not bake device files: {path}",
                    )
                    self.assertFalse(
                        path.is_relative_to(
                            WORKSPACE / "third_party/gem5-resources"
                        ),
                        f"OS image recipe must not require gem5-resources: {path}",
                    )
                    if path.is_relative_to(WORKSPACE / "build/qemu"):
                        continue
                    self.assertTrue(
                        path.resolve().is_relative_to(WORKSPACE),
                        f"image input is outside the workspace: {path}",
                    )
                    self.assertTrue(
                        path.is_file(), f"missing image input: {path}"
                    )

    def test_recipe_identifier_rejects_parent_traversal(self):
        with self.assertRaises(RecipeError):
            load_recipe(WORKSPACE, "../../outside")

    def test_recipe_identifier_requires_the_five_level_hierarchy(self):
        recipe = load_recipe(WORKSPACE, RECIPE)
        four_level = Path(RECIPE).parent.as_posix()
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            recipe_directory = (
                workspace / "resources/images/recipes" / four_level
            )
            recipe_directory.parent.mkdir(parents=True)
            shutil.copytree(recipe.directory, recipe_directory)

            with self.assertRaisesRegex(
                RecipeError, "five path components"
            ):
                load_recipe(workspace, four_level)

    def test_result_kernel_must_name_a_declared_result_file(self):
        recipe = load_recipe(WORKSPACE, RECIPE)
        with tempfile.TemporaryDirectory() as name:
            workspace = Path(name)
            recipe_directory = (
                workspace / "resources/images/recipes" / RECIPE
            )
            recipe_directory.parent.mkdir(parents=True)
            shutil.copytree(recipe.directory, recipe_directory)
            recipe_file = recipe_directory / "recipe.toml"
            content = recipe_file.read_text(encoding="utf-8")
            current = f'[result]\nkernel = "{recipe.kernel_file}"'
            mismatch = '[result]\nkernel = "missing"'
            self.assertIn(current, content)
            recipe_file.write_text(
                content.replace(current, mismatch, 1), encoding="utf-8"
            )

            with self.assertRaisesRegex(
                RecipeError,
                "result.kernel must name a declared result file",
            ):
                load_recipe(workspace, RECIPE)

    def test_bundle_metadata_names_cannot_be_provisioning_outputs(self):
        recipe = load_recipe(WORKSPACE, RECIPE)
        first_output = recipe.result_files[0].name
        reserved_names = ("disk", "manifest.json", "packer.log", "build.log")
        for reserved_name in reserved_names:
            with self.subTest(output_name=reserved_name):
                with tempfile.TemporaryDirectory() as name:
                    workspace = Path(name)
                    recipe_directory = (
                        workspace / "resources/images/recipes" / RECIPE
                    )
                    recipe_directory.parent.mkdir(parents=True)
                    shutil.copytree(recipe.directory, recipe_directory)
                    recipe_file = recipe_directory / "recipe.toml"
                    content = recipe_file.read_text(encoding="utf-8")
                    content = content.replace(
                        f'name = "{first_output}"',
                        f'name = "{reserved_name}"',
                        1,
                    )
                    recipe_file.write_text(content, encoding="utf-8")

                    with self.assertRaisesRegex(RecipeError, "is reserved"):
                        load_recipe(workspace, RECIPE)


if __name__ == "__main__":
    unittest.main()
