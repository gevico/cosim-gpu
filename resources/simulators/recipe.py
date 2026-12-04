# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import tomllib
import os
import platform
import re
import shutil
import subprocess


def host_architecture() -> str:
    value = os.environ.get("COSIM_HOST_ARCH", platform.machine()).lower()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(value, value)


def relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError(f"expected a relative recipe path: {value!r}")
    return path


def _elf_dynamic(path: Path) -> tuple[list[str], list[str]]:
    with path.open("rb") as stream:
        if stream.read(4) != b"\x7fELF":
            return [], []
    readelf = shutil.which("readelf")
    if readelf is None:
        raise RuntimeError(
            "readelf is required to inspect simulator ELF dependencies"
        )
    text = subprocess.check_output(
        [readelf, "-d", str(path)],
        env={**os.environ, "LC_ALL": "C"},
        text=True,
    )
    needed = re.findall(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]", text)
    runpaths: list[str] = []
    for entry in re.findall(
        r"\((?:RUNPATH|RPATH)\)\s+Library (?:runpath|rpath):\s+\[([^\]]+)\]",
        text,
    ):
        runpaths.extend(part for part in entry.split(":") if part)
    return needed, runpaths


def output_shared_libraries(output: Path, paths) -> dict[str, Path]:
    """Discover private ELF shared libraries inside the simulator build output."""
    output = output.resolve()
    pending = list(paths)
    visited: set[Path] = set()
    discovered: dict[str, Path] = {}
    while pending:
        current = pending.pop(0)
        resolved = current.resolve()
        if resolved in visited or not resolved.is_file():
            continue
        visited.add(resolved)
        needed, runpaths = _elf_dynamic(resolved)
        if not needed or not runpaths:
            continue
        origins = [current.parent]
        if resolved.parent != current.parent:
            origins.append(resolved.parent)
        search_dirs: list[Path] = []
        for raw in runpaths:
            for origin in origins:
                expanded = raw.replace("${ORIGIN}", str(origin)).replace(
                    "$ORIGIN", str(origin)
                )
                directory = Path(expanded)
                if not directory.is_absolute():
                    directory = output / directory
                try:
                    resolved_dir = directory.resolve()
                except OSError:
                    continue
                if (
                    resolved_dir.is_relative_to(output)
                    and resolved_dir.is_dir()
                    and resolved_dir not in search_dirs
                ):
                    search_dirs.append(resolved_dir)
        for soname in needed:
            if "/" in soname:
                continue
            for directory in search_dirs:
                candidate = directory / soname
                if candidate.is_file():
                    if candidate.resolve().is_relative_to(output):
                        key = candidate.relative_to(output).as_posix()
                        if key not in discovered:
                            discovered[key] = candidate
                            pending.append(candidate)
                    break
    return dict(sorted(discovered.items()))


@dataclass(frozen=True)
class SimulatorRecipe:
    workspace: Path
    identifier: str
    directory: Path
    source: Path
    config: str
    binary: str
    entry: Path | None
    build_entry: Path
    files: tuple[str, ...] = ()
    arguments: tuple[str, ...] = ()
    inputs: tuple[Path, ...] = ()
    output_path: str | None = None
    runtime_needs_source: bool = False

    def output(self, architecture: str | None = None) -> str:
        architecture = architecture or host_architecture()
        if architecture not in {"x86_64", "aarch64"}:
            raise ValueError(
                f"unsupported simulator host architecture: {architecture}"
            )
        return (
            self.output_path
            or f"build/{self.identifier}/{architecture}/{self.config}"
        )

    def artifact_paths(self, output: Path, targets=()) -> dict[str, Path]:
        def directory_files(path, parents=frozenset()):
            resolved = path.resolve()
            if resolved in parents or not (
                resolved.is_relative_to(output)
                or resolved.is_relative_to(self.source.resolve())
            ):
                raise ValueError(
                    f"escaping or cyclic artifact directory: {path}"
                )
            for entry in sorted(path.iterdir()):
                if entry.is_dir():
                    yield from directory_files(entry, parents | {resolved})
                else:
                    yield entry

        paths = {}
        for name in {self.binary, *self.files, *targets}:
            path = output / name.rstrip("/")
            if name.endswith("/"):
                if not path.is_dir():
                    raise ValueError(f"missing artifact directory: {name}")
                entries = list(directory_files(path))
                if not entries:
                    raise ValueError(f"empty artifact directory: {name}")
            else:
                entries = [path]
            for entry in entries:
                resolved = entry.resolve()
                if not entry.is_file() or not (
                    resolved.is_relative_to(output)
                    or resolved.is_relative_to(self.source.resolve())
                ):
                    raise ValueError(
                        f"missing or escaping build artifact: {entry}"
                    )
                paths[entry.relative_to(output).as_posix()] = entry
        for name, path in output_shared_libraries(
            output, paths.values()
        ).items():
            paths.setdefault(name, path)
        return dict(sorted(paths.items()))

    def build_directory(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute():
            try:
                path = path.relative_to(self.workspace)
            except ValueError as error:
                raise ValueError(
                    "simulator build directory must be under build/"
                ) from error
        relative(str(path))
        resolved = (self.workspace / path).resolve()
        root = (self.workspace / "build").resolve()
        if not resolved.is_relative_to(root) or resolved == root:
            raise ValueError("simulator build directory must be under build/")
        return resolved


def table(data: dict, name: str, fields: set[str]) -> dict:
    value = data.get(name)
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or any(
            not isinstance(item, str) or not item for item in value.values()
        )
    ):
        raise ValueError(
            f"invalid simulator recipe table {name}: expected {sorted(fields)}"
        )
    return value


def load_recipe(workspace: Path, identifier: str) -> SimulatorRecipe:
    workspace = workspace.resolve()
    name = relative(identifier)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", identifier):
        raise ValueError("invalid simulator identifier")
    if len(name.parts) != 1:
        raise ValueError("simulator recipe must name one simulator")
    root = workspace / "resources/simulators"
    directory = (root / name).resolve()
    if not directory.is_relative_to(root.resolve()):
        raise ValueError("simulator recipe escapes its library")
    recipe_file = (directory / "recipe.toml").resolve()
    if not recipe_file.is_relative_to(directory):
        raise ValueError("simulator recipe escapes its directory")
    data = tomllib.loads(recipe_file.read_text())
    if (
        not {"schema", "source", "build", "runtime"} <= set(data)
        or set(data) - {"schema", "source", "build", "runtime"}
        or type(data["schema"]) is not int
        or data["schema"] != 1
    ):
        raise ValueError("unsupported simulator recipe schema or fields")
    source = table(data, "source", {"path"})
    build = data["build"]
    if not {"entry", "config", "binary"} <= set(build) or set(build) - {
        "entry",
        "config",
        "binary",
        "files",
        "arguments",
        "inputs",
        "output",
    }:
        raise ValueError("invalid simulator build fields")
    for name in ("entry", "config", "binary"):
        if not isinstance(build[name], str) or not build[name]:
            raise ValueError(f"invalid simulator build {name}")
    for name in ("files", "arguments", "inputs"):
        values = build.get(name, [])
        if not isinstance(values, list) or any(
            not isinstance(item, str) or not item for item in values
        ):
            raise ValueError(f"invalid simulator build {name}")
    architecture = host_architecture()
    binary = build["binary"].format(host_arch=architecture)
    files = tuple(
        str(relative(value.rstrip("/").format(host_arch=architecture)))
        + ("/" if value.endswith("/") else "")
        for value in build.get("files", [])
    )
    inputs = tuple(
        (directory / relative(name)).resolve()
        for name in build.get("inputs", [])
    )
    if any(
        not path.is_relative_to(directory) or not path.is_file()
        for path in inputs
    ):
        raise ValueError("missing or escaping simulator build input")
    runtime = data["runtime"]
    if not isinstance(runtime, dict) or set(runtime) - {
        "entry",
        "binary",
        "needs_source",
        "shutdown",
    }:
        raise ValueError("invalid simulator runtime fields")
    runtime_needs_source = runtime.get("needs_source", False)
    if type(runtime_needs_source) is not bool:
        raise ValueError("invalid simulator runtime needs_source")
    source_path = workspace / relative(source["path"])
    entry_name = relative(runtime["entry"]) if runtime.get("entry") else None
    if entry_name is not None and len(entry_name.parts) != 1:
        raise ValueError("simulator entry must be a filename")
    entry = (directory / entry_name).resolve() if entry_name else None
    build_name = relative(build["entry"])
    if len(build_name.parts) != 1:
        raise ValueError("simulator build entry must be a filename")
    build_entry = (directory / build_name).resolve()
    if len(relative(build["config"]).parts) != 1:
        raise ValueError("simulator build config must be a filename")
    if len(relative(binary).parts) != 1:
        raise ValueError("simulator binary must be a filename")
    if (
        not source_path.resolve().is_relative_to(workspace)
        or (entry is not None and not entry.is_relative_to(directory))
        or not build_entry.is_relative_to(directory)
    ):
        raise ValueError("simulator recipe input escapes its root")
    if not build_entry.is_file():
        raise ValueError(f"simulator build entry is missing: {build_entry}")
    recipe = SimulatorRecipe(
        workspace,
        identifier,
        directory,
        source_path,
        build["config"],
        binary,
        entry,
        build_entry,
        files,
        tuple(build.get("arguments", [])),
        inputs,
        build.get("output"),
        runtime_needs_source,
    )
    if recipe.output_path is not None:
        recipe.build_directory(recipe.output_path)
    return recipe
