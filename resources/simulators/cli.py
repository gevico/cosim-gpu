# SPDX-License-Identifier: Apache-2.0

"""Build and inspect device simulator recipes."""

import argparse
import json
from pathlib import Path
import subprocess

from .builder import build_recipe
from .recipe import load_recipe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    value = sub.add_parser("value")
    value.add_argument("recipe")
    value.add_argument(
        "field", choices=("config", "binary", "entry", "source", "output")
    )
    inspect = sub.add_parser("inspect")
    inspect.add_argument("recipe")
    build = sub.add_parser("build", help="Build a simulator from its recipe")
    build.add_argument("recipe")
    build.add_argument("jobs", type=int)
    build.add_argument("build_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parents[2]
    recipe = load_recipe(workspace, args.recipe)
    if args.operation == "value":
        if args.field == "output":
            print(recipe.output())
        else:
            print(getattr(recipe, args.field))
    elif args.operation == "inspect":
        print(
            json.dumps(
                {
                    "recipe": recipe.identifier,
                    "source": str(recipe.source),
                    "config": recipe.config,
                    "binary": recipe.binary,
                    "output": recipe.output(),
                    "entry": str(recipe.entry) if recipe.entry else None,
                    "build_entry": str(recipe.build_entry),
                },
                indent=2,
            )
        )
    elif args.operation == "build":
        options = argparse.ArgumentParser(add_help=False)
        options.add_argument("--target", action="append", default=[])
        options.add_argument("--targets-json")
        options.add_argument("--output")
        selected, forwarded = options.parse_known_args(args.build_args)
        if selected.targets_json:
            selected.target.extend(json.loads(selected.targets_json))
        output = selected.output or recipe.output()
        build_recipe(recipe, output, args.jobs, forwarded, selected.target)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
