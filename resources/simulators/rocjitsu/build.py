# SPDX-License-Identifier: Apache-2.0

"""Build the rocjitsu executables through CMake."""

import subprocess


def build(recipe, output, jobs, arguments, targets):
    build_targets = {
        "rocjitsu": "rocjitsu_bin",
    }
    if set(targets) - set(build_targets):
        raise ValueError(f"unsupported rocjitsu build outputs: {targets}")
    source = recipe.source / "emulation/rocjitsu"
    cache = output / "CMakeCache.txt"
    configure = []
    if cache.is_file():
        for line in cache.read_text().splitlines():
            if line.startswith("CMAKE_HOME_DIRECTORY:INTERNAL="):
                if line.split("=", 1)[1] != str(source):
                    configure.append("--fresh")
                break
    subprocess.run(
        [
            "cmake",
            *configure,
            "-S",
            str(source),
            "-B",
            str(output),
            "-G",
            "Ninja",
            "-DCMAKE_PROJECT_rocm_jit_suite_INCLUDE="
            + str(recipe.directory / "vfio-gcc.cmake"),
            "-DCMAKE_BUILD_TYPE=" + recipe.config,
            "-DROCJITSU_ENABLE_VFIO=ON",
            "-DBUILD_TESTING=OFF",
            "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=" + str(output),
            "-DFETCHCONTENT_BASE_DIR=" + str(output / "_deps"),
            *arguments,
        ],
        check=True,
    )
    subprocess.run(
        [
            "cmake",
            "--build",
            str(output),
            "--parallel",
            str(jobs),
            "--target",
            *[build_targets[target] for target in targets],
        ],
        check=True,
    )
