# SPDX-License-Identifier: Apache-2.0
"""Build a self-contained QEMU/TTSim device process from pinned inputs."""

import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
import tomllib
import urllib.request

from resources.simulators.recipe import output_shared_libraries


def download(spec, path):
    if not path.exists():
        with urllib.request.urlopen(spec["url"], timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != spec["sha256"]:
            raise ValueError("upstream download checksum mismatch")
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != spec["sha256"]:
        raise ValueError(f"cached dependency checksum mismatch: {path}")
    return path


def build(recipe, output, jobs, arguments, targets):
    if targets != ["qemu-system-x86_64"]:
        raise ValueError("TTSim currently builds the x86_64 device process")
    parser = argparse.ArgumentParser()
    parser.add_argument("--host-march", default="x86-64-v3")
    options = parser.parse_args(arguments)
    if options.host_march not in {"x86-64-v2", "x86-64-v3", "x86-64-v4"}:
        raise ValueError("unsupported TTSim host instruction set")
    lock = tomllib.loads((recipe.directory / "dependencies.toml").read_text())
    downloads = output / "downloads"
    downloads.mkdir(exist_ok=True)
    archive = download(lock["ttsim"], downloads / "ttsim.tar.gz")
    model = download(lock["model"], downloads / "ttsim.c")
    revision = subprocess.check_output(
        ["git", "-C", str(recipe.source), "rev-parse", "HEAD"], text=True
    ).strip()
    identity = json.dumps([revision, lock, options.host_march, *[
        hashlib.sha256(path.read_bytes()).hexdigest()
        for path in recipe.inputs
    ]], sort_keys=True)
    stamp = output / "source-identity.json"
    qemu = output / "qemu-source"
    ttsim = output / "ttsim-source"
    if stamp.exists() and stamp.read_text() != identity:
        raise ValueError("source/options changed; select a fresh build output")
    if not stamp.exists():
        if qemu.exists() or ttsim.exists():
            raise ValueError("incomplete source staging; use a fresh output")
        shutil.copytree(recipe.source, qemu,
                        ignore=shutil.ignore_patterns(".git"))
        ttsim.mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(ttsim, filter="data")
        shutil.copyfile(model, qemu / "hw/misc/ttsim.c")
        for source, patch in (
            (qemu, "qemu-ttsim.patch"),
            (next(ttsim.iterdir()), "host-march.patch"),
        ):
            subprocess.run([
                "patch", "-p1", "--batch", "-i",
                str(recipe.directory / patch),
            ], cwd=source, check=True)
        stamp.write_text(identity)
    source = next(ttsim.iterdir())
    subprocess.run([
        "python3", "make.py", "--env",
        f"TTSIM_HOST_MARCH={options.host_march}",
        "src/_out/release_wh/libttsim.so",
    ], cwd=source, check=True)
    shutil.copyfile(source / "src/_out/release_wh/libttsim.so",
                    output / "libttsim.so")
    qemu_build = output / "qemu-build"
    qemu_build.mkdir(exist_ok=True)
    if not (qemu_build / "build.ninja").exists():
        subprocess.run([
            str(qemu / "configure"), "--target-list=x86_64-softmmu",
            "--enable-vfio-user-server", "--enable-tcg", "--enable-kvm",
            "--disable-docs", "--disable-werror", "--disable-gtk",
            "--disable-sdl", "--disable-capstone",
        ], cwd=qemu_build, check=True)
    subprocess.run(["make", f"-j{jobs}", recipe.binary],
                   cwd=qemu_build, check=True)
    binary = qemu_build / recipe.binary
    shutil.copy2(binary, output / recipe.binary)
    for name, library in output_shared_libraries(qemu_build, [binary]).items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(library, target)
    devices = subprocess.check_output(
        [str(output / recipe.binary), "-device", "help"], text=True
    )
    if "ttsim" not in devices:
        raise ValueError("built QEMU does not contain the TTSim device")
