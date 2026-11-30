#!/usr/bin/env python3
"""akgur: build one package for one architecture. Runs inside Termux (see ci_docker.sh).

  akgur_build.py build <package> --arch ARCH --out DIR [--timeout SECONDS]

Steps: fetch the source named in [build] of akgur/<package>/main.toml, run the build
script of the package, add Akg.toml, pack everything into <name>-<version>-<arch>.akg
(tar + zstd) and write result-<name>-<arch>.json next to it. Nothing is uploaded here;
the publish job checks and uploads the file.

The build script runs with these variables:
  AKG_SRC      directory with the sources (the current directory of the script)
  AKG_DEST     install everything here, laid out like $PREFIX (bin/, lib/, share/ ...)
  AKG_ARCH     aarch64, arm, x86_64, i686 (or all)
  AKG_NAME, AKG_VERSION
Trigger scripts may be written to $AKG_DEST/scripts/<anything>.<postinst|preinst|prerm|postrm>.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from urllib.parse import urlparse

import build_index as bi

MAX_SOURCE = 1024 * 1024 * 1024


def log(msg):
    print(f"[akgur] {msg}", flush=True)


def die(msg):
    print(f"[akgur] error: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run(cmd, **kw):
    log("+ " + " ".join(cmd))
    r = subprocess.run(cmd, **kw)
    if r.returncode != 0:
        die(f"command failed ({r.returncode}): {' '.join(cmd)}")


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "akgur-build"})
    h = hashlib.sha256()
    n = 0
    with urllib.request.urlopen(req, timeout=300) as r:
        if urlparse(r.geturl()).scheme != "https":
            die("the source link redirected to something that is not https")
        with open(dest, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                n += len(b)
                if n > MAX_SOURCE:
                    die("the source archive is larger than 1 GiB")
                h.update(b)
                f.write(b)
    return h.hexdigest()


def fetch_source(spec, pkgdir, src, work):
    if spec == "local":
        log("source: akgur/<name>/src/")
        shutil.copytree(os.path.join(pkgdir, "src"), src, symlinks=True)
        return
    if "git" in spec:
        log(f"source: git {spec['git']} @ {spec['rev']}")
        os.makedirs(src)
        run(["git", "init", "-q", src])
        run(["git", "-C", src, "remote", "add", "origin", spec["git"]])
        run(["git", "-C", src, "fetch", "-q", "--depth", "1", "origin", spec["rev"]])
        run(["git", "-C", src, "checkout", "-q", "FETCH_HEAD"])
        head = subprocess.check_output(["git", "-C", src, "rev-parse", "HEAD"], text=True).strip()
        if head != spec["rev"]:
            die(f"checked out {head}, expected {spec['rev']}")
        if os.path.exists(os.path.join(src, ".gitmodules")):
            run(["git", "-C", src, "submodule", "update", "--init", "--recursive", "--depth", "1"])
        return
    log(f"source: {spec['url']}")
    archive = os.path.join(work, "source.tar")
    digest = download(spec["url"], archive)
    if digest != spec["sha256"]:
        die(f"source sha256 mismatch: main.toml says {spec['sha256']}, got {digest}")
    ex = os.path.join(work, "extract")
    os.makedirs(ex)
    with tarfile.open(archive) as tf:
        tf.extractall(ex, filter="data")
    items = os.listdir(ex)
    if len(items) == 1 and os.path.isdir(os.path.join(ex, items[0])):
        shutil.move(os.path.join(ex, items[0]), src)
    else:
        shutil.move(ex, src)


def q(s):
    """A TOML basic string (JSON escaping is valid TOML)."""
    return json.dumps(s, ensure_ascii=True)


def write_akg_toml(dest, name, d, arch, b):
    lines = [f"name = {q(name)}", f"version = {q(d['version'])}", f"arch = {q(arch)}"]
    if d.get("description"):
        lines.append(f"description = {q(d['description'])}")
    if d.get("depends"):
        lines.append("depends = [" + ", ".join(q(x) for x in d["depends"]) + "]")
    if b.get("conffiles"):
        lines.append("conffiles = [" + ", ".join(q(x) for x in b["conffiles"]) + "]")
    with open(os.path.join(dest, "Akg.toml"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def check_dest(dest):
    top = sorted(os.listdir(dest))
    if not top:
        die("the build script installed nothing into $AKG_DEST")
    if "Akg.toml" in top:
        die("the build script must not write Akg.toml; it is generated from main.toml")
    for t in top:
        if t not in bi.TOP_DIRS:
            die(f"$AKG_DEST/{t}: not allowed at the top level (allowed: {', '.join(sorted(bi.TOP_DIRS))})")
    for root, dirs, files in os.walk(dest):
        for n in dirs + files:
            p = os.path.join(root, n)
            if os.path.islink(p) and os.readlink(p).startswith("/"):
                die(f"{os.path.relpath(p, dest)}: absolute symlink targets are not allowed")


def pack(dest, out_path):
    members = ["Akg.toml"] + [t for t in sorted(os.listdir(dest)) if t != "Akg.toml"]
    tar_cmd = [
        "tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner", "--mtime=@0",
        "-C", dest, "-cf", "-", *members,
    ]
    log("packing " + os.path.basename(out_path))
    p1 = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
    p2 = subprocess.Popen(["zstd", "-19", "-T0", "-q", "-f", "-o", out_path], stdin=p1.stdout)
    p1.stdout.close()
    rc2 = p2.wait()
    rc1 = p1.wait()
    if rc1 != 0 or rc2 != 0:
        die(f"packing failed (tar {rc1}, zstd {rc2})")


def cmd_build(a):
    name = a.package
    d, errs = bi.load_main(name)
    if d is not None:
        errs = errs + bi.validate_main(name, d) + bi.check_package_dir(name)
    if errs:
        die("; ".join(errs))
    b = d.get("build")
    if not b:
        die(f"{name} has no [build] section")
    arch = a.arch
    if arch not in b.get("arches", list(bi.BUILD_ARCHES)):
        die(f"{name} is not built for {arch}")
    if not shutil.which("zstd") or not shutil.which("tar"):
        die("tar and zstd are required")

    key = bi.build_key(name, d)
    pkgdir = os.path.join(bi.PKG_DIR, name)
    work = tempfile.mkdtemp(prefix="akgur-build-")
    src = os.path.join(work, "src")
    dest = os.path.join(work, "dest")
    os.makedirs(dest)

    fetch_source(b["source"], pkgdir, src, work)

    script = os.path.join(pkgdir, b.get("script", "build.sh"))
    env = dict(os.environ)
    env.update({
        "AKG_SRC": src, "AKG_DEST": dest, "AKG_ARCH": arch,
        "AKG_NAME": name, "AKG_VERSION": d["version"],
    })
    log(f"building {name} {d['version']} for {arch}")
    try:
        r = subprocess.run(["bash", script], cwd=src, env=env, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        die(f"the build script ran longer than {a.timeout} seconds")
    if r.returncode != 0:
        die(f"the build script failed ({r.returncode})")

    check_dest(dest)
    write_akg_toml(dest, name, d, arch, b)

    os.makedirs(a.out, exist_ok=True)
    fname = f"{name}-{d['version'].replace(':', '_')}-{arch}.akg"
    out_path = os.path.join(a.out, fname)
    pack(dest, out_path)

    result = {
        "name": name,
        "version": d["version"],
        "arch": arch,
        "file": fname,
        "sha256": bi.file_sha256(out_path),
        "size": os.path.getsize(out_path),
        "key": key,
    }
    with open(os.path.join(a.out, f"result-{name}-{arch}.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    log(f"done: {fname} ({result['size']} bytes)")
    shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("package")
    p.add_argument("--arch", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--timeout", type=int, default=5 * 3600)
    p.set_defaults(fn=cmd_build)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
