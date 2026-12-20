"""Package the offline Windows x64 engine and its FFmpeg source archives."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "data/native-build"
CACHE = ROOT / "data/bundle-downloads"
VERSION = "1.2.0"
PYTHON = "python-3.13.17-embed-amd64.zip"
FFMPEG = "ffmpeg-n8.1.3-1018-g945159fc5b-win64-lgpl-shared-8.1.zip"
FFMPEG_RELEASE = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-30-12-45"
FFMPEG_SOURCE = "ffmpeg-945159fc5b-source.tar.gz"
FFMPEG_RECIPES = "ffmpeg-build-recipes-c749f2e.tar.gz"
MERT_LICENSE = "mert-CC-BY-NC-4.0.txt"
MODEL = "mert_v1_95m.onnx"
GPU_ADDON_NOTE = """\
Foo Sonic MERT - optional CUDA add-on
=====================================

Extract this archive over the installed engine folder, replacing packages\\onnxruntime.
It includes ONNX Runtime GPU 1.32.0 with the CUDA 13 and cuDNN 9 runtime libraries.
The engine uses the CUDA execution provider when an NVIDIA GPU with compute capability
7.5 or newer (Turing or later) and a CUDA 13 driver (580 or newer) are available, and
falls back to the CPU execution provider otherwise.
Set FOO_SONIC_MERT_CUDA_DIR to a folder containing CUDA and cuDNN DLLs to use system
libraries instead, and FOO_SONIC_MERT_DEVICE=cpu to force the CPU.
The NVIDIA runtime licenses are under packages/nvidia_*.dist-info/licenses/.
"""
ASSETS = {
    PYTHON: ("9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
             f"https://www.python.org/ftp/python/3.13.17/{PYTHON}"),
    FFMPEG: ("ee25bbe9f737686b2184ff119cada3f3db3371e73d9a5839c63feaee84537d4e",
             f"{FFMPEG_RELEASE.replace('/tag/', '/download/')}/{FFMPEG}"),
    FFMPEG_SOURCE: ("5c7e577c1b820fb0f7f22354878e540cd08a025125b893e55bfc8d4dc200647a",
                    "https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/945159fc5ba05803b630b64bfe62ace6d50b85ad"),
    FFMPEG_RECIPES: ("ab069bc6e1e6929c1693620ce5c1d183994b3695ddfecb2709af214833486f17",
                     "https://codeload.github.com/FFmpeg-Builds/FFmpeg-Builds/tar.gz/c749f2e6531ef8ff4b83c5babe7af739d5243aa6"),
    MERT_LICENSE: ("cc97a2c4ff7723a1f25179dc7c18f676fa84191bbb36ea7d0061acaf3c102559",
                   "https://raw.githubusercontent.com/spdx/license-list-data/",
                   "b8d6af45ad2fcfed61bb85a8ad068aa4a77eadf9/text/CC-BY-NC-4.0.txt"),
    MODEL: ("f3101b8b93a1d4b2a75dd4621589216465de1ef788348b403d3cf9835c74a08b",
            "https://huggingface.co/debjan/foo-sonic-mert-v1-95m/resolve/",
            "424bb0f46f0befb0c3186f7716344e7cfc6cc559/mert_v1_95m.onnx"),
}

WHEELS = {
    "flatbuffers-26.12.11-py3-none-any.whl": "d66fbef33012bcb895eed8254f91ced8c3d5ef4ed6019ae3fe96195edd53e6b3",
    "numpy-2.5.5-cp313-cp313-win_amd64.whl": "e0608d1585557b68dcb6a70a41654f7536567960afad79d91752d2863b242b68",
    "onnxruntime-1.32.0-cp313-cp313-win_amd64.whl": "c7f9aa98036ba2a47aa041a4a8c6d0a1f7bfe1bde44c131dcd15ce334f2f148d",
    "packaging-26.4-py3-none-any.whl": "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2",
    "protobuf-7.37.1-cp310-abi3-win_amd64.whl": "95e9203bdda228df098d4edee78602d00d31939189cddebd488e2c3990834cc8",
}

GPU_WHEELS = {
    "onnxruntime_gpu-1.32.0-cp313-cp313-win_amd64.whl":
        "9e7b6b5772c5cd99be9c47dace5f0b2faf4608f6ab638cdc0bccc096405baaee",
    "nvidia_cublas-13.11.0.59-py3-none-win_amd64.whl":
        "d588500dea1bbb55139862456cfb9d869c984ffd408a28f04351a47f19eec3b0",
    "nvidia_cuda_nvrtc-13.5.79-py3-none-win_amd64.whl":
        "2c0103d6359b7e4cc772545e61cc0e0c7eb2cc5c20065bd6439293f20eea969f",
    "nvidia_cuda_runtime-13.5.76-py3-none-win_amd64.whl":
        "424d690b162ede9cfca058fb9f48a195d34cd67a424040a75fceb467b5caf9c8",
    "nvidia_cudnn_cu13-9.29.0.40-py3-none-win_amd64.whl":
        "62d58751d449331dd064c94935a8c89b39c8812b27c10b793e1c457f7a87b0c5",
    "nvidia_cufft-12.5.0.65-py3-none-win_amd64.whl":
        "4c14de5c90208d5d50c1e2edaa2be6777d9bc7938974a55add94606c0ce20ef7",
    "nvidia_curand-10.4.5.76-py3-none-win_amd64.whl":
        "8f74e097b9e3670f5caebf6fe244e89966bbbfb8c1b622da87f0be1b5e9adf1a",
    "nvidia_nvjitlink-13.5.79-py3-none-win_amd64.whl":
        "999db16f69b485ca0ce1c81fbdd28a308137662d8f6585790ab75b49510c83b8",
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fetch(path: Path, sha256: str, *url_parts: str) -> Path:
    url = "".join(url_parts)
    if path.is_file() and digest(path) == sha256:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        staging = Path(output.name)
    try:
        print(f"Downloading {path.name}", flush=True)
        with urlopen(url, timeout=90) as response, staging.open("wb") as output:
            shutil.copyfileobj(response, output)
        if digest(staging) != sha256:
            raise ValueError(f"Unexpected SHA-256 for {path.name}")
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)
    return path


def fetch_wheel(name: str, sha256: str) -> Path:
    path = CACHE / "wheels" / name
    if path.is_file() and digest(path) == sha256:
        return path
    project, version, *_ = name.split("-")
    with urlopen(f"https://pypi.org/pypi/{project}/{version}/json", timeout=45) as response:
        files = json.load(response)["urls"]
    item = next(item for item in files if item["filename"] == name)
    if item["digests"]["sha256"] != sha256:
        raise ValueError(f"PyPI metadata does not match the lock for {name}")
    return fetch(path, sha256, item["url"])


def add_zip_members(target: ZipFile, source: Path, destination):
    with ZipFile(source) as upstream:
        for member in upstream.infolist():
            path = PurePosixPath(member.filename)
            if member.is_dir():
                continue
            if path.is_absolute() or ".." in path.parts or "\\" in member.filename:
                raise ValueError(f"Invalid path in {source.name}")
            output = destination(path)
            if output is not None:
                with upstream.open(member) as data, target.open(output, "w") as copy:
                    shutil.copyfileobj(data, copy)


def ffmpeg_destination(path):
    relative = path.relative_to(path.parts[0])
    if relative.as_posix() == "LICENSE.txt":
        return "licenses/FFmpeg-LGPL-3.0.txt"
    if relative.parent.as_posix() == "bin" and (
        relative.suffix.lower() == ".dll" or relative.name in {"ffmpeg.exe", "ffprobe.exe"}
    ):
        return f"ffmpeg/{relative}"
    return None


def wheel_destination(path):
    if path.parts[0].endswith(".data"):
        if path.parts[1] not in {"purelib", "platlib"}:
            return None
        path = PurePosixPath(*path.parts[2:])
    return f"packages/{path}"


def build(sdk: Path, crt: Path) -> None:
    inputs = {name: fetch(ROOT / "data" / MODEL if name == MODEL else CACHE / name, *pin)
              for name, pin in ASSETS.items()}
    wheels = [fetch_wheel(name, sha256) for name, sha256 in WHEELS.items()]
    stem = f"foo_sonic_mert-{VERSION}"
    engine_path = DIST / f"{stem}-x64-engine.zip"
    source_path = DIST / f"{stem}-ffmpeg-source.zip"
    staging_engine, staging_source = (path.with_suffix(path.suffix + ".tmp")
                                      for path in (engine_path, source_path))
    try:
        with ZipFile(staging_engine, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            archive.write(ROOT / "LICENSE", "licenses/Foo-Sonic-MIT.txt")
            archive.write(sdk / "sdk-license.txt", "licenses/foobar2000-SDK.txt")
            archive.write(sdk / "pfc/pfc-license.txt", "licenses/pfc.txt")
            archive.write(inputs[MERT_LICENSE], "licenses/MERT-CC-BY-NC-4.0.txt")
            archive.write(inputs[MODEL], f"data/{MODEL}")
            archive.write(ROOT / "docs/distribution.md", "THIRD-PARTY.md")
            add_zip_members(archive, inputs[PYTHON],
                            lambda p: f"python/{p}" if p.name != "python313._pth" else None)
            archive.writestr("python/python313._pth", "python313.zip\n.\n..\n../packages\n")
            for runtime in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"):
                archive.write(crt / runtime, f"python/{runtime}")
            for wheel in wheels:
                add_zip_members(archive, wheel, wheel_destination)
            for module in sorted((ROOT / "foo_sonic_mert").glob("*.py")):
                archive.write(module, f"foo_sonic_mert/{module.name}")
            add_zip_members(archive, inputs[FFMPEG], ffmpeg_destination)
            with tarfile.open(inputs[FFMPEG_SOURCE]) as source:
                license_file = next(member for member in source if member.name.endswith("/COPYING.GPLv3"))
                license_text = source.extractfile(license_file)
                if license_text is None:
                    raise ValueError(
                        f"Unable to extract {license_file.name} from {inputs[FFMPEG_SOURCE]}."
                    )
                with license_text:
                    archive.writestr("licenses/FFmpeg-GPL-3.0.txt", license_text.read())
        with ZipFile(staging_source, "w", ZIP_STORED) as archive:
            archive.write(inputs[FFMPEG_SOURCE], FFMPEG_SOURCE)
            archive.write(inputs[FFMPEG_RECIPES], FFMPEG_RECIPES)
            archive.write(ROOT / "docs/distribution.md", "README.md")
        staging_engine.replace(engine_path)
        staging_source.replace(source_path)
    finally:
        staging_engine.unlink(missing_ok=True)
        staging_source.unlink(missing_ok=True)
    for path in (engine_path, source_path):
        print(f"{digest(path)}  {path.name}")


def build_addon(suffix: str, note_name: str, note: str, wheel_pins: dict[str, str]) -> None:
    wheels = [fetch_wheel(name, sha256) for name, sha256 in wheel_pins.items()]
    addon_path = DIST / f"foo_sonic_mert-{VERSION}-x64-engine-{suffix}.zip"
    staging = addon_path.with_suffix(addon_path.suffix + ".tmp")
    try:
        with ZipFile(staging, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            archive.writestr(note_name, note)
            for wheel in wheels:
                add_zip_members(archive, wheel, wheel_destination)
        staging.replace(addon_path)
    finally:
        staging.unlink(missing_ok=True)
    print(f"{digest(addon_path)}  {addon_path.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--crt", type=Path, help="Visual Studio x64 CRT REDIST folder")
    parser.add_argument("--gpu", action="store_true", help="build the optional CUDA add-on archive")
    args = parser.parse_args()
    if args.gpu:
        if args.sdk or args.crt:
            parser.error("--gpu does not use --sdk or --crt.")
        build_addon("gpu-cuda", "GPU-ADDON.txt", GPU_ADDON_NOTE, GPU_WHEELS)
    else:
        if not args.sdk or not args.crt:
            parser.error("--sdk and --crt are required unless --gpu is used.")
        build(args.sdk, args.crt)
