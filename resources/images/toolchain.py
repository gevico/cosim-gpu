# SPDX-License-Identifier: Apache-2.0

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile

from .errors import ImageError
from .fingerprint import sha256_file
from .process import run_logged
from .recipe import ImageRecipe


PACKER_VERSION = "1.16.1"
ANSIBLE_CORE_VERSION = "2.18.6"
IMAGE_TOOL_DIR = Path("build/tools/images")
PACKER_ROOT = Path("resources/images/packer")
RESULT_FETCH_PLAYBOOK = Path("resources/images/ansible/fetch-results.yml")
ANSIBLE_REQUIREMENTS = Path("resources/images/requirements.txt")


@dataclass(frozen=True)
class Toolchain:
    qemu: Path
    qemu_architecture: str
    qemu_img: Path
    qemu_version: str
    qemu_sha256: str
    qemu_img_version: str
    qemu_img_sha256: str


def create_temporary_ssh_keypair(
    workspace: Path,
) -> tuple[Path, Path, str]:
    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        raise ImageError("ssh-keygen is missing; install openssh-client")
    temporary_root = workspace / "build/tmp/packer"
    temporary_root.mkdir(parents=True, exist_ok=True)
    directory = Path(
        tempfile.mkdtemp(prefix="ssh-key-", dir=temporary_root)
    )
    private_key = directory / "id_rsa"
    try:
        subprocess.run(
            [
                ssh_keygen,
                "-q",
                "-t",
                "rsa",
                "-b",
                "4096",
                "-m",
                "PEM",
                "-N",
                "",
                "-f",
                str(private_key),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        public_key = private_key.with_name("id_rsa.pub").read_text(
            encoding="utf-8"
        ).strip()
    except (OSError, subprocess.CalledProcessError) as error:
        shutil.rmtree(directory, ignore_errors=True)
        detail = (
            error.stderr.strip()
            if isinstance(error, subprocess.CalledProcessError)
            and error.stderr
            else str(error)
        )
        raise ImageError(
            f"cannot generate temporary Packer SSH key: {detail}"
        ) from error
    return directory, private_key, public_key


def inspect_toolchain(
    workspace: Path,
    recipe: ImageRecipe,
    *,
    require_kernel_tools: bool = True,
) -> tuple[Toolchain | None, list[str]]:
    missing: list[str] = []
    qemu = qemu_binary(workspace, recipe.architecture)
    qemu_img = qemu_img_binary(workspace)
    if qemu is None:
        missing.append(
            "QEMU executable is missing; build it with just build-qemu "
            "or set COSIM_IMAGE_QEMU_BIN/QEMU_BIN"
        )
    if qemu_img is None:
        missing.append(
            "qemu-img is missing; run just build-qemu or set "
            "COSIM_IMAGE_QEMU_IMG/QEMU_IMG"
        )
    if shutil.which("ssh-keygen") is None:
        missing.append("ssh-keygen is missing; install openssh-client")
    if (
        require_kernel_tools
        and recipe.kernel_file
        and shutil.which("readelf") is None
        and qemu_img is not None
    ):
        missing.append("readelf is missing; install binutils")
    if missing:
        return None, missing
    assert qemu is not None and qemu_img is not None
    try:
        qemu_version = subprocess.check_output(
            [str(qemu), "--version"], text=True
        ).splitlines()[0]
        qemu_img_version = subprocess.check_output(
            [str(qemu_img), "--version"], text=True
        ).splitlines()[0]
    except (OSError, subprocess.CalledProcessError, IndexError) as error:
        return None, [f"cannot read QEMU tool versions: {error}"]
    return Toolchain(
        qemu,
        recipe.architecture,
        qemu_img,
        qemu_version,
        sha256_file(qemu),
        qemu_img_version,
        sha256_file(qemu_img),
    ), []


def qemu_binary(workspace: Path, architecture: str) -> Path | None:
    requested = (
        os.environ.get("COSIM_IMAGE_QEMU_BIN")
        or os.environ.get("QEMU_BIN")
    )
    target = {
        "x86_64": "x86_64",
        "aarch64": "aarch64",
        "riscv64": "riscv64",
    }[architecture]
    return _qemu_tool(workspace, f"qemu-system-{target}", requested)


def qemu_img_binary(workspace: Path) -> Path | None:
    requested = (
        os.environ.get("COSIM_IMAGE_QEMU_IMG")
        or os.environ.get("QEMU_IMG")
    )
    return _qemu_tool(workspace, "qemu-img", requested)


def _qemu_tool(
    workspace: Path, name: str, requested: str | None
) -> Path | None:
    candidate = workspace / "build/qemu" / name
    if requested:
        requested_path = Path(requested)
        if requested_path.is_absolute() or "/" in requested:
            candidate = (
                requested_path
                if requested_path.is_absolute()
                else workspace / requested_path
            )
        else:
            selected = shutil.which(requested)
            if selected is None:
                return None
            candidate = Path(selected)
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return candidate.resolve()
    return None


def packer_variables(
    recipe: ImageRecipe,
    stage: Path,
    tools: Toolchain,
    ansible: Path,
    fetched: Path,
    ansible_temp: Path,
    *,
    result_fetch_playbook: Path,
    ssh_private_key_file: Path,
    ssh_public_key: str,
    base_image: str | None = None,
) -> dict:
    return {
        "recipe_id": recipe.identifier,
        "base_image": base_image or recipe.base_url,
        "base_checksum": recipe.base_sha256,
        "qemu_binary": str(tools.qemu),
        "output_directory": str(stage / "packer-output"),
        "image_name": recipe.image_name,
        "disk_size": recipe.disk_size,
        "disk_format": recipe.disk_format,
        "builder_cpus": recipe.cpus,
        "builder_memory": recipe.memory_mb,
        "ssh_username": recipe.ssh_username,
        "ssh_private_key_file": str(ssh_private_key_file),
        "ssh_public_key": ssh_public_key,
        "accelerator": recipe.accelerator,
        "machine_type": recipe.machine_type,
        "cpu_model": recipe.cpu_model,
        "ansible_playbook": str(recipe.playbook_file),
        "result_fetch_playbook": str(result_fetch_playbook),
        "ansible_command": str(ansible),
        "ansible_tmp_dir": str(ansible_temp),
        "ansible_variables": ansible_variables(recipe, fetched),
    }


def ansible_variables(recipe: ImageRecipe, fetched: Path) -> dict:
    return {
        "cosim_recipe": {
            "distribution": recipe.distribution,
            "release": recipe.release,
            "architecture": recipe.architecture,
            "software": recipe.software,
            "software_release": recipe.software_release,
        },
        "cosim_recipe_variables": recipe.variables,
        "cosim_provision_files": {
            name: str(path.resolve())
            for name, path in recipe.provision_files.items()
        },
        "cosim_result_files": [
            asdict(result_file) for result_file in recipe.result_files
        ],
        "cosim_result_directory": str(fetched),
    }


def validate_ansible(
    workspace: Path,
    recipe: ImageRecipe,
    ansible: Path,
    *,
    result_fetch_playbook: Path | None = None,
) -> None:
    output_directory = workspace / "build/images/.ansible-syntax"
    output_directory.mkdir(parents=True, exist_ok=True)
    variables = json.dumps(ansible_variables(recipe, output_directory))
    fetch_playbook = (
        result_fetch_playbook
        if result_fetch_playbook is not None
        else workspace / RESULT_FETCH_PLAYBOOK
    )
    for playbook in (recipe.playbook_file, fetch_playbook):
        run_logged(
            [
                str(ansible),
                "--syntax-check",
                "--inventory",
                "default,",
                "--connection",
                "local",
                "--extra-vars",
                variables,
                str(playbook),
            ],
            workspace,
            tool_environment(workspace),
            workspace / "build/logs/ansible-syntax.log",
        )


def ensure_packer(workspace: Path) -> Path:
    local = workspace / IMAGE_TOOL_DIR / "packer" / PACKER_VERSION / "packer"
    if local.is_file() and os.access(local, os.X_OK):
        if _version_text(local).startswith(f"Packer v{PACKER_VERSION}"):
            return local
    platform_name = (
        "linux" if platform.system() == "Linux"
        else "darwin" if platform.system() == "Darwin"
        else ""
    )
    machine = platform.machine().lower()
    architecture = (
        "amd64" if machine in {"x86_64", "amd64"}
        else "arm64" if machine in {"aarch64", "arm64"}
        else ""
    )
    if not platform_name or not architecture:
        raise ImageError(
            f"unsupported Packer host: {platform.system()} {platform.machine()}"
        )
    archive_name = f"packer_{PACKER_VERSION}_{platform_name}_{architecture}.zip"
    release = f"https://releases.hashicorp.com/packer/{PACKER_VERSION}"
    tool_dir = local.parent
    tool_dir.mkdir(parents=True, exist_ok=True)
    archive_path = tool_dir / archive_name
    sums_path = tool_dir / f"packer_{PACKER_VERSION}_SHA256SUMS"
    try:
        _download(f"{release}/{archive_name}", archive_path)
        _download(f"{release}/packer_{PACKER_VERSION}_SHA256SUMS", sums_path)
        expected = _checksum_for(sums_path, archive_name)
        if sha256_file(archive_path) != expected:
            archive_path.unlink(missing_ok=True)
            raise ImageError(
                f"Packer archive checksum mismatch: {archive_name}"
            )
        with zipfile.ZipFile(archive_path) as archive:
            local.write_bytes(archive.read("packer"))
        local.chmod(0o755)
    except (
        OSError,
        urllib.error.URLError,
        zipfile.BadZipFile,
        KeyError,
    ) as error:
        raise ImageError(
            f"cannot install Packer {PACKER_VERSION}: {error}"
        ) from error
    return local


def ensure_ansible(workspace: Path) -> Path:
    executable = ansible_executable(workspace)
    if executable.is_file() and os.access(executable, os.X_OK):
        if (
            f"ansible-playbook [core {ANSIBLE_CORE_VERSION}]"
            in _version_text(executable)
        ):
            return executable
    venv_dir = workspace / IMAGE_TOOL_DIR / "ansible" / ANSIBLE_CORE_VERSION
    python = shutil.which("python3")
    if python is None:
        raise ImageError(
            "python3 is required to install the pinned Ansible environment"
        )
    if not (venv_dir / "bin/python").is_file():
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([python, "-m", "venv", str(venv_dir)], check=True)
    pip = venv_dir / "bin/pip"
    requirement = workspace / ANSIBLE_REQUIREMENTS
    subprocess.run([
        str(pip),
        "install",
        "--disable-pip-version-check",
        "--no-warn-script-location",
        "--requirement", str(requirement),
    ], check=True)
    executable = venv_dir / "bin/ansible-playbook"
    if (
        not executable.is_file()
        or f"ansible-playbook [core {ANSIBLE_CORE_VERSION}]"
        not in _version_text(executable)
    ):
        raise ImageError(
            f"Ansible Core {ANSIBLE_CORE_VERSION} was not installed correctly"
        )
    return executable


def ansible_executable(workspace: Path) -> Path:
    return (
        workspace / IMAGE_TOOL_DIR / "ansible"
        / ANSIBLE_CORE_VERSION / "bin/ansible-playbook"
    )


def packer_environment(
    workspace: Path, qemu_img: Path, stage: Path
) -> dict[str, str]:
    # Packer resolves this fixed name independently of its qemu_binary setting.
    helpers = stage / "tools"
    helpers.mkdir(parents=True, exist_ok=True)
    alias = helpers / "qemu-img"
    alias.unlink(missing_ok=True)
    alias.symlink_to(qemu_img.resolve())
    environment = tool_environment(workspace)
    environment["PATH"] = os.pathsep.join(
        (str(helpers.resolve()), environment.get("PATH", os.defpath))
    )
    return environment


def tool_environment(workspace: Path) -> dict[str, str]:
    cache = workspace / "build/cache/packer"
    temp = workspace / "build/tmp/packer"
    plugins = cache / "plugins"
    cache.mkdir(parents=True, exist_ok=True)
    plugins.mkdir(parents=True, exist_ok=True)
    temp.mkdir(parents=True, exist_ok=True)
    return {
        **os.environ,
        "PACKER_CACHE_DIR": str(cache),
        "PACKER_PLUGIN_PATH": str(plugins),
        "PACKER_TMP_DIR": "build/tmp/packer",
        "TMPDIR": "build/tmp/packer",
        "CHECKPOINT_DISABLE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _version_text(executable: Path) -> str:
    try:
        return subprocess.check_output(
            [str(executable), "--version"],
            text=True,
            stderr=subprocess.STDOUT,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ImageError(f"cannot run {executable}: {error}") from error


def _download(url: str, destination: Path) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "cosim-gpu-image-builder"},
    )
    with (
        urllib.request.urlopen(request, timeout=60) as response,
        destination.open("wb") as output,
    ):
        shutil.copyfileobj(response, output)


def _checksum_for(path: Path, filename: str) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].lstrip("*") == filename:
            if re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]):
                return fields[0].lower()
    raise ImageError(f"checksum entry for {filename} is missing")
