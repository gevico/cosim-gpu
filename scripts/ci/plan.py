# SPDX-License-Identifier: Apache-2.0

"""Select CI resources by following the same recipes as local execution."""

import argparse
import json
import os
from pathlib import Path
import subprocess

from resources.execution import (
    ROOT,
    dependencies,
    inspect,
    sources,
    submodule_paths,
    targets,
    topology_files,
)
from resources.images.recipe import load_recipe
from resources.images.toolchain import RESULT_FETCH_PLAYBOOK
from resources.regression import list_regressions, load_regression
from resources.simulators.recipe import load_recipe as simulator_recipe

NON_EXECUTION_PREFIXES = ("docs/",)
NON_EXECUTION_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "LICENSE",
    "MAINTAINERS.yml",
    "README.md",
    "README.zh.md",
}


def producer_name(simulator: str) -> str:
    return f"Build simulator ({simulator})"


def catalog(workspace: Path = ROOT, launcher: Path | None = None) -> dict:
    result = {}
    for name in list_regressions(workspace):
        profile = load_regression(workspace, name)
        topology = inspect(
            profile.machine,
            workspace,
            launcher=launcher,
            overlays=profile.overlays,
        )
        plan = dependencies(topology)
        inputs = [
            *profile.inputs,
            *profile.files.values(),
            *topology_files(topology, workspace),
        ]
        for identifier in plan["images"]:
            recipe = load_recipe(workspace, identifier)
            inputs.extend(
                (
                    recipe.directory,
                    workspace / RESULT_FETCH_PLAYBOOK,
                    *recipe.provision_files.values(),
                )
            )
        builds = {}
        for simulator_name in plan["simulators"]:
            simulator = simulator_recipe(workspace, simulator_name)
            inputs.extend((simulator.directory, simulator.source))
            builds[simulator_name] = targets(
                topology, simulator_name, workspace
            )
        for machine in topology["machines"]:
            for device in machine["devices"]:
                inputs.extend(map(Path, device["checks"]["sources"]))
        inputs.extend(
            workspace / path for path in submodule_paths(workspace, inputs)
        )
        result[name] = {
            "images": plan["images"],
            "inputs": sorted(
                {
                    path.resolve().relative_to(workspace).as_posix()
                    for path in inputs
                    if path.resolve().is_relative_to(workspace)
                }
            ),
            "builds": builds,
        }
    return result


def select(index: dict, paths: list[str], requested="", full=False) -> dict:
    if requested:
        if requested in index:
            selected = {requested}
        else:
            matched = {
                name
                for name, row in index.items()
                if requested in row.get("images", ())
            }
            if not matched:
                raise ValueError(f"unknown regression or image: {requested}")
            selected = matched
    else:
        selected = set(index) if full else set()
        for path in paths:
            if (
                path.startswith(NON_EXECUTION_PREFIXES)
                or path in NON_EXECUTION_FILES
            ):
                continue
            affected = {
                name
                for name, row in index.items()
                if any(
                    path == item or path.startswith(item + "/")
                    for item in row["inputs"]
                )
            }
            if not affected:
                # Shared orchestration and removed declarations require a complete gate.
                affected = set(index)
            selected.update(affected)
    builds = {}
    grouped: dict[str, list[str]] = {}
    for name in sorted(selected):
        row = index[name]
        for sim_name, binaries in row["builds"].items():
            builds.setdefault(sim_name, set()).update(binaries)
        images = row.get("images", ())
        if len(images) != 1:
            raise ValueError(
                f"CI regression {name} must reference exactly one guest image"
            )
        grouped.setdefault(images[0], []).append(name)
    return {
        "regressions": sorted(selected),
        "recipes": sorted(grouped),
        "groups": {
            "include": [
                {
                    "recipe": image,
                    "regressions": json.dumps(names),
                }
                for image, names in sorted(grouped.items())
            ]
        },
        "regression": bool(selected),
        "simulators": {
            "include": [
                {
                    "simulator": name,
                    "label": producer_name(name),
                    "targets": json.dumps(sorted(binaries)),
                }
                for name, binaries in sorted(builds.items())
            ]
        },
    }


def _parse_regressions(raw: str | list[str]) -> list[str]:
    if isinstance(raw, list):
        return raw
    if raw.startswith("["):
        return json.loads(raw)
    return [raw]


def selected_builds(
    regressions: str | list[str],
    role="all",
    after: Path | None = None,
    workspace: Path = ROOT,
) -> dict[str, list[str]]:
    names = _parse_regressions(regressions)
    topologies = []
    for name in names:
        profile = load_regression(workspace, name)
        topologies.append(
            inspect(profile.machine, workspace, overlays=profile.overlays)
        )
    all_builds: dict[str, set[str]] = {}
    role_simulators: set[str] = set()
    for topology in topologies:
        plan = dependencies(topology)
        for sim_name in plan["simulators"]:
            all_builds.setdefault(sim_name, set()).update(
                targets(topology, sim_name, workspace)
            )
        if role != "all":
            for machine in topology["machines"]:
                nodes = (
                    [machine["vhost"]]
                    if role == "vhost"
                    else machine["devices"]
                )
                role_simulators.update(node["model"] for node in nodes)
    normalized = {
        name: sorted(binaries) for name, binaries in sorted(all_builds.items())
    }
    selected = (
        normalized
        if role == "all"
        else {
            name: binaries
            for name, binaries in normalized.items()
            if name in role_simulators
        }
    )
    if after:
        previous = json.loads(after.read_text())
        for record in previous:
            if normalized.get(record["simulator"]) != record["targets"]:
                raise ValueError(
                    "previous runtime selection differs from regression dependencies"
                )
        prior_names = {record["simulator"] for record in previous}
        selected = {
            name: binaries
            for name, binaries in selected.items()
            if name not in prior_names
        }
    return selected


def wait(
    regressions: str | list[str], selection: Path, role="all", after=None
) -> None:
    from scripts.ci.ci_lifecycle import Lifecycle
    from scripts.ci.wait_runtime import wait_for_runtime

    records = []
    with Lifecycle().installed() as lifecycle:
        for name, binaries in selected_builds(regressions, role, after).items():
            artifact = wait_for_runtime(
                os.environ["GITHUB_REPOSITORY"],
                int(os.environ["GITHUB_RUN_ID"]),
                int(os.environ["GITHUB_RUN_ATTEMPT"]),
                7200,
                lifecycle,
                name,
            )
            records.append(
                {
                    "simulator": name,
                    "targets": binaries,
                    "artifact": artifact["name"],
                    "id": artifact["id"],
                }
            )
    selection.parent.mkdir(parents=True, exist_ok=True)
    selection.write_text(json.dumps(records, indent=2) + "\n")
    print("artifact-ids=" + ",".join(str(row["id"]) for row in records))


def runtime_artifact_root(
    source: Path, artifact: str, count: int
) -> Path:
    nested = source / artifact
    if (nested / "manifest.json").is_file():
        return nested
    if count == 1 and (source / "manifest.json").is_file():
        return source
    return nested


def restore_selected(
    regressions: str | list[str],
    source: Path,
    selection: Path,
    role="all",
    after=None,
) -> None:
    from resources.execution import initialize
    from scripts.ci.runtime_artifact import restore

    expected = selected_builds(regressions, role, after)
    records = json.loads(selection.read_text())
    if {row["simulator"]: row["targets"] for row in records} != expected:
        raise ValueError(
            "runtime selection differs from regression dependencies"
        )
    for row in records:
        name = row["simulator"]
        if simulator_recipe(ROOT, name).runtime_needs_source:
            initialize(ROOT, sources(ROOT, [name]))
        artifact_root = runtime_artifact_root(
            source, row["artifact"], len(records)
        )
        restore(
            artifact_root,
            name,
            os.environ["COSIM_DEV_IMAGE"],
            row["targets"],
        )


def check_devices(topology: dict, workspace: Path = ROOT) -> None:
    from resources.execution import initialize

    seen = set()
    for machine in topology["machines"]:
        for device in machine["devices"]:
            key = json.dumps(
                {name: value for name, value in device.items() if name != "id"},
                sort_keys=True,
            )
            checks = device["checks"]
            if key in seen or not checks["commands"]:
                continue
            seen.add(key)
            initialize(
                workspace,
                sources(workspace, files=map(Path, checks["sources"])),
            )
            environment = {
                **os.environ,
                **device["program"]["env"],
                "COSIM_DEVICE_CONTEXT": json.dumps(device),
            }
            for command in checks["commands"]:
                subprocess.run(
                    [str(workspace / "scripts/host/dev.sh"), *command],
                    cwd=workspace,
                    env=environment,
                    check=True,
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("select")
    command = commands.add_parser("wait")
    command.add_argument("regressions")
    command.add_argument("selection", type=Path)
    command.add_argument(
        "--role", choices=("all", "vhost", "device"), default="all"
    )
    command.add_argument("--after", type=Path)
    command = commands.add_parser("restore")
    command.add_argument("regressions")
    command.add_argument("source", type=Path)
    command.add_argument("selection", type=Path)
    command.add_argument(
        "--role", choices=("all", "vhost", "device"), default="all"
    )
    command.add_argument("--after", type=Path)
    command = commands.add_parser("check-regression")
    command.add_argument("regressions")
    args = parser.parse_args()
    if args.operation == "select":
        base = os.environ.get("CI_BASE", "")
        paths = (
            []
            if not base or set(base) == {"0"}
            else list(
                map(
                    os.fsdecode,
                    filter(
                        None,
                        subprocess.check_output(
                            [
                                "git",
                                "diff",
                                "--no-renames",
                                "--name-only",
                                "-z",
                                base,
                                "HEAD",
                            ]
                        ).split(b"\0"),
                    ),
                )
            )
        )
        plan = select(
            catalog(),
            paths,
            os.environ.get("CI_RECIPE", ""),
            not base or set(base) == {"0"},
        )
        for name, value in plan.items():
            print(f"{name}=" + json.dumps(value, separators=(",", ":")))
    elif args.operation == "wait":
        wait(args.regressions, args.selection, args.role, args.after)
    elif args.operation == "restore":
        restore_selected(
            args.regressions, args.source, args.selection, args.role, args.after
        )
    else:
        for name in _parse_regressions(args.regressions):
            profile = load_regression(ROOT, name)
            check_devices(
                inspect(profile.machine, overlays=profile.overlays)
            )


if __name__ == "__main__":
    main()
