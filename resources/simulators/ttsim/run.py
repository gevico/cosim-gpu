# SPDX-License-Identifier: Apache-2.0
"""Resolve the bundled library independently of the launcher's working dir."""

import argparse
import json
import os
from pathlib import Path
import tomllib

import yaml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-config", type=Path, required=True)
    parser.add_argument("--vfio-socket", required=True)
    args = parser.parse_args()
    config = args.model_config.resolve()
    document = yaml.safe_load(config.read_text())
    properties = tomllib.loads(
        config.with_name(document["recipe"]["model"]).read_text()
    )
    binary = Path(os.environ["COSIM_SIMULATOR_BINARY"]).resolve()
    properties.update(driver="ttsim", id="tt0",
                      lib=str(binary.with_name("libttsim.so")))
    server = {"qom-type": "x-vfio-user-server", "id": "vfio0",
              "socket": {"type": "unix", "path": args.vfio_socket},
              "device": "tt0"}
    # The launcher also waits for the vfio-user socket, not just this marker.
    print("TTSim: launching bundled QEMU", flush=True)
    os.execv(str(binary), [
        str(binary), "-machine", "x-remote,vfio-user=on,auto-shutdown=off",
        "-nodefaults", "-display", "none",
        "-device", json.dumps(properties), "-object", json.dumps(server),
    ])


if __name__ == "__main__":
    main()
