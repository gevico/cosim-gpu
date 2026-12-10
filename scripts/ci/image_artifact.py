# SPDX-License-Identifier: Apache-2.0

import argparse
from dataclasses import asdict, dataclass
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

from resources.images.bundle import mark_verified_bundle, verify_bundle
from resources.images.fingerprint import digest_json
from resources.images.recipe import load_recipe
from scripts.ci.ci_lifecycle import Lifecycle


ROOT = Path(__file__).resolve().parents[2]
input_key = digest_json


def signal_group(process: subprocess.Popen, number: int) -> None:
    try:
        os.killpg(process.pid, number)
    except ProcessLookupError:
        pass


@dataclass(frozen=True)
class Scope:
    repository: str
    head_repository: int
    branch: str

    @classmethod
    def environment(cls) -> "Scope":
        return cls(
            os.environ["GITHUB_REPOSITORY"],
            int(os.environ["COSIM_ARTIFACT_HEAD_REPO"]),
            os.environ["COSIM_ARTIFACT_BRANCH"],
        )

    def includes(self, artifact: dict) -> bool:
        run = artifact.get("workflow_run")
        return bool(
            run and not artifact["expired"]
            and run["head_repository_id"] == self.head_repository
            and run["head_branch"] == self.branch
        )


@dataclass(frozen=True)
class PublishedImage:
    artifact_id: int
    run_id: int
    manifest: dict


class ArtifactMissing(RuntimeError):
    pass


class TransientGitHubError(RuntimeError):
    pass


_TRANSIENT_HTTP = re.compile(r"\bHTTP 5\d\d\b")
_TRANSIENT_NETWORK = (
    "connection reset",
    "eof",
    "timeout",
    "temporary failure",
    "server error",
)


def _is_transient_github_error(response: object, message: str) -> bool:
    if isinstance(response, dict):
        status = str(response.get("status", ""))
        if len(status) == 3 and status.startswith("5") and status.isdigit():
            return True
    if _TRANSIENT_HTTP.search(message):
        return True
    lower = message.lower()
    return any(token in lower for token in _TRANSIENT_NETWORK)


def _github_once(arguments: list[str], lifecycle: Lifecycle) -> bytes:
    lifecycle.check()
    with subprocess.Popen(
        ["gh", "api", *arguments], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, start_new_session=True,
    ) as process:
        with lifecycle.own(process):
            try:
                try:
                    output, errors = process.communicate(timeout=60)
                except subprocess.TimeoutExpired as error:
                    raise TransientGitHubError(str(error)) from error
                lifecycle.check()
                if process.returncode:
                    message = errors.decode(errors="replace")
                    try:
                        response = json.loads(output)
                    except (ValueError, UnicodeError):
                        response = {}
                    if (isinstance(response, dict)
                            and str(response.get("status")) in ("404", "410")):
                        raise ArtifactMissing(message)
                    if _is_transient_github_error(response, message):
                        raise TransientGitHubError(message)
                    raise RuntimeError(message)
                return output
            finally:
                if process.poll() is None or lifecycle.reason is not None:
                    signal_group(process, signal.SIGKILL)
                    process.wait()


def github(
    arguments: list[str],
    lifecycle: Lifecycle,
    *,
    attempts: int = 5,
    base_delay: float = 2.0,
) -> bytes:
    for attempt in range(1, attempts + 1):
        try:
            return _github_once(arguments, lifecycle)
        except TransientGitHubError as error:
            lifecycle.check()
            if attempt == attempts:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            print(
                f"Transient GitHub API error (attempt {attempt}/{attempts}): "
                f"{str(error).strip()}; retrying in {delay:.0f}s",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)
            lifecycle.check()
    raise AssertionError("unreachable")


def require_key(manifest: dict, key: str) -> None:
    if (
        manifest["schema"] != 1
        or manifest["input_key"] != key
        or input_key(manifest["inputs"]) != key
    ):
        raise ValueError("image artifact does not match the requested inputs")


def image_manifest_member(
    archive: zipfile.ZipFile, recipe: str,
) -> zipfile.ZipInfo | None:
    for name in (
        "manifest.json",
        f"build/images/{recipe}/manifest.json",
        f"images/{recipe}/manifest.json",
    ):
        try:
            return archive.getinfo(name)
        except KeyError:
            continue
    return None


def find_image(
    key: str, scope: Scope, lifecycle: Lifecycle, recipe: str,
) -> PublishedImage | None:
    endpoint = f"repos/{scope.repository}/actions/artifacts"
    pages = json.loads(github(
        [f"{endpoint}?per_page=100", "--paginate", "--slurp"], lifecycle
    ))
    artifacts = [
        artifact for page in pages for artifact in page["artifacts"]
        if scope.includes(artifact)
    ]
    records = {
        (artifact["workflow_run"]["id"], artifact["name"]): artifact
        for artifact in artifacts
    }
    prefix = "guest-"
    for artifact in artifacts:
        if not artifact["name"].startswith(prefix):
            continue
        run_id = artifact["workflow_run"]["id"]
        suffix = artifact["name"][len(prefix) :]
        metadata = records.get((run_id, "image-logs-" + suffix))
        if metadata is None or metadata["size_in_bytes"] > 32 * 1024**2:
            continue
        try:
            content = github([f"{endpoint}/{metadata['id']}/zip"], lifecycle)
        except ArtifactMissing:
            continue
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            member = image_manifest_member(archive, recipe)
            if member is None:
                continue
            if member.file_size > 64 * 1024:
                raise ValueError("image artifact manifest exceeds 64 KiB")
            manifest = json.loads(archive.read(member))
        if manifest.get("input_key") != key:
            continue
        require_key(manifest, key)
        lifecycle.check()
        return PublishedImage(artifact["id"], run_id, manifest)
    lifecycle.check()
    return None


def image_bundle_root(download: Path) -> Path:
    if download.is_symlink():
        raise ValueError(
            "image artifact download directory must not be a symlink"
        )
    manifest = download / "manifest.json"
    if manifest.is_file() and not manifest.is_symlink():
        return download

    manifests = [
        path for path in download.rglob("manifest.json")
        if path.is_file() and not path.is_symlink()
    ]
    if not manifests:
        raise FileNotFoundError(
            f"image artifact manifest not found under {download}"
        )
    if len(manifests) != 1:
        raise ValueError(
            f"expected one image artifact manifest under {download}, "
            f"found {len(manifests)}"
        )

    bundle = manifests[0].parent
    if bundle.is_symlink() or not bundle.resolve().is_relative_to(
        download.resolve()
    ):
        raise ValueError(
            "image artifact manifest escapes its download directory"
        )
    return bundle


def verify_image(output: Path, key: str, identifier: str) -> tuple[Path, dict]:
    bundle = image_bundle_root(output)
    recipe = load_recipe(ROOT, identifier)
    manifest = verify_bundle(ROOT, recipe, bundle, key)
    require_key(manifest, key)
    return bundle, manifest


def record_selection(image: PublishedImage | None, record: Path) -> Path | None:
    parent = record.resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    directory = None
    value = None
    if image is not None:
        directory = Path(tempfile.mkdtemp(prefix="image-retained-", dir=parent))
        value = {**asdict(image), "download_directory": str(directory)}
    record.write_text(json.dumps(value, indent=2) + "\n")
    return directory


def discard_download(record: Path) -> None:
    value = json.loads(record.read_text())
    directory = Path(value["download_directory"])
    if (
        directory.parent.resolve() != record.resolve().parent
        or not directory.name.startswith("image-retained-")
    ):
        raise ValueError("download cleanup must stay in its staging directory")
    if directory.is_symlink() or directory.is_file():
        directory.unlink()
    elif directory.exists():
        shutil.rmtree(directory)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reuse scoped image artifacts by verified input identity"
    )
    commands = parser.add_subparsers(dest="operation", required=True)
    finder = commands.add_parser("find")
    finder.add_argument("input_key")
    finder.add_argument("record", type=Path)
    verifier = commands.add_parser("verify")
    verifier.add_argument("output", type=Path)
    verifier.add_argument("input_key")
    adopter = commands.add_parser("adopt")
    adopter.add_argument("source", type=Path)
    adopter.add_argument("output", type=Path)
    adopter.add_argument("input_key")
    for command in (finder, verifier, adopter):
        command.add_argument("--recipe", required=True)
    discard = commands.add_parser("discard")
    discard.add_argument("record", type=Path)
    args = parser.parse_args()
    with Lifecycle().installed() as lifecycle:
        if args.operation == "discard":
            discard_download(args.record)
        elif args.operation == "adopt":
            bundle, manifest = verify_image(
                args.source, args.input_key, args.recipe
            )
            lifecycle.check()
            if args.output.exists() or args.output.is_symlink():
                raise FileExistsError(args.output)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            bundle.rename(args.output)
            recipe = load_recipe(ROOT, args.recipe)
            mark_verified_bundle(ROOT, recipe, args.output, manifest)
        elif args.operation == "verify":
            verify_image(args.output, args.input_key, args.recipe)
        else:
            image = find_image(args.input_key, Scope.environment(), lifecycle,
                               args.recipe)
            directory = record_selection(image, args.record)
            print(f"artifact-id={image.artifact_id if image else ''}")
            print(f"run-id={image.run_id if image else ''}")
            print(f"download-dir={directory if directory else ''}")
        lifecycle.check()


if __name__ == "__main__":
    main()
