#!/usr/bin/env python3
"""Build one .akg archive from a package's [build] section.

Usage: pack-akg.py <package> <arch>
Reads akgur/<package>/main.toml, clones/extracts [build].source, runs
[build].commands with $AKG_DESTDIR/$AKG_ARCH/$AKG_SRCDIR set, then packs
the result into dist/<package>-<arch>.akg (tar + zstd, Akg.toml at the
archive root, see SPEC.md) and appends metadata to dist/meta-<arch>.jsonl.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import urllib.request

ARCH_NAMES = {"aarch64", "arm", "x86_64", "i686", "all"}
ARCHIVE_EXTS = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".zip")


def run(cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: pack-akg.py <package> <arch>")
    pkg, arch = sys.argv[1], sys.argv[2]
    if arch not in ARCH_NAMES:
        sys.exit(f"unknown arch: {arch}")
    with open(os.path.join("akgur", pkg, "main.toml"), "rb") as f:
        meta = tomllib.load(f)
    if "build" not in meta:
        sys.exit(f"{pkg}: no [build] section, nothing to do")
    build = meta["build"]

    work = tempfile.mkdtemp(prefix="akg-build-")
    try:
        src = build.get("source", "")
        srcdir = os.path.join(work, "src")
        if src.lower().endswith(ARCHIVE_EXTS):
            archive = os.path.join(work, os.path.basename(src))
            urllib.request.urlretrieve(src, archive)
            os.mkdir(srcdir)
            if archive.endswith(".zip"):
                run(["unzip", "-q", archive, "-d", srcdir])
            else:
                run(["tar", "-xf", archive, "-C", srcdir, "--strip-components=1"])
        elif src.startswith("git+https://") or src.startswith("https://"):
            url = src[4:] if src.startswith("git+") else src
            run(["git", "clone", "--depth", "1", url, srcdir])
        else:
            sys.exit(f"{pkg}: [build].source is missing or unsupported: {src!r}")

        destdir = os.path.join(work, "dest")
        os.makedirs(destdir)
        env = dict(os.environ)
        env.update({
            "AKG_ARCH": arch,
            "AKG_DESTDIR": destdir,
            "AKG_SRCDIR": srcdir,
            "AKG_PKG": pkg,
            "AKG_VERSION": meta["version"],
        })
        env.update(build.get("env", {}))
        for cmd in build.get("commands", []):
            run(["bash", "-ec", cmd], cwd=srcdir, env=env)

        # Akg.toml at the archive root (required by SPEC.md).
        akgtoml = os.path.join(destdir, "Akg.toml")
        if not os.path.isfile(akgtoml):
            lines = [
                f'name = "{meta["name"]}"',
                f'version = "{meta["version"]}"',
                f'arch = "{arch}"',
            ]
            if meta.get("description"):
                desc = meta["description"].replace('"', '\\"')
                lines.append(f'description = "{desc}"')
            if meta.get("depends"):
                deps = ", ".join(f'"{d}"' for d in meta["depends"])
                lines.append(f"depends = [{deps}]")
            with open(akgtoml, "w") as f:
                f.write("\n".join(lines) + "\n")

        os.makedirs("dist", exist_ok=True)
        out = os.path.join("dist", f"{pkg}-{arch}.akg")
        run(["tar", "--zstd", "-cf", out, "-C", destdir, "."])

        sha = hashlib.sha256()
        size = 0
        with open(out, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                sha.update(chunk)
                size += len(chunk)
        meta_line = {
            "package": pkg,
            "arch": arch,
            "version": meta["version"],
            "sha256": sha.hexdigest(),
            "size": size,
            "file": out,
        }
        with open(os.path.join("dist", f"meta-{arch}.jsonl"), "a") as f:
            f.write(json.dumps(meta_line) + "\n")
        print(json.dumps(meta_line))
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
