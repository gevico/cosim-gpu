# SPDX-License-Identifier: Apache-2.0

"""Build gem5 through its SCons interface."""

import os
import subprocess

from resources.simulators.recipe import SimulatorRecipe


def build(
    recipe: SimulatorRecipe,
    output: str,
    jobs: int,
    scons_args: list[str],
    targets: list[str],
) -> None:
    scratch = output / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, TMPDIR=str(scratch))
    if not (output / "gem5.build/config").is_file():
        subprocess.run(
            [
                "scons",
                "defconfig",
                str(output),
                f"build_opts/{recipe.config}",
            ],
            cwd=recipe.source,
            env=environment,
            check=True,
        )
    subprocess.run(
        [
            "scons",
            *[str(output / target) for target in targets],
            f"-j{jobs}",
            *scons_args,
        ],
        cwd=recipe.source,
        env=environment,
        check=True,
    )
