#!/usr/bin/env python3
"""akgur package builder, the akgur counterpart of TUR's build-package.sh.

Builds .akg files from akgur/<name>/main.toml right inside Termux: on the
phone, or in the termux/termux-docker container in CI.

  python scripts/akgur-build.py build NAME...    build for this device's architecture
  python scripts/akgur-build.py build @all       every package with a [build] section
  python scripts/akgur-build.py plan NAME...     print the packages that would be built (CI)
  python scripts/akgur-build.py record RESULTS.jsonl --base-url URL
                                                 write [arch] tables into main.toml (CI)

Where the sources come from ([build] in main.toml):
  source = "https://.../v{version}.tar.gz"   an archive (.tar.gz/.xz/.bz2/.zst, .zip)
  git    = "https://host/user/repo"          a git repository, ref = tag, branch or commit
  neither                                    akgur/<name>/src/, or every file next to
                                             main.toml except patches/ and triggers/

Needs Python 3.12+ and zstd (pkg install python zstd). Format: SPEC.md.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import pathlib
import platform
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.parse
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG_ROOT = ROOT / "akgur"
TERMUX_PREFIX = "/data/data/com.termux/files/usr"

ARCHES = ("aarch64", "arm", "i686", "x86_64")
TRIGGERS = ("preinst", "postinst", "prerm", "postrm")
TOP_DIRS = {"bin", "etc", "include", "lib", "libexec", "opt", "sbin", "share", "var"}
LOCAL_SKIP = {"main.toml", "patches", "triggers"}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,63}$")
TABLE_RE = re.compile(r"^\s*\[\[?\s*([A-Za-z0-9_.\-]+)\s*\]\]?\s*(#.*)?$")

MAX_SOURCE = 1024 * 1024 * 1024
MAX_ARCHIVE = 200 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_MEMBERS = 100_000
MAX_SCRIPT = 256 * 1024

# Default build commands per [build].type. They run with bash in the source
# directory; configure_args from main.toml arrive as the array AKG_ARGS.
DEFAULT_COMMANDS = {
    "autotools": """\
if [ ! -x ./configure ]; then
  if [ -x ./autogen.sh ]; then NOCONFIGURE=1 ./autogen.sh; else autoreconf -fi; fi
fi
./configure --prefix="$PREFIX" "${AKG_ARGS[@]}"
make -j"$AKG_JOBS"
make install DESTDIR="$AKG_DESTDIR"
""",
    "make": """\
make -j"$AKG_JOBS" PREFIX="$PREFIX" "${AKG_ARGS[@]}"
make install DESTDIR="$AKG_DESTDIR" PREFIX="$PREFIX" "${AKG_ARGS[@]}"
""",
    "cmake": """\
cmake -S . -B akg-build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" "${AKG_ARGS[@]}"
cmake --build akg-build -j "$AKG_JOBS"
DESTDIR="$AKG_DESTDIR" cmake --install akg-build
""",
    "meson": """\
meson setup akg-build --prefix="$PREFIX" --buildtype=release "${AKG_ARGS[@]}"
meson compile -C akg-build -j "$AKG_JOBS"
DESTDIR="$AKG_DESTDIR" meson install -C akg-build
""",
    "rust": """\
lock=()
if [ -f Cargo.lock ]; then lock=(--locked); fi
cargo install --path . --root "$AKG_PKGDIR" --jobs "$AKG_JOBS" "${lock[@]}" "${AKG_ARGS[@]}"
rm -f "$AKG_PKGDIR/.crates.toml" "$AKG_PKGDIR/.crates2.json"
""",
    "go": """\
mkdir -p "$AKG_PKGDIR/bin"
go build -trimpath -ldflags="-s -w" -o "$AKG_PKGDIR/bin/" "${AKG_ARGS[@]:-.}"
""",
    "python": """\
python -m pip install . --no-deps --no-warn-script-location --root "$AKG_DESTDIR" --prefix "$PREFIX" "${AKG_ARGS[@]}"
""",
    "custom": "",
}

# Termux packages a build type needs (installed with --install-deps).
TYPE_DEPS = {
    "autotools": ["autoconf", "automake", "libtool"],
    "make": [],
    "cmake": ["cmake"],
    "meson": ["ninja", "python-pip"],
    "rust": ["rust"],
    "go": ["golang"],
    "python": ["python-pip"],
    "custom": [],
}


class BuildError(Exception):
    pass


def log(msg):
    print(f"[akgur] {msg}", file=sys.stderr, flush=True)


def q(value):
    return json.dumps(value, ensure_ascii=False)


def toml_list(values):
    return "[" + ", ".join(q(v) for v in values) + "]"


def safe(text):
    return re.sub(r"[^A-Za-z0-9._+-]", "_", text)


def subst(text, name, version):
    return text.replace("{name}", name).replace("{version}", version)


def is_inside(path, base):
    return path == base or base in path.parents


def as_script(value, what):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return "\n".join(value)
    raise BuildError(f"[build].{what} must be a string or an array of strings")


def run(cmd, cwd=None, env=None, stdout=None):
    shown = cmd if isinstance(cmd, str) else shlex.join(str(c) for c in cmd)
    log(f"$ {shown}")
    result = subprocess.run(cmd, cwd=cwd, env=env, stdout=stdout)
    if result.returncode != 0:
        raise BuildError(f"command failed with exit code {result.returncode}: {shown}")


def host_arch():
    try:
        out = subprocess.run(["dpkg", "--print-architecture"], capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip() in ARCHES:
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    machine = platform.machine().lower()
    return {
        "aarch64": "aarch64", "arm64": "aarch64",
        "armv7l": "arm", "armv8l": "arm", "arm": "arm",
        "i686": "i686", "i386": "i686", "x86": "i686",
        "x86_64": "x86_64", "amd64": "x86_64",
    }.get(machine, machine)


# ------------------------------------------------------------------ recipes


def list_packages():
    if not PKG_ROOT.is_dir():
        return []
    return sorted(p.name for p in PKG_ROOT.iterdir() if (p / "main.toml").is_file())


def expand(names):
    out = []
    for name in names:
        for item in (list_packages() if name == "@all" else [name]):
            if item not in out:
                out.append(item)
    return out


def load_recipe(name):
    pkgdir = PKG_ROOT / name
    path = pkgdir / "main.toml"
    if not NAME_RE.match(name) or not path.is_file():
        raise BuildError(f"akgur/{name}/main.toml not found")
    try:
        data = tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise BuildError(f"akgur/{name}/main.toml: {exc}") from exc
    if data.get("name") != name:
        raise BuildError(f"akgur/{name}/main.toml: name must be '{name}'")
    if not isinstance(data.get("version"), str) or not data["version"]:
        raise BuildError(f"akgur/{name}/main.toml: version is missing")
    return pkgdir, data


def table_ready(data, arch):
    """An [arch] table means a ready .akg: written by hand (no version key)
    or by CI for the current version."""
    table = data.get(arch)
    if not isinstance(table, dict):
        return False
    return table.get("version", data["version"]) == data["version"]


def decide(name, data, arch, skip_noarch, force):
    """Returns the architecture to build this package for, or None."""
    build = data.get("build")
    if not isinstance(build, dict):
        log(f"{name}: no [build] section, prebuilt only - skipped")
        return None
    arches = build.get("arches", list(ARCHES))
    if arches == ["all"]:
        if skip_noarch:
            log(f"{name}: arch-independent, built by the x86_64 job - skipped here")
            return None
        target = "all"
    elif arch in arches:
        target = arch
    else:
        log(f"{name}: not built for {arch} ([build].arches = {arches})")
        return None
    if not force and table_ready(data, target):
        log(f"{name}: main.toml already lists a ready [{target}] .akg for {data['version']} - skipped (--force rebuilds)")
        return None
    return target


# ------------------------------------------------------------------ dependencies


def dep_name(spec):
    first = spec.split("|")[0].strip()
    return re.split(r"[\s(]", first, maxsplit=1)[0]


def apt_known(package):
    out = subprocess.run(["apt-cache", "show", package], capture_output=True, text=True)
    return out.returncode == 0 and "Package:" in out.stdout


def apt_install(packages):
    packages = sorted({p for p in packages if p})
    if packages:
        run(["apt-get", "-y", "-o", "Dpkg::Options::=--force-confnew", "install", *packages])


def install_deps(kind, build, data):
    apt_install(TYPE_DEPS[kind] + list(build.get("build_depends", [])))
    runtime = []
    for spec in data.get("depends", []):
        pkg = dep_name(spec)
        if apt_known(pkg):
            runtime.append(pkg)
        else:
            log(f"note: dependency '{pkg}' is not in the Termux repositories, not installed for the build")
    apt_install(runtime)
    if kind == "meson" and not shutil.which("meson"):
        run([sys.executable, "-m", "pip", "install", "meson"])


# ------------------------------------------------------------------ sources


def download(url, dest):
    if urllib.parse.urlparse(url).scheme != "https":
        raise BuildError(f"only https:// sources are allowed: {url}")
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "akgur-build"})
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as out:
            if urllib.parse.urlparse(resp.geturl()).scheme != "https":
                raise BuildError(f"source redirected away from https: {resp.geturl()}")
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_SOURCE:
                    raise BuildError("source archive is larger than 1 GiB")
                digest.update(chunk)
                out.write(chunk)
    except OSError as exc:
        raise BuildError(f"download failed: {exc}") from exc
    log(f"downloaded {size} bytes, sha256 {digest.hexdigest()}")
    return digest.hexdigest()


def extract(archive, dest, url):
    dest.mkdir(parents=True)
    base = dest.resolve()
    path = urllib.parse.urlparse(url).path.lower()
    if path.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if not is_inside((base / info.filename).resolve(), base):
                    raise BuildError(f"unsafe path in the source archive: {info.filename}")
            zf.extractall(base)
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o777
                if mode and not info.is_dir():
                    os.chmod(base / info.filename, mode)
    else:
        if path.endswith((".tar.zst", ".tzst")):
            plain = archive.with_name("source.tar")
            with open(plain, "wb") as out:
                run(["zstd", "-d", "-c", str(archive)], stdout=out)
            archive = plain
        try:
            with tarfile.open(archive, "r:*") as tf:
                tf.extractall(base, filter="data")
        except tarfile.TarError as exc:
            raise BuildError(f"cannot unpack the source archive: {exc}") from exc
    entries = list(base.iterdir())
    if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink():
        return entries[0]
    return base


def git_clone(url, ref, dest):
    if not url.startswith("https://"):
        raise BuildError(f"[build].git must be an https:// URL: {url}")
    cmd = ["git", "clone", "--depth", "1", "--recurse-submodules", "--shallow-submodules"]
    if ref:
        cmd += ["--branch", ref]
    log("$ " + shlex.join(cmd + [url, str(dest)]))
    if subprocess.run(cmd + [url, str(dest)]).returncode == 0:
        return
    if not ref:
        raise BuildError(f"git clone failed: {url}")
    # ref is probably a commit hash: full clone, then checkout
    shutil.rmtree(dest, ignore_errors=True)
    run(["git", "clone", url, str(dest)])
    run(["git", "-C", str(dest), "checkout", ref])
    run(["git", "-C", str(dest), "submodule", "update", "--init", "--recursive"])


def copy_local(pkgdir, dest):
    src = pkgdir / "src"
    if src.is_dir():
        log(f"sources: akgur/{pkgdir.name}/src/")
        shutil.copytree(src, dest, symlinks=True)
        return dest
    dest.mkdir()
    found = False
    for item in sorted(pkgdir.iterdir()):
        if item.name in LOCAL_SKIP:
            continue
        found = True
        if item.is_dir() and not item.is_symlink():
            shutil.copytree(item, dest / item.name, symlinks=True)
        else:
            shutil.copy2(item, dest / item.name, follow_symlinks=False)
    if not found:
        raise BuildError("no sources: set [build].source or [build].git, or put the sources next to main.toml")
    log(f"sources: files next to akgur/{pkgdir.name}/main.toml")
    return dest


def fetch_sources(pkgdir, build, work, name, version):
    dest = work / "src"
    if "source" in build:
        url = subst(build["source"], name, version)
        archive = work / "source.download"
        digest = download(url, archive)
        want = build.get("sha256")
        if want and digest != want.lower():
            raise BuildError(f"source sha256 mismatch: main.toml says {want}, the download is {digest}")
        if not want:
            log("warning: [build].sha256 is not set, the source archive is not pinned")
        return extract(archive, dest, url)
    if "git" in build:
        ref = subst(build["ref"], name, version) if "ref" in build else None
        git_clone(subst(build["git"], name, version), ref, dest)
        return dest
    return copy_local(pkgdir, dest)


def apply_patches(pkgdir, srcdir):
    pdir = pkgdir / "patches"
    if not pdir.is_dir():
        return
    for patch in sorted(list(pdir.glob("*.patch")) + list(pdir.glob("*.diff"))):
        run(["patch", "-p1", "--forward", "--batch", "-i", str(patch)], cwd=srcdir)


def collect_triggers(pkgdir):
    scripts = {}
    tdir = pkgdir / "triggers"
    if not tdir.is_dir():
        return scripts
    for path in sorted(tdir.iterdir()):
        ext = path.suffix[1:]
        if not path.is_file() or ext not in TRIGGERS:
            raise BuildError(f"triggers/{path.name}: must be a file named <anything>.{{{','.join(TRIGGERS)}}}")
        body = path.read_bytes()
        if len(body) > MAX_SCRIPT:
            raise BuildError(f"triggers/{path.name}: larger than 256 KiB")
        scripts[path.name] = body
    return scripts


# ------------------------------------------------------------------ staging


def check_outside(destdir, pkgroot):
    outside = []
    for dirpath, dirnames, filenames in os.walk(destdir):
        current = pathlib.Path(dirpath)
        if current == pkgroot:
            dirnames[:] = []
            continue
        for entry in dirnames + filenames:
            path = current / entry
            if path == pkgroot or path in pkgroot.parents:
                continue
            outside.append("/" + path.relative_to(destdir).as_posix())
        dirnames[:] = [d for d in dirnames if (current / d) == pkgroot or (current / d) in pkgroot.parents]
    if outside:
        raise BuildError("files were installed outside $PREFIX: " + ", ".join(outside[:10]))


def strip_elf(root):
    tool = shutil.which("llvm-strip") or shutil.which("strip")
    if not tool:
        log("note: no strip tool found, binaries are packed as they are")
        return
    for dirpath, _, filenames in os.walk(root):
        for fname in filenames:
            path = pathlib.Path(dirpath) / fname
            if path.is_symlink() or path.suffix in (".o", ".a", ".ko"):
                continue
            try:
                with open(path, "rb") as f:
                    if f.read(4) != b"\x7fELF":
                        continue
            except OSError:
                continue
            mode = path.stat().st_mode
            os.chmod(path, mode | stat.S_IWUSR)
            subprocess.run([tool, "--strip-unneeded", str(path)], capture_output=True)
            os.chmod(path, mode)


def finalize(destdir, pkgroot, strip_binaries):
    check_outside(destdir, pkgroot)
    info_dir = pkgroot / "share" / "info" / "dir"
    if info_dir.is_file() or info_dir.is_symlink():
        info_dir.unlink()
    for la in list(pkgroot.glob("lib/**/*.la")):
        la.unlink()
    if not any(pkgroot.iterdir()):
        raise BuildError("nothing was installed: put the files into $AKG_PKGDIR (= $AKG_DESTDIR$PREFIX)")
    bad = sorted(p.name for p in pkgroot.iterdir() if p.name not in TOP_DIRS)
    if bad:
        raise BuildError(f"not allowed in $PREFIX: {', '.join(bad)} (allowed: {', '.join(sorted(TOP_DIRS))})")
    if strip_binaries:
        strip_elf(pkgroot)


def walk_sorted(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        current = pathlib.Path(dirpath)
        for entry in dirnames:
            yield current / entry
        for entry in filenames:
            yield current / entry


def fix_symlink(rel, target, prefix):
    if target.startswith("/"):
        if target == prefix or target.startswith(prefix + "/"):
            target = posixpath.relpath(target, posixpath.dirname(prefix + "/" + rel))
        else:
            raise BuildError(f"{rel}: absolute symlink outside $PREFIX: {target}")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
    if resolved == ".." or resolved.startswith("../"):
        raise BuildError(f"{rel}: symlink points outside the package: {target}")
    return target


def write_archive(tar_path, akg_toml, pkgroot, prefix, scripts):
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    totals = {"members": 0, "unpacked": 0}

    def info(name, kind, mode, size=0, link=""):
        ti = tarfile.TarInfo(name)
        ti.type = kind
        ti.mode = mode
        ti.size = size
        ti.linkname = link
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        ti.mtime = mtime
        return ti

    def count(size):
        totals["members"] += 1
        totals["unpacked"] += size
        if totals["members"] > MAX_MEMBERS:
            raise BuildError(f"more than {MAX_MEMBERS} entries in the package")
        if totals["unpacked"] > MAX_UNPACKED:
            raise BuildError("package is larger than 1 GiB unpacked")

    with tarfile.open(tar_path, "w", format=tarfile.GNU_FORMAT) as tf:
        data = akg_toml.encode("utf-8")
        tf.addfile(info("Akg.toml", tarfile.REGTYPE, 0o644, len(data)), io.BytesIO(data))
        count(len(data))
        for path in walk_sorted(pkgroot):
            rel = path.relative_to(pkgroot).as_posix()
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                target = fix_symlink(rel, os.readlink(path), prefix)
                tf.addfile(info(rel, tarfile.SYMTYPE, 0o777, link=target))
                count(0)
            elif stat.S_ISDIR(st.st_mode):
                tf.addfile(info(rel, tarfile.DIRTYPE, 0o755))
                count(0)
            elif stat.S_ISREG(st.st_mode):
                mode = 0o755 if st.st_mode & 0o111 else 0o644
                with open(path, "rb") as f:
                    tf.addfile(info(rel, tarfile.REGTYPE, mode, st.st_size), f)
                count(st.st_size)
            else:
                raise BuildError(f"{rel}: only regular files, directories and symlinks can be packed")
        if scripts:
            tf.addfile(info("scripts", tarfile.DIRTYPE, 0o755))
            count(0)
            for fname, body in sorted(scripts.items()):
                tf.addfile(info(f"scripts/{fname}", tarfile.REGTYPE, 0o755, len(body)), io.BytesIO(body))
                count(len(body))
    return totals["members"], totals["unpacked"]


def compress(src, dst):
    exe = shutil.which("zstd")
    if exe:
        run([exe, "-19", "-T0", "-q", "-f", str(src), "-o", str(dst)])
        return
    try:
        from compression import zstd as czstd  # Python 3.14+
        with open(src, "rb") as inp, czstd.open(dst, "wb", level=19) as out:
            shutil.copyfileobj(inp, out, 1 << 20)
        return
    except ImportError:
        pass
    try:
        import zstandard
        with open(src, "rb") as inp, open(dst, "wb") as out:
            zstandard.ZstdCompressor(level=19, threads=-1).copy_stream(inp, out)
        return
    except ImportError:
        raise BuildError("zstd is missing: pkg install zstd") from None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ------------------------------------------------------------------ build


def build_one(pkgdir, data, target, a, out_dir):
    name, version = data["name"], data["version"]
    build = data["build"]
    kind = build.get("type", "custom")
    if kind not in DEFAULT_COMMANDS:
        raise BuildError(f"unknown [build].type '{kind}': use {', '.join(DEFAULT_COMMANDS)}")
    commands = as_script(build.get("commands"), "commands") or DEFAULT_COMMANDS[kind]
    if not commands.strip():
        raise BuildError('type = "custom" needs [build].commands')
    prefix = (os.environ.get("PREFIX") or TERMUX_PREFIX).rstrip("/")

    if a.install_deps:
        install_deps(kind, build, data)

    work = pathlib.Path(tempfile.mkdtemp(prefix=f"akgur-{name}-", dir=os.environ.get("TMPDIR") or None))
    try:
        srcdir = fetch_sources(pkgdir, build, work, name, version)
        apply_patches(pkgdir, srcdir)
        destdir = work / "destdir"
        pkgroot = destdir / prefix.lstrip("/")
        pkgroot.mkdir(parents=True)

        env = os.environ.copy()
        env.update({
            "PREFIX": prefix,
            "AKG_NAME": name,
            "AKG_VERSION": version,
            "AKG_ARCH": target,
            "AKG_SRCDIR": str(srcdir),
            "AKG_PKGFILES": str(pkgdir),
            "AKG_DESTDIR": str(destdir),
            "AKG_PKGDIR": str(pkgroot),
            "AKG_JOBS": str(os.cpu_count() or 1),
        })
        for key, value in build.get("env", {}).items():
            env[str(key)] = subst(str(value), name, version)
        args = [subst(str(x), name, version) for x in build.get("configure_args", [])]
        header = "AKG_ARGS=(" + " ".join(shlex.quote(x) for x in args) + ")\nset -euo pipefail\nset -x\n"

        phases = (
            ("prepare", as_script(build.get("prepare"), "prepare")),
            ("build", commands),
            ("post_install", as_script(build.get("post_install"), "post_install")),
        )
        for label, script in phases:
            if script.strip():
                log(f"--- {name}: {label}")
                run(["bash", "-c", header + script], cwd=srcdir, env=env)

        finalize(destdir, pkgroot, build.get("strip", True))

        conffiles = list(build.get("conffiles", []))
        for conf in conffiles:
            if not (pkgroot / conf).is_file():
                raise BuildError(f"conffile {conf} is not in the package")
        scripts = collect_triggers(pkgdir)
        akg_toml = "\n".join([
            f"name        = {q(name)}",
            f"version     = {q(version)}",
            f"arch        = {q(target)}",
            f"description = {q(data.get('description', ''))}",
            f"depends     = {toml_list(data.get('depends', []))}",
            f"conffiles   = {toml_list(conffiles)}",
        ]) + "\n"
        tomllib.loads(akg_toml)

        out_dir.mkdir(parents=True, exist_ok=True)
        file_name = f"{name}-{safe(version)}-{target}.akg"
        out_file = out_dir / file_name
        tar_path = work / "package.tar"
        members, unpacked = write_archive(tar_path, akg_toml, pkgroot, prefix, scripts)
        compress(tar_path, out_file)
        size = out_file.stat().st_size
        if size > MAX_ARCHIVE:
            out_file.unlink()
            raise BuildError(f"{file_name} is {size} bytes, the limit is 200 MiB")
        digest = sha256_file(out_file)
        result = {
            "name": name, "version": version, "arch": target,
            "file": file_name, "tag": f"{name}-{safe(version)}",
            "sha256": digest, "size": size,
        }
        with open(out_dir / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(result) + "\n")
        log(f"{name}: {out_file} ({size} bytes, {members} entries, {unpacked} bytes unpacked, {len(scripts)} scripts)")
        log(f"{name}: sha256 {digest}")
        return result
    finally:
        if a.keep_work:
            log(f"work directory kept: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ commands


def cmd_build(a):
    arch = a.arch or host_arch()
    if arch not in ARCHES:
        raise BuildError(f"unknown architecture '{arch}', pass --arch")
    out_dir = pathlib.Path(a.out).resolve()
    built, failed = [], []
    for name in expand(a.names):
        log(f"==> {name} ({arch})")
        try:
            pkgdir, data = load_recipe(name)
            target = decide(name, data, arch, a.skip_noarch, a.force)
            if target is None:
                continue
            build_one(pkgdir, data, target, a, out_dir)
            built.append(name)
        except (BuildError, OSError, ValueError) as exc:
            log(f"error: {name}: {exc}")
            failed.append(name)
    log(f"built: {' '.join(built) or '-'}")
    if failed:
        log(f"failed: {' '.join(failed)}")
        return 1
    return 0


def cmd_plan(a):
    arch = a.arch or host_arch()
    todo, bad = [], False
    for name in expand(a.names):
        try:
            _, data = load_recipe(name)
        except BuildError as exc:
            log(f"error: {exc}")
            bad = True
            continue
        if decide(name, data, arch, a.skip_noarch, a.force):
            todo.append(name)
    print(" ".join(todo))
    return 1 if bad else 0


def remove_table(text, table):
    kept, skipping = [], False
    for line in text.splitlines(keepends=True):
        m = TABLE_RE.match(line)
        if m:
            skipping = m.group(1) == table
        if not skipping:
            kept.append(line)
    return "".join(kept)


def cmd_record(a):
    rows = {}
    with open(a.results, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                rows[(r["name"], r["arch"])] = r
    base = a.base_url.rstrip("/")
    by_pkg = {}
    for key in sorted(rows):
        by_pkg.setdefault(key[0], []).append(rows[key])
    for name, items in by_pkg.items():
        path = PKG_ROOT / name / "main.toml"
        if not path.is_file():
            log(f"{name}: removed meanwhile - skipped")
            continue
        text = path.read_text("utf-8")
        version = tomllib.loads(text).get("version")
        for r in items:
            if r["version"] != version:
                log(f"{name}: built {r['version']}, main.toml now has {version} - skipped")
                continue
            arch = r["arch"]
            for table in (list(ARCHES) if arch == "all" else ["all"]) + [arch]:
                text = remove_table(text, table)
            url = f"{base}/{r['tag']}/{r['file']}"
            text = text.rstrip() + "\n\n" + "\n".join([
                f"[{arch}]",
                f"url     = {q(url)}",
                f"sha256  = {q(r['sha256'])}",
                f"size    = {r['size']}",
                f"version = {q(r['version'])}",
            ]) + "\n"
            log(f"{name}: [{arch}] -> {url}")
        tomllib.loads(text)
        path.write_text(text, encoding="utf-8")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("build", "plan"):
        p = sub.add_parser(cmd)
        p.add_argument("names", nargs="+", help="package names, or @all")
        p.add_argument("--arch", choices=ARCHES, help="default: this device")
        p.add_argument("--skip-noarch", action="store_true", help='skip packages with arches = ["all"]')
        p.add_argument("--force", action="store_true", help="rebuild even if main.toml lists a ready .akg")
        if cmd == "build":
            p.add_argument("--out", default=str(ROOT / "output"), help="output directory (default: output/)")
            p.add_argument("--install-deps", action="store_true", help="apt-get install the build dependencies first")
            p.add_argument("--keep-work", action="store_true", help="keep the temporary build directory")
    p = sub.add_parser("record")
    p.add_argument("results", help="results.jsonl written by build")
    p.add_argument("--base-url", required=True, help="https://github.com/<owner>/<repo>/releases/download")
    a = ap.parse_args()
    handler = {"build": cmd_build, "plan": cmd_plan, "record": cmd_record}[a.cmd]
    try:
        sys.exit(handler(a))
    except BuildError as exc:
        log(f"error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
