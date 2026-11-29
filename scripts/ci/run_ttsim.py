# SPDX-License-Identifier: Apache-2.0
"""Run a real tt-kmd/BRISC computation through a supervised vHost topology."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

from pexpect.fdpexpect import fdspawn

from resources.images.builder import inspect_recipe

from scripts.ci.ci_lifecycle import Lifecycle
from scripts.ci.guest_console import GuestConsole
from scripts.ci.run_rocm import connect, stop, archive

ROOT = Path(__file__).resolve().parents[2]


def verify_result(result):
    result.require_success()
    output = result.output.replace(b"\r", b"")
    rows = re.findall(
        rb"^BRISC_ADD test=(\d+) a=(\d+) b=(\d+) expected=(\d+) "
        rb"actual=(\d+) complete=(\d+)$", output, re.M)
    expected = [(0, 17, 25, 42), (1, 0, 0, 0), (2, 4294967295, 2, 1)]
    if len(rows) != len(expected):
        raise RuntimeError("missing or duplicate device arithmetic results")
    for row, wanted in zip(rows, expected):
        index, a, b, reference, actual, complete = map(int, row)
        if ((index, a, b, reference) != wanted
                or actual != reference or complete != 1):
            raise RuntimeError("device arithmetic mismatch")
    if re.search(rb"^TTSIM_COMPUTE_PASS$", output, re.M) is None:
        raise RuntimeError("missing device completion marker")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--boot-timeout", type=int, default=300)
    args = parser.parse_args()
    image = inspect_recipe(ROOT, "ubuntu/24.04/x86_64/ttsim/1.17.0")
    if image["status"] != "ready":
        raise SystemExit("Build the current image with just build-ttsim-image")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    session = ROOT / ".cosim" / ("tt-" + uuid.uuid4().hex[:8])
    launcher = ROOT / "build/cargo/host/release/cosim"
    config = ROOT / "resources/machines/ubuntu-wormhole.yaml"
    command = [str(launcher), "run", str(config), "--run-dir", str(session),
               "--stdin-lifeline", "--ready-timeout", str(args.boot_timeout)]
    provenance = {"command": command, "sha256": {}, "sources": {},
                  "image_input_key": image["input_key"]}
    for path in [launcher, ROOT / "build/qemu/qemu-system-x86_64",
                 ROOT / "build/ttsim/x86_64/Release/libttsim.so",
                 ROOT / "tests/ttsim/brisc_add.c", config]:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        provenance["sha256"][str(path.relative_to(ROOT))] = digest
    for name, path in [("project", ROOT), ("qemu", ROOT / "third_party/qemu"),
                       ("ttsim", ROOT / "third_party/ttsim"),
                       ("tt-kmd", ROOT / "third_party/tt-kmd"),
                       ("ttsim-qemu", ROOT / "third_party/ttsim-qemu")]:
        provenance["sources"][name] = subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
        patch = subprocess.check_output(
            ["git", "-C", str(path), "diff", "HEAD", "--binary"])
        (output / (name + ".patch")).write_bytes(patch)
    (output / "provenance.json").write_text(
        json.dumps(provenance, indent=2) + "\n")
    verdict = {"status": "FAIL", "reason": "test did not finish"}
    try:
        with Lifecycle().installed() as lifecycle:
            with (output / "launcher.log").open("wb") as log:
                process = subprocess.Popen(command, cwd=ROOT,
                                           stdin=subprocess.PIPE,
                                           stdout=log, stderr=subprocess.STDOUT)
                with lifecycle.own(process):
                    try:
                        with connect(session / "m0/serial.sock", process,
                                     args.boot_timeout, lifecycle) as stream:
                            console = fdspawn(stream, timeout=args.boot_timeout)
                            recording_path = output / "console.log"
                            with recording_path.open("wb") as recording:
                                console.logfile_read = recording
                                console.sendline(b"")
                                console.expect(rb"root@[^\r\n]+[#$] ")
                                guest = GuestConsole(console)
                                guest.run("uname -a; lspci -nnk -d 1e52:; "
                                          "modprobe tenstorrent && "
                                          "ls -l /dev/tenstorrent",
                                          60).require_success()
                                program = "/opt/cosim/tests/brisc_add"
                                result = guest.run(
                                    "env -u TT_METAL_SIMULATOR " + program, 60)
                                compute_path = output / "compute.log"
                                compute_path.write_bytes(result.output)
                                verify_result(result)
                                kernel = guest.run("dmesg | tail -80", 30)
                                kernel.require_success()
                                lifecycle.check()
                    finally:
                        stop(process, session)
        verdict = {
            "status": "PASS",
            "reason": "device arithmetic and session cleanup passed",
        }
    except Exception as error:
        verdict["reason"] = str(error)
    finally:
        archive(session, output)
        (output / "verdict.json").write_text(
            json.dumps(verdict, indent=2) + "\n")
    print(json.dumps(verdict))
    return 0 if verdict["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
