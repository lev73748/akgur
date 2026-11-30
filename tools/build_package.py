#!/usr/bin/env python3
"""Build .akg packages from main.toml recipes or fetch prebuilt .akg files.

Requires Python 3.11+ and zstandard. Build commands are trusted maintainer code.
"""
from __future__ import annotations
import argparse
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from urllib.parse import urlparse

ARCHES = ("aarch64", "arm", "x86_64", "i686")
MAX_SOURCE = 512 * 1024 * 1024
ROOT = pathlib.Path.cwd()

def log(message):
    print(f"[akg-build] {message}", flush=True)

def run(command, cwd, env):
    log(f"$ {command}")
    subprocess.run(command, cwd=cwd, env=env, shell=True, check=True, executable="/bin/bash")

def download(url, destination):
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"only HTTPS sources are supported: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "akg-builder/1.0"})
    size = 0
    with urllib.request.urlopen(request, timeout=180) as response, open(destination, "wb") as out:
        if urlparse(response.geturl()).scheme != "https":
            raise ValueError("source redirected away from HTTPS")
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_SOURCE:
                raise ValueError("source archive exceeds 512 MiB")
            out.write(chunk)

def safe_extract(archive, destination):
    destination = pathlib.Path(destination).resolve()
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            target = (destination / member.name).resolve()
            if target != destination and destination not in target.parents:
                raise ValueError(f"unsafe path in source archive: {member.name}")
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise ValueError(f"unsupported source archive entry: {member.name}")
        tf.extractall(destination, filter="data")

def acquire_source(build, work):
    source = build.get("source")
    if not source:
        raise ValueError("[build].source is required for source builds")
    if isinstance(source, str) and source.startswith("https://"):
        archive = work / "source.tar"
        download(source, archive)
        srcdir = work / "src"
        srcdir.mkdir()
        safe_extract(archive, srcdir)
        children = list(srcdir.iterdir())
        return children[0] if len(children) == 1 and children[0].is_dir() else srcdir
    if isinstance(source, str) and source.startswith("git+https://"):
        repo = source[len("git+"):]
        subprocess.run(["git", "clone", "--depth", "1", repo, str(work / "src")], check=True)
        return work / "src"
    local = pathlib.Path(source)
    if not local.is_absolute():
        local = ROOT / local
    if not local.exists():
        raise ValueError(f"local source does not exist: {local}")
    dest = work / "src"
    shutil.copytree(local, dest, dirs_exist_ok=True)
    return dest

def create_archive(pkg, version, arch, description, depends, destdir, output):
    try:
        import zstandard
    except ImportError as exc:
        raise RuntimeError("install zstandard: python -m pip install zstandard") from exc
    import io
    meta = [
        f'name = "{pkg}"', f'version = "{version}"', f'arch = "{arch}"',
        f'description = {description!r}', "depends = [" + ", ".join(repr(x) for x in depends) + "]",
        "conffiles = []", "", "[triggers]", ""
    ]
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        info = tarfile.TarInfo("Akg.toml")
        payload = ("\n".join(meta)).encode()
        info.size = len(payload); info.mode = 0o644
        import time
        info.mtime = int(time.time())
        tf.addfile(info, io.BytesIO(payload))
        for path in sorted(destdir.rglob("*")):
            rel = path.relative_to(destdir).as_posix()
            if path.is_symlink():
                raise ValueError(f"symlinks in staged package are not supported: {rel}")
            if path.is_dir():
                info = tf.gettarinfo(str(path), arcname=rel + "/")
                tf.addfile(info)
            elif path.is_file():
                info = tf.gettarinfo(str(path), arcname=rel)
                with path.open("rb") as stream:
                    tf.addfile(info, stream)
    compressor = zstandard.ZstdCompressor(level=15)
    output.write_bytes(compressor.compress(raw.getvalue()))
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return digest, output.stat().st_size

def build(args):
    recipe_path = pathlib.Path(args.recipe)
    data = tomllib.loads(recipe_path.read_text("utf-8"))
    pkg = data["name"]; version = data["version"]
    arch = args.arch
    if arch not in ARCHES and arch != "all":
        raise ValueError(f"unsupported architecture: {arch}")
    build_cfg = data.get("build", {})
    prebuilt = data.get("prebuilt", {})
    if arch in prebuilt:
        url = prebuilt[arch]
        out = pathlib.Path(args.output or f"{pkg}-{version}-{arch}.akg")
        download(url, out)
        digest = hashlib.sha256(out.read_bytes()).hexdigest()
        print(f"AKG_FILE={out.resolve()}")
        print(f"AKG_SHA256={digest}")
        print(f"AKG_SIZE={out.stat().st_size}")
        return
    if build_cfg.get("type") == "prebuilt":
        raise ValueError(f"no prebuilt URL configured for {arch}")
    if not build_cfg:
        raise ValueError("recipe needs [build] or [prebuilt]")
    out = pathlib.Path(args.output or f"{pkg}-{version}-{arch}.akg")
    with tempfile.TemporaryDirectory(prefix="akg-build-") as temp:
        work = pathlib.Path(temp)
        src = acquire_source(build_cfg, work)
        destdir = work / "destdir"
        destdir.mkdir()
        env = os.environ.copy()
        env.update({
            "AKG_ARCH": arch, "AKG_NAME": pkg, "AKG_VERSION": version,
            "AKG_DESTDIR": str(destdir), "DESTDIR": str(destdir),
            "PREFIX": "/", "CARGO_BUILD_TARGET": env.get("CARGO_BUILD_TARGET", ""),
        })
        env.update({str(k): str(v) for k, v in build_cfg.get("env", {}).items()})
        kind = build_cfg.get("type", "custom")
        defaults = {
            "rust": ["cargo build --release"],
            "cmake": ["cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr", "cmake --build build --parallel", "cmake --install build"],
            "make": ["make -j$(nproc)", "make DESTDIR=\"$AKG_DESTDIR\" PREFIX=/ install"],
            "go": ["go build -o build/app ./...", "install -Dm755 build/app \"$AKG_DESTDIR/usr/bin/app\""],
            "python": ["python -m pip install . --root \"$AKG_DESTDIR\" --prefix=/ --no-deps"],
            "custom": [],
        }
        if kind not in defaults:
            raise ValueError(f"unknown build.type '{kind}'; use rust, cmake, make, go, python or custom")
        commands = build_cfg.get("commands", defaults[kind])
        if not commands:
            raise ValueError(f"build.type={kind} requires build.commands")
        for command in commands:
            run(command, src, env)
        if not any(destdir.iterdir()):
            raise ValueError("build completed but AKG_DESTDIR is empty; install files into $AKG_DESTDIR")
        digest, size = create_archive(pkg, version, arch, data["description"], data.get("depends", []), destdir, out)
    print(f"AKG_FILE={out.resolve()}")
    print(f"AKG_SHA256={digest}")
    print(f"AKG_SIZE={size}")

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--recipe", default="main.toml")
    ap.add_argument("--arch", required=True, choices=(*ARCHES, "all"))
    ap.add_argument("--output")
    args = ap.parse_args()
    build(args)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
