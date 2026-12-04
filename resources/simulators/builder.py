# SPDX-License-Identifier: Apache-2.0

"""Build simulator binaries from their tool recipes."""

import json
import runpy

from .recipe import SimulatorRecipe, relative


def build_recipe(
    recipe: SimulatorRecipe,
    output: str,
    jobs: int,
    build_args: list[str],
    targets: list[str] | None = None,
) -> None:
    if jobs < 1:
        raise ValueError("build jobs must be positive")
    output = recipe.build_directory(output)
    output.mkdir(parents=True, exist_ok=True)
    entry = runpy.run_path(str(recipe.build_entry)).get("build")
    if not callable(entry):
        raise ValueError("simulator build entry must export build")
    targets = sorted({recipe.binary, *(targets or [])})
    for target in targets:
        relative(target)
    entry(recipe, output, jobs, [*recipe.arguments, *build_args], targets)
    artifacts = list(recipe.artifact_paths(output, targets))
    (output / "build-targets.json").write_text(json.dumps(artifacts) + "\n")
