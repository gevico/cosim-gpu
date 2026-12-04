# SPDX-License-Identifier: Apache-2.0

"""Run a rocjitsu device model selected by a device recipe."""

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
    parser.add_argument("--output-config", type=Path, required=True)
    args = parser.parse_args()

    config = args.model_config.resolve()
    document = yaml.safe_load(config.read_text())
    if document.get("version") != 1:
        parser.error("unsupported device recipe version")
    model = config.with_name(document["recipe"]["model"])
    profile = yaml.safe_load(model.read_text())
    identity = tomllib.loads(config.with_name("device.toml").read_text())["pci"]
    device = profile["vm"]["gpu"]["device"]
    for name in ("vendor_id", "device_id"):
        if name in device:
            parser.error(f"model {name} belongs in device.toml")
        device[name] = identity[name]
    output_config = args.output_config.resolve()
    output_config.parent.mkdir(parents=True, exist_ok=True)
    output_config.write_text(json.dumps(profile, indent=2) + "\n")

    binary = os.environ["COSIM_SIMULATOR_BINARY"]
    os.execvp(
        binary,
        [
            binary,
            "--config",
            str(output_config),
            "--vfio-socket",
            args.vfio_socket,
        ],
    )


if __name__ == "__main__":
    main()
