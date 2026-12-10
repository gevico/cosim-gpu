# SPDX-License-Identifier: Apache-2.0

"""Build QEMU once for all selected vHost and device-model architectures."""

import json
import os
import subprocess

from resources.simulators.recipe import host_architecture


def capabilities(output, architectures):
    try:
        for architecture in architectures:
            binary = output / f"qemu-system-{architecture}"
            devices = subprocess.check_output(
                [str(binary), "-device", "help"], text=True
            )
            if "vfio-user-pci" not in devices:
                return False
            config = output / f"{architecture}-softmmu-config-devices.mak"
            if "CONFIG_VFIO_USER_SERVER=y" in config.read_text().splitlines():
                objects = subprocess.check_output(
                    [str(binary), "-object", "help"], text=True
                )
                if "x-vfio-user-server" not in objects:
                    return False
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def build(recipe, output, jobs, arguments, targets):
    architectures = {host_architecture()}
    for target in targets:
        if not target.startswith("qemu-system-"):
            raise ValueError(f"expected a QEMU system executable: {target}")
        architectures.add(target.removeprefix("qemu-system-"))
    if not architectures <= {"x86_64", "aarch64", "riscv64"}:
        raise ValueError(f"unsupported QEMU targets: {architectures}")
    target_dirs = [f"{name}-softmmu" for name in sorted(architectures)]
    scratch = output / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, TMPDIR=str(scratch))
    configure = [
        str(recipe.source / "configure"),
        "--target-list=" + ",".join(target_dirs),
        "--enable-kvm",
        "--enable-tcg",
        "--enable-vfio-user-server",
        "--disable-docs",
        "--disable-capstone",
        "--disable-curl",
        "--disable-gtk",
        "--disable-numa",
        "--disable-png",
        "--disable-rdma",
        "--disable-sdl",
        "--disable-spice",
        "--disable-vnc-jpeg",
        *arguments,
    ]
    record = output / "configure-arguments.json"
    previous = json.loads(record.read_text()) if record.is_file() else None
    if (
        previous != configure
        or not (output / "build.ninja").is_file()
        or not capabilities(output, architectures)
    ):
        subprocess.run(configure, cwd=output, env=environment, check=True)
        record.write_text(json.dumps(configure) + "\n")
    subprocess.run(
        ["make", "-C", str(output), f"-j{jobs}"], env=environment, check=True
    )
    for architecture in architectures:
        binary = output / f"qemu-system-{architecture}"
        subprocess.run([str(binary), "--version"], check=True)
    if not capabilities(output, architectures):
        raise ValueError(
            "QEMU vfio-user capabilities are missing from the built targets"
        )
    for name in ("qemu-img", "qemu-io"):
        subprocess.run([str(output / name), "--version"], check=True)
