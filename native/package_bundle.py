"""Package the offline Windows x64 component and its FFmpeg source archives."""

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
VERSION = "1.1.0"
PYTHON = "python-3.13.17-embed-amd64.zip"
FFMPEG = "ffmpeg-n8.1.3-41-ga8029b6528-win64-lgpl-shared-8.1.zip"
FFMPEG_RELEASE = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-26-12-56"
FFMPEG_SOURCE = "ffmpeg-a8029b6528-source.tar.gz"
FFMPEG_RECIPES = "ffmpeg-build-recipes-d05871a.tar.gz"
MUSICNN_LICENSE = "musicnn-ISC.txt"
MODEL = "musicnn_embedding.onnx"

ASSETS = {
    PYTHON: ("9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
             f"https://www.python.org/ftp/python/3.13.17/{PYTHON}"),
    FFMPEG: ("372016b1248544b4ffc290ae41c9c57e6441bd0da32068ea18032a25b7b36e08",
             f"{FFMPEG_RELEASE.replace('/tag/', '/download/')}/{FFMPEG}"),
    FFMPEG_SOURCE: ("ce3fa044e0dd97ac7a2e7af710056daa850464ec11bdf804a8033c5eae1ec706",
                    "https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/a8029b6528fecbcb5d99b331cfc76e6467b9bc77"),
    FFMPEG_RECIPES: ("94a8469b1db8628932c54a30beadd2ec656e8465d3f2de6a47b3ffdacc15ebf8",
                     "https://codeload.github.com/FFmpeg-Builds/FFmpeg-Builds/tar.gz/d05871a37b5fc80e00714c708edec35c7b9ebfb0"),
    MUSICNN_LICENSE: ("60c4194f702ddd969f969577743546327b4e9db560c07ec286be5cec27f55fcd",
                        "https://raw.githubusercontent.com/jordipons/musicnn/516acb2a0ff5ef73f64547898e018e793152c506/LICENSE.md"),
    MODEL: ("a48ad887950a557aefbb4dcddf58ad4802213ff5fc6fb51eda3507cd797bb9b0",
            f"https://github.com/NeptuneHub/AudioMuse-AI/releases/download/v5.0.0-model/{MODEL}"),
}

WHEELS = {
    "coloredlogs-15.0.1-py2.py3-none-any.whl": "612ee75c546f53e92e70049c9dbfcc18c935a2b9a53b66085ce9ef6a6e5c0934",
    "flatbuffers-25.12.19-py2.py3-none-any.whl": "7634f50c427838bb021c2d66a3d1168e9d199b0607e6329399f04846d42e20b4",
    "humanfriendly-10.0-py2.py3-none-any.whl": "1697e1a8a8f550fd43c2865cd84542fc175a61dcb779b6fee18cf6b6ccba1477",
    "mpmath-1.3.0-py3-none-any.whl": "a0b2b9fe80bbcd81a6647ff13108738cfb482d481d826cc0e02f5b35e5c88d2c",
    "numpy-2.2.6-cp313-cp313-win_amd64.whl": "b0544343a702fa80c95ad5d3d608ea3599dd54d4632df855e4c8d24eb6ecfa1c",
    "onnxruntime-1.23.2-cp313-cp313-win_amd64.whl": "1f9cc0a55349c584f083c1c076e611a7c35d5b867d5d6e6d6c823bf821978088",
    "packaging-26.4-py3-none-any.whl": "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2",
    "protobuf-7.36.2-cp310-abi3-win_amd64.whl": "a300819d441e078a5608c0d3c709796bb548136058fda017ae51d425b44fd353",
    "pyreadline3-3.5.6-py3-none-any.whl": "8449b734232e42a5dcd74048e39b60db2839a4c38cf3ae2bf7707d58b5389c0d",
    "sympy-1.14.0-py3-none-any.whl": "e091cc3e99d2141a0ba2847328f5479b05d94a6635cb96148ccb3f34671bd8f5",
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fetch(path: Path, sha256: str, url: str) -> Path:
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
        return f"engine/ffmpeg/{relative}"
    return None


def wheel_destination(path):
    if path.parts[0].endswith(".data"):
        if path.parts[1] not in {"purelib", "platlib"}:
            return None
        path = PurePosixPath(*path.parts[2:])
    return f"engine/packages/{path}"


def build(component: Path, sdk: Path, crt: Path) -> None:
    inputs = {name: fetch(ROOT / "data" / MODEL if name == MODEL else CACHE / name, *pin)
              for name, pin in ASSETS.items()}
    wheels = [fetch_wheel(name, sha256) for name, sha256 in WHEELS.items()]
    stem = f"foo_sonic-{VERSION}"
    component_path = DIST / f"{stem}-x64.fb2k-component"
    source_path = DIST / f"{stem}-ffmpeg-source.zip"
    staging_component, staging_source = (path.with_suffix(path.suffix + ".tmp")
                                         for path in (component_path, source_path))
    try:
        with ZipFile(staging_component, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            archive.write(component, "foo_sonic.dll")
            archive.write(ROOT / "LICENSE", "licenses/Foo-Sonic-MIT.txt")
            archive.write(sdk / "sdk-license.txt", "licenses/foobar2000-SDK.txt")
            archive.write(sdk / "pfc/pfc-license.txt", "licenses/pfc.txt")
            archive.write(inputs[MUSICNN_LICENSE], "licenses/MusiCNN-ISC.txt")
            archive.write(inputs[MODEL], f"engine/data/{MODEL}")
            archive.write(ROOT / "docs/distribution.md", "THIRD-PARTY.md")
            add_zip_members(archive, inputs[PYTHON],
                            lambda p: f"engine/python/{p}" if p.name != "python313._pth" else None)
            archive.writestr("engine/python/python313._pth", "python313.zip\n.\n..\n../packages\n")
            for runtime in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"):
                archive.write(crt / runtime, f"engine/python/{runtime}")
            for wheel in wheels:
                add_zip_members(archive, wheel, wheel_destination)
            for module in sorted((ROOT / "foo_sonic").glob("*.py")):
                archive.write(module, f"engine/foo_sonic/{module.name}")
            add_zip_members(archive, inputs[FFMPEG], ffmpeg_destination)
            with tarfile.open(inputs[FFMPEG_SOURCE]) as source:
                license_file = next(member for member in source if member.name.endswith("/COPYING.GPLv3"))
                with source.extractfile(license_file) as license_text:
                    archive.writestr("licenses/FFmpeg-GPL-3.0.txt", license_text.read())
        with ZipFile(staging_source, "w", ZIP_STORED) as archive:
            archive.write(inputs[FFMPEG_SOURCE], FFMPEG_SOURCE)
            archive.write(inputs[FFMPEG_RECIPES], FFMPEG_RECIPES)
            archive.write(ROOT / "docs/distribution.md", "README.md")
        staging_component.replace(component_path)
        staging_source.replace(source_path)
    finally:
        staging_component.unlink(missing_ok=True)
        staging_source.unlink(missing_ok=True)
    for path in (component_path, source_path):
        print(f"{digest(path)}  {path.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", type=Path, default=DIST / "bin/foo_sonic.dll")
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--crt", type=Path, required=True, help="Visual Studio x64 CRT REDIST folder")
    args = parser.parse_args()
    build(args.component, args.sdk, args.crt)
