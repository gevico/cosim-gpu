# SPDX-License-Identifier: Apache-2.0

import argparse
import csv
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid

import pexpect
from pexpect.fdpexpect import fdspawn
import yaml

from resources.execution import dependencies, inspect, sources, topology_files
from resources.images.bundle import verify_bundle
from resources.images.recipe import ImageRecipe, load_recipe
from resources.images.toolchain import qemu_binary
from resources.regression import Regression, load_regression
from resources.simulators.recipe import load_recipe as simulator_recipe
from scripts.ci.ci_lifecycle import Lifecycle
from scripts.ci.guest_console import GuestConsole
from scripts.ci.runtime_artifact import ROOT, sha256


@dataclass(frozen=True)
class Inputs:
    output: Path
    assets: Path
    launcher: Path
    qemu: Path
    regression: str
    boot_timeout: int
    test_timeout: int
    memory: str | None = None
    cpus: int | None = None


@dataclass
class Result:
    program: str
    status: str = "FAIL"
    reason: str = "execution incomplete"
    elapsed_seconds: float = 0


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def resolve_regression(
    name: str, launcher: Path | None = None
) -> tuple[Regression, dict, ImageRecipe]:
    profile = load_regression(ROOT, name)
    resolved = inspect(
        profile.machine, ROOT, launcher=launcher, overlays=profile.overlays
    )
    images = dependencies(resolved)["images"]
    if len(images) != 1:
        raise ValueError(
            f"regression machine must select exactly one guest image: {name}"
        )
    return profile, resolved, load_recipe(ROOT, images[0])


def runtime_environment(
    profile: Regression, resolved: dict | None = None
) -> tuple[dict[str, str], list[str], str]:
    environment: dict[str, str] = {}
    unset: set[str] = set()
    shutdown = profile.shutdown
    if resolved is not None:
        devices = [
            device
            for machine in resolved["machines"]
            for device in machine["devices"]
        ]
        for device in devices:
            compute = device.get("compute") or {}
            if compute.get("isa"):
                environment.setdefault("COSIM_TEST_GPU_ISA", compute["isa"])
            if compute.get("hipflags"):
                environment.setdefault(
                    "COSIM_TEST_HIPFLAGS", compute["hipflags"]
                )
            guest = device.get("guest") or {}
            unset.update(guest.get("unset", ()))
            if shutdown is None and device.get("shutdown") == "poweroff":
                shutdown = "poweroff"
    environment.update(profile.environment)
    unset.update(profile.unset)
    unset -= set(environment)
    return environment, sorted(unset), shutdown or "lifeline"


def guest_command(
    profile: Regression,
    share: str,
    program: str,
    timeout: int,
    *,
    devices: list[str] = (),
    environment: dict[str, str] | None = None,
    unset: list[str] | None = None,
) -> str:
    env = profile.environment if environment is None else environment
    clear = profile.unset if unset is None else unset
    commands = [
        "set -eu",
        "for _cosim_profile in /etc/profile.d/cosim-*.sh; do "
        '[ -r "$_cosim_profile" ] && . "$_cosim_profile"; done',
    ]
    for device_id in devices:
        device_dir = f"{share}/devices/{device_id}"
        commands.append(
            f"COSIM_DEVICE_DIR={shlex.quote(device_dir)} "
            f"bash {shlex.quote(device_dir + '/initialize.sh')}"
        )
    if profile.prepare is not None:
        commands.append(f"source {shlex.quote(share + '/prepare.sh')}")
    commands += [
        f"export {name}={shlex.quote(value)}" for name, value in env.items()
    ]
    commands += [f"unset {name}" for name in clear]
    for name in sorted(set(env) | set(clear)):
        commands.append(
            f"printf '%s=%s\\n' '[COSIM_ENV] {name}' \"${{{name}-unset}}\""
        )
    # Run without exec so any EXIT diagnostic trap installed by prepare.sh runs.
    commands.append(
        f"bash {shlex.quote(share + '/entry.sh')} "
        f"{shlex.quote(program)} {timeout}"
    )
    return "; ".join(commands)


def prepare(
    inputs: Inputs,
    profile: Regression | None = None,
    resolved: dict | None = None,
    recipe: ImageRecipe | None = None,
) -> dict:
    if platform.system() != "Linux":
        raise RuntimeError("the regression runner requires Linux")
    if profile is None or resolved is None or recipe is None:
        profile, resolved, recipe = resolve_regression(
            inputs.regression, inputs.launcher
        )
    for machine in resolved["machines"]:
        machine["vhost"]["program"]["binary"] = str(inputs.qemu)
    if any(
        machine["vhost"]["accel"] == "kvm" for machine in resolved["machines"]
    ):
        if platform.machine() != recipe.architecture:
            raise RuntimeError(
                "KVM requires matching Host and vHost architectures"
            )
        with Path("/dev/kvm").open("rb+"):
            pass
    metadata = verify_bundle(ROOT, recipe, inputs.assets)
    plan = dependencies(resolved)
    binaries = {inputs.launcher, inputs.qemu}
    firmware = set()
    for machine in resolved["machines"]:
        for node in [machine["vhost"], *machine["devices"]]:
            program = node["program"]
            if Path(program["binary"]).is_absolute():
                binaries.add(Path(program["binary"]))
            if compiled := program["env"].get("COSIM_SIMULATOR_BINARY"):
                binaries.add(Path(compiled))
        for device in machine["devices"]:
            if device["pci"].get("rom"):
                firmware.add(Path(device["pci"]["rom"]))
    for path in sorted(binaries):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"missing executable: {path}")
    files = set(profile.inputs) | set(topology_files(resolved, ROOT))
    for path in profile.files.values():
        if path.is_dir():
            files.update(p for p in path.rglob("*") if p.is_file())
        else:
            files.add(path)
    for name in plan["simulators"]:
        simulator = simulator_recipe(ROOT, name)
        files.add(simulator.directory / "recipe.toml")
    # Avoid hashing multi-hundred-MB binaries twice in provenance.json.
    files -= binaries
    provenance = {
        "assets": metadata,
        "binaries": {str(path): sha256(path) for path in sorted(binaries)},
        "firmware": {str(path): sha256(path) for path in sorted(firmware)},
        "regression": {
            "name": profile.name,
            "recipe": recipe.identifier,
            "files": {str(path): sha256(path) for path in sorted(files)},
        },
        "sources": {},
        "dependencies": plan,
    }
    patch_dir = inputs.output / "patch"
    patch_dir.mkdir()
    repositories = [("project", ROOT)]
    selected_sources = sources(
        ROOT,
        topologies=[resolved],
        files=[*profile.inputs, *profile.files.values()],
    )
    for name in selected_sources:
        directory = ROOT / name
        label = name.replace("/", "-")
        if (directory / ".git").exists():
            repositories.append((label, directory))
        else:
            revision = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(ROOT),
                    "rev-parse",
                    f"HEAD:{name}",
                ],
                text=True,
            ).strip()
            provenance["sources"][label] = {"gitlink_commit": revision}
    for name, directory in repositories:
        revision = subprocess.check_output(
            ["git", "-C", str(directory), "rev-parse", "HEAD"], text=True
        ).strip()
        patch = patch_dir / f"{name}.patch"
        with patch.open("wb") as destination:
            subprocess.run(
                ["git", "-C", str(directory), "diff", "--binary", "HEAD"],
                stdout=destination,
                check=True,
            )
        status = subprocess.check_output(
            [
                "git",
                "-C",
                str(directory),
                "status",
                "--porcelain",
                "--untracked-files=no",
            ]
        )
        (patch_dir / f"{name}-status.txt").write_bytes(status)
        untracked = subprocess.check_output(
            [
                "git",
                "-C",
                str(directory),
                "ls-files",
                "-z",
                "--others",
                "--exclude-standard",
                "--",
                ".",
                ":(exclude)artifacts/**",
            ]
        )
        extra_files = {}
        for value in untracked.split(b"\0"):
            if not value:
                continue
            rel = Path(os.fsdecode(value))
            path = directory / rel
            if path.is_symlink():
                extra_files[str(rel)] = {"symlink": os.readlink(path)}
            elif path.is_file():
                destination = patch_dir / f"{name}-untracked" / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
                extra_files[str(rel)] = {"sha256": sha256(path)}
        provenance["sources"][name] = {
            "head_commit": revision,
            "untracked": extra_files,
            "source_fingerprint": hashlib.sha256(
                revision.encode()
                + patch.read_bytes()
                + json.dumps(extra_files, sort_keys=True).encode()
            ).hexdigest(),
        }
    write_json(inputs.output / "provenance.json", provenance)
    return metadata


def runtime_overlay(
    inputs: Inputs,
    share: Path,
    disk_format: str = "qcow2",
    profile: Regression | None = None,
    resolved: dict | None = None,
    recipe: ImageRecipe | None = None,
) -> dict:
    if profile is None or resolved is None or recipe is None:
        profile, resolved, recipe = resolve_regression(
            inputs.regression, inputs.launcher
        )
    if len(resolved["machines"]) != 1:
        raise ValueError("regression requires one machine per session")
    machine = resolved["machines"][0]
    selected = machine["vhost"]
    image = selected["image"]
    if not image or image["recipe"] != recipe.identifier:
        raise ValueError("regression machine must select the requested image")
    vhost = {
        "image": None,
        "runtime": {"binary": str(inputs.qemu)},
        "serial": {"wait_for": None, "timeout": None},
        "disks": [
            {
                "id": "root",
                "backing": str(inputs.assets / "disk"),
                "format": disk_format,
                "bus": image["root_bus"],
                "boot": True,
            }
        ],
        "cmdline": image["cmdline"],
        "args": [
            *selected["args"],
            "-virtfs",
            "local,path="
            + str(share).replace(",", ",,")
            + ",mount_tag=cosimci,security_model=none,readonly=on",
        ],
    }
    if inputs.memory is not None:
        vhost["memory"] = inputs.memory
    if inputs.cpus is not None:
        vhost["cpus"] = inputs.cpus
    if recipe.kernel_file:
        vhost["kernel"] = str(inputs.assets / recipe.kernel_file)
    return {
        "version": 1,
        "machines": [{"id": machine["id"], "vhost": vhost}],
    }


def stage_device_guests(resolved: dict, share: Path) -> list[str]:
    staged = []
    for machine in resolved["machines"]:
        for device in machine["devices"]:
            guest = device.get("guest") or {}
            init_script = guest.get("initialize")
            if not init_script:
                continue
            target = share / "devices" / device["id"]
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(init_script), target / "initialize.sh")
            if device.get("recipe"):
                identity = (
                    ROOT
                    / "resources/devices"
                    / Path(device["recipe"]).parent
                    / "device.toml"
                )
                if identity.is_file():
                    shutil.copy2(identity, target / "device.toml")
            for name, source in guest.get("files", {}).items():
                shutil.copy2(Path(source), target / name)
            staged.append(device["id"])
    return staged


def connect(
    path: Path, process: subprocess.Popen, timeout: int, lifecycle: Lifecycle
) -> socket.socket:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lifecycle.check()
        if process.poll() is not None:
            raise RuntimeError(
                f"launcher exited before vHost boot: {process.returncode}"
            )
        stream = socket.socket(socket.AF_UNIX)
        try:
            stream.connect(str(path))
            return stream
        except (FileNotFoundError, ConnectionRefusedError):
            stream.close()
            time.sleep(0.2)
    raise TimeoutError("vHost serial socket did not appear")


def stop(process: subprocess.Popen, session: Path) -> None:
    assert process.stdin is not None
    process.stdin.close()
    try:
        status = process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise RuntimeError("launcher cleanup exceeded 60 seconds")
    verdict = json.loads((session / "verdict.json").read_text())
    if (
        status != 0
        or verdict["status"] != "PASS"
        or not verdict["users_stopped"]
        or verdict["cleanup_errors"]
    ):
        raise RuntimeError(f"launcher cleanup failed: {verdict}")


def archive(session: Path, output: Path) -> None:
    for path in session.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".log", ".txt"):
            destination = output / "session" / path.relative_to(session)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)


def exercise_vhost(
    stream: socket.socket,
    row: Path,
    inputs: Inputs,
    profile: Regression,
    resolved: dict,
    staged_devices: list[str],
    program: str,
) -> None:
    environment, unset, shutdown = runtime_environment(profile, resolved)
    transport = fdspawn(stream, timeout=inputs.boot_timeout)
    with (row / "console.log").open("wb") as console_log:
        transport.logfile_read = console_log
        transport.sendline(b"")
        transport.expect(
            rb"root@[^\r\n]+[#$] ", timeout=inputs.boot_timeout
        )
        console = GuestConsole(transport)
        console.run(
            "mkdir -p /mnt/cosim-ci && mount -t 9p "
            "-o trans=virtio,version=9p2000.L,ro cosimci /mnt/cosim-ci",
            30,
        ).require_success()
        outcome = console.run(
            guest_command(
                profile,
                "/mnt/cosim-ci",
                program,
                inputs.test_timeout,
                devices=staged_devices,
                environment=environment,
                unset=unset,
            ),
            inputs.test_timeout + 600,
        )
        outcome.require_success()
        workload = next(
            item for item in profile.workloads if item["name"] == program
        )
        if re.search(workload["pass_pattern"].encode(), outcome.output) is None:
            raise RuntimeError(f"missing verified result for {program}")
        expected_env = {**environment, **dict.fromkeys(unset, "unset")}
        for name, value in expected_env.items():
            expected = f"[COSIM_ENV] {name}={value}".encode()
            if expected not in outcome.output:
                raise RuntimeError(f"guest environment not confirmed: {name}")
        if shutdown == "poweroff":
            transport.sendline(b"systemctl poweroff")
            transport.expect(pexpect.EOF, timeout=60)


def verify_cleanup(session: Path) -> None:
    manifest = json.loads((session / "manifest.json").read_text())
    paths = [
        *manifest["endpoints"],
        *manifest["pools"],
        *manifest["overlays"],
        manifest["layout"]["pool_dir"],
    ]
    remaining = [path for path in paths if os.path.lexists(path)]
    if remaining:
        raise RuntimeError(f"session resources remain: {remaining}")


def run_case(
    inputs: Inputs,
    profile: Regression,
    resolved: dict,
    recipe: ImageRecipe,
    program: str,
    lifecycle: Lifecycle,
    disk_format: str,
) -> Result:
    started = time.monotonic()
    row = inputs.output / program
    row.mkdir()
    result = Result(program)
    session = ROOT / ".cosim" / ("ci-" + uuid.uuid4().hex[:8])
    share = row / "share"
    share.mkdir()
    for name, path in profile.files.items():
        destination = share / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.copytree(path, destination)
        else:
            shutil.copy2(path, destination)
    if profile.prepare is not None:
        shutil.copy2(profile.prepare, share / "prepare.sh")
    shutil.copy2(profile.entry, share / "entry.sh")
    staged_devices = stage_device_guests(resolved, share)
    workload = next(
        item for item in profile.workloads if item["name"] == program
    )
    source = ROOT / workload["source"]
    environment, unset, shutdown = runtime_environment(profile, resolved)
    vhost_environment = {**environment, **dict.fromkeys(unset)}
    vhost_script = "/mnt/cosim-ci/entry.sh"
    overlay_file = row / "runtime-overlay.yaml"
    overlay_file.write_text(
        yaml.safe_dump(
            runtime_overlay(inputs, share, disk_format, profile, resolved, recipe)
        )
    )
    overlays = [*profile.overlays, overlay_file]
    machine_id = resolved["machines"][0]["id"]
    command = [
        str(inputs.launcher),
        "run",
        str(profile.machine),
        *[item for path in overlays for item in ("--overlay", str(path))],
        "--run-dir",
        str(session),
        "--ready-timeout",
        str(inputs.boot_timeout),
        "--stdin-lifeline",
    ]
    write_json(
        row / "run-manifest.json",
        {
            "program": str(source.relative_to(ROOT)),
            "source_sha256": sha256(source),
            "mode": "pure_test",
            "repeat": 1,
            "vhost_environment": vhost_environment,
            "boot_timeout": inputs.boot_timeout,
            "test_timeout": inputs.test_timeout,
            "artifact_dir": str(row),
            "command": command,
            "vhost_script": vhost_script,
            "runner_argument": program,
            "regression": profile.name,
            "recipe": recipe.identifier,
        },
    )
    try:
        with (row / "launcher.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            with lifecycle.own(process):
                try:
                    with connect(
                        session / machine_id / "serial.sock",
                        process,
                        inputs.boot_timeout,
                        lifecycle,
                    ) as stream:
                        exercise_vhost(
                            stream,
                            row,
                            inputs,
                            profile,
                            resolved,
                            staged_devices,
                            program,
                        )
                    if shutdown == "poweroff":
                        try:
                            process.wait(timeout=60)
                        except subprocess.TimeoutExpired as error:
                            raise RuntimeError(
                                "vHost poweroff timed out"
                            ) from error
                    lifecycle.check()
                finally:
                    stop(process, session)
        verify_cleanup(session)
        result.status = "PASS"
        result.reason = "numerical result and exit status verified"
    except (
        OSError,
        ValueError,
        RuntimeError,
        pexpect.ExceptionPexpect,
    ) as error:
        result.reason = lifecycle.reason or str(error)
    finally:
        archive(session, row)
        result.elapsed_seconds = round(time.monotonic() - started, 3)
        write_json(row / "verdict.json", asdict(result))
    print(json.dumps(asdict(result)), flush=True)
    return result


def execute(lifecycle: Lifecycle) -> int:
    parser = argparse.ArgumentParser(
        description="Run regression-selected workloads in fresh cosim vHosts"
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("assets", type=Path)
    launcher_default = (
        Path(os.environ.get("CARGO_TARGET_DIR", "build/cargo/host"))
        / "release/cosim"
    )
    parser.add_argument("--launcher", type=Path, default=launcher_default)
    parser.add_argument("--qemu", type=Path)
    parser.add_argument("--regression", required=True)
    parser.add_argument("--boot-timeout", type=int, default=300)
    parser.add_argument("--test-timeout", type=int, default=300)
    parser.add_argument("--memory")
    parser.add_argument("--cpus", type=int)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    try:
        launcher = args.launcher.resolve()
        profile, resolved, recipe = resolve_regression(
            args.regression, launcher
        )
        args.qemu = args.qemu or qemu_binary(ROOT, recipe.architecture)
        if args.qemu is None:
            raise ValueError("matching QEMU is missing; run just ci-build-qemu")
        inputs = Inputs(
            output=args.output,
            assets=args.assets.resolve(),
            launcher=launcher,
            qemu=args.qemu.resolve(),
            regression=args.regression,
            boot_timeout=args.boot_timeout,
            test_timeout=args.test_timeout,
            memory=args.memory,
            cpus=args.cpus,
        )
        if inputs.boot_timeout <= 0 or inputs.test_timeout <= 0:
            raise ValueError("timeouts must be positive")
        if inputs.cpus is not None and inputs.cpus <= 0:
            raise ValueError("cpus must be positive")
        programs = [item["name"] for item in profile.workloads]
        metadata = prepare(inputs, profile, resolved, recipe)
        disk_format = metadata.get("disk_format", "qcow2")
        lifecycle.check()
        with (inputs.output / "matrix.tsv").open("w", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(asdict(Result(""))), delimiter="\t"
            )
            writer.writeheader()
            for program in programs:
                lifecycle.check()
                result = run_case(
                    inputs,
                    profile,
                    resolved,
                    recipe,
                    program,
                    lifecycle,
                    disk_format,
                )
                results.append(result)
                writer.writerow(asdict(result))
                stream.flush()
                if result.status != "PASS":
                    break
        lifecycle.check()
        passed = len(results) == len(programs) and all(
            row.status == "PASS" for row in results
        )
        write_json(
            inputs.output / "verdict.json",
            {
                "status": "PASS" if passed else "FAIL",
                "expected_programs": programs,
                "results": [asdict(row) for row in results],
            },
        )
        return 0 if passed else 1
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        write_json(
            args.output / "verdict.json",
            {
                "status": "FAIL",
                "reason": str(error),
            },
        )
        print(str(error), flush=True)
        return 1


if __name__ == "__main__":
    input_fd = (
        sys.stdin.fileno()
        if os.environ.get("COSIM_STDIN_LIFELINE") == "1"
        else None
    )
    with Lifecycle(input_fd).installed() as lifecycle:
        raise SystemExit(execute(lifecycle))
