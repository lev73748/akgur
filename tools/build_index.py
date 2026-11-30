#!/usr/bin/env python3
"""akgur: validation, build planning, publishing and index builder (see SPEC.md).

Subcommands:
  index [--built built.json] [--out index.json]
                        build index.json from akgur/*/main.toml and the build results
  check [names...]      validate packages; --download also fetches every .akg,
                        checks size and sha256 and inspects the archive
  check-pr              checks for a pull request (used by CI)
  plan                  which (package, architecture) pairs must be built (used by CI)
  publish               upload built .akg files to a GitHub release (used by CI)
  merge                 put the publish results into built.json (used by CI)

Needs Python 3.11+. The archive inspection needs the 'zstandard' module.
"""
import argparse
import glob
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(ROOT, "akgur")

ARCHES = ("aarch64", "arm", "x86_64", "i686", "all")
BUILD_ARCHES = ("aarch64", "arm", "x86_64", "i686")
TRIGGERS = ("preinst", "postinst", "prerm", "postrm")
TOP_DIRS = {"bin", "etc", "include", "lib", "libexec", "opt", "sbin", "share", "var", "scripts"}
MAIN_KEYS = {
    "name", "version", "description", "homepage", "license", "maintainer", "depends", "yanked",
    "build", *ARCHES,
}
BUILD_KEYS = {"source", "script", "arches", "conffiles"}
AKG_KEYS = {"name", "version", "arch", "description", "depends", "conffiles", "triggers"}

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,63}$")
VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+~:\-]*$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
REV_RE = re.compile(r"^[0-9a-f]{40}$")
# any https host; no credentials, no spaces or control characters
URL_RE = re.compile(r"^https://[A-Za-z0-9][A-Za-z0-9.\-]*(:[0-9]{1,5})?/[^\s\x00-\x1f\x7f]*$")
FILE_RE = re.compile(r"^[A-Za-z0-9._+\-/]+$")
ASSET_RE = re.compile(r"^[A-Za-z0-9._+\-]+\.akg$")
MAINT_RE = re.compile(r"^@[A-Za-z0-9\-]+$")

MAX_ARCHIVE = 200 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_MEMBERS = 100_000
MAX_SCRIPT = 256 * 1024
MAX_SRC = 1024 * 1024  # all files of akgur/<name>/src/
SHOW_LINES = 300

OWNERS = {o.strip().lower() for o in os.environ.get("AKGUR_OWNERS", "lev73748").split(",") if o.strip()}


def report(msg, path=None):
    if os.environ.get("GITHUB_ACTIONS"):
        loc = f" file={path}" if path else ""
        print(f"::error{loc}::{msg}")
    else:
        print(f"error: {path + ': ' if path else ''}{msg}", file=sys.stderr)


def list_packages():
    if not os.path.isdir(PKG_DIR):
        return []
    return sorted(d for d in os.listdir(PKG_DIR) if os.path.isdir(os.path.join(PKG_DIR, d)))


def main_path(name):
    return os.path.join(PKG_DIR, name, "main.toml")


def parse_toml(data, what):
    try:
        return tomllib.loads(data.decode("utf-8")), None
    except Exception as e:  # noqa: BLE001
        return None, f"{what}: invalid TOML: {e}"


def load_main(name):
    p = main_path(name)
    if not os.path.isfile(p):
        return None, [f"akgur/{name}/main.toml is missing"]
    with open(p, "rb") as f:
        d, err = parse_toml(f.read(), f"akgur/{name}/main.toml")
    return d, ([err] if err else [])


def is_str(v):
    return isinstance(v, str)


def safe_rel(p):
    return is_str(p) and bool(p) and bool(FILE_RE.match(p)) and not p.startswith("/") and ".." not in p.split("/")


def file_sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------ validation


def validate_build(name, b):
    if not isinstance(b, dict):
        return ["build must be a table"]
    errs = []
    pkgdir = os.path.join(PKG_DIR, name)
    for k in b:
        if k not in BUILD_KEYS:
            errs.append(f"[build] unknown key '{k}'")
    src = b.get("source")
    if src == "local":
        if not os.path.isdir(os.path.join(pkgdir, "src")):
            errs.append('[build] source = "local" needs the directory akgur/<name>/src/')
    elif isinstance(src, dict):
        keys = set(src)
        if keys == {"git", "rev"}:
            if not is_str(src["git"]) or not URL_RE.match(src["git"]):
                errs.append("[build] source.git must be an https:// repository URL")
            if not is_str(src["rev"]) or not REV_RE.match(src["rev"]):
                errs.append("[build] source.rev must be a full 40-character commit hash")
        elif keys == {"url", "sha256"}:
            if not is_str(src["url"]) or not URL_RE.match(src["url"]):
                errs.append("[build] source.url must be an https:// link")
            if not is_str(src["sha256"]) or not SHA_RE.match(src["sha256"]):
                errs.append("[build] source.sha256 must be 64 lowercase hex characters")
        else:
            errs.append("[build] source must have exactly {git, rev} or {url, sha256}")
    else:
        errs.append('[build] source must be "local", {git, rev} or {url, sha256}')

    script = b.get("script", "build.sh")
    if not safe_rel(script):
        errs.append("[build] script must be a relative path inside the package directory")
    elif not os.path.isfile(os.path.join(pkgdir, script)):
        errs.append(f"[build] script '{script}' is missing in akgur/{name}/")

    arches = b.get("arches", list(BUILD_ARCHES))
    if not isinstance(arches, list) or not arches or not all(is_str(x) for x in arches):
        errs.append("[build] arches must be a non-empty list")
    elif arches == ["all"]:
        pass
    elif not all(x in BUILD_ARCHES for x in arches) or len(set(arches)) != len(arches):
        errs.append(f"[build] arches must be a subset of {', '.join(BUILD_ARCHES)} (or exactly [\"all\"])")

    cf = b.get("conffiles", [])
    if not isinstance(cf, list) or not all(safe_rel(x) for x in cf):
        errs.append("[build] conffiles must be relative paths")
    return errs


def validate_main(name, d):
    errs = []
    if not NAME_RE.match(name):
        errs.append(f"directory name '{name}' is not a valid package name")
    for k in d:
        if k not in MAIN_KEYS:
            errs.append(f"unknown key '{k}'")
    if d.get("name") != name:
        errs.append(f"name must be '{name}' (the directory name)")
    v = d.get("version")
    if not is_str(v) or not VERSION_RE.match(v):
        errs.append("version is missing or malformed")
    desc = d.get("description")
    if not is_str(desc) or not (1 <= len(desc) <= 200) or "\n" in desc:
        errs.append("description must be one line, 1 to 200 characters")
    mt = d.get("maintainer")
    if not is_str(mt) or not MAINT_RE.match(mt):
        errs.append("maintainer must look like @github-login")
    hp = d.get("homepage")
    if hp is not None and (not is_str(hp) or not hp.startswith("https://")):
        errs.append("homepage must be an https:// link")
    lic = d.get("license")
    if lic is not None and (not is_str(lic) or not lic or len(lic) > 64):
        errs.append("license must be a short string")
    dep = d.get("depends")
    if dep is not None and (not isinstance(dep, list) or not all(is_str(x) and x.strip() for x in dep)):
        errs.append("depends must be a list of non-empty strings")
    ya = d.get("yanked")
    if ya is not None and not isinstance(ya, bool):
        errs.append("yanked must be true or false")

    arches = [a for a in ARCHES if a in d]
    has_build = "build" in d
    if not arches and not has_build:
        errs.append("no architecture table (for example [aarch64]) and no [build] section")
    if "all" in arches and len(arches) > 1:
        errs.append("[all] cannot be combined with other architectures")
    for a in arches:
        t = d[a]
        if not isinstance(t, dict):
            errs.append(f"[{a}] must be a table")
            continue
        for k in t:
            if k not in ("url", "sha256", "size"):
                errs.append(f"[{a}] unknown key '{k}'")
        if not is_str(t.get("url")) or not URL_RE.match(t["url"]):
            errs.append(f"[{a}] url must be an https:// link")
        if not is_str(t.get("sha256")) or not SHA_RE.match(t["sha256"]):
            errs.append(f"[{a}] sha256 must be 64 lowercase hex characters")
        sz = t.get("size")
        if not isinstance(sz, int) or isinstance(sz, bool) or not (0 < sz <= MAX_ARCHIVE):
            errs.append(f"[{a}] size must be an integer from 1 to {MAX_ARCHIVE}")
    if has_build:
        errs.extend(validate_build(name, d["build"]))
    return errs


def is_binary(path):
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(8192)
    except OSError:
        return True


def check_package_dir(name):
    """Files of one package directory: text only, no links, size limits."""
    errs = []
    pkgdir = os.path.join(PKG_DIR, name)
    src_total = 0
    for root, dirs, files in os.walk(pkgdir):
        for dname in dirs:
            if os.path.islink(os.path.join(root, dname)):
                errs.append(f"{os.path.relpath(os.path.join(root, dname), pkgdir)}: symbolic links are not allowed")
        for fname in files:
            p = os.path.join(root, fname)
            rel = os.path.relpath(p, pkgdir).replace(os.sep, "/")
            if os.path.islink(p):
                errs.append(f"{rel}: symbolic links are not allowed")
                continue
            if not FILE_RE.match(rel):
                errs.append(f"{rel}: file names may only use letters, digits and . _ + - /")
            if is_binary(p):
                errs.append(f"{rel}: binary files are not allowed")
            size = os.path.getsize(p)
            if rel.startswith("src/"):
                src_total += size
            elif size > MAX_SCRIPT:
                errs.append(f"{rel}: larger than 256 KiB")
    if src_total > MAX_SRC:
        errs.append(f"src/ is larger than {MAX_SRC} bytes ({src_total}); use source.git or source.url instead")
    return errs


def build_key(name, d):
    """Hash of everything that goes into a build: version, depends, [build] and all files of
    the package directory except main.toml. A new key means the package must be rebuilt."""
    h = hashlib.sha256()
    meta = {
        "name": name,
        "version": d.get("version"),
        "depends": d.get("depends", []),
        "build": d.get("build"),
    }
    h.update(json.dumps(meta, sort_keys=True, separators=(",", ":")).encode())
    pkgdir = os.path.join(PKG_DIR, name)
    for root, dirs, files in os.walk(pkgdir):
        dirs.sort()
        for fname in sorted(files):
            p = os.path.join(root, fname)
            rel = os.path.relpath(p, pkgdir).replace(os.sep, "/")
            if rel == "main.toml":
                continue
            h.update(b"\0" + rel.encode() + b"\0")
            h.update(file_sha256(p).encode())
    return h.hexdigest()


# ------------------------------------------------------------------ downloads


def fetch(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "akgur-ci"})
    h = hashlib.sha256()
    n = 0
    with urllib.request.urlopen(req, timeout=120) as r:
        if urlparse(r.geturl()).scheme != "https":
            raise ValueError("redirected to a link that is not https")
        with open(dest, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                n += len(b)
                if n > MAX_ARCHIVE:
                    raise ValueError("file is larger than the 200 MiB limit")
                h.update(b)
                f.write(b)
    return h.hexdigest(), n


def inspect_akg(path, name, version, arch, depends):
    """Returns (errors, scripts_by_label)."""
    import zstandard  # imported here so that the 'index' command needs no extra module

    errs = []
    shown = {}
    meta = None
    total = 0
    count = 0
    try:
        with open(path, "rb") as f:
            zr = zstandard.ZstdDecompressor().stream_reader(f)
            tf = tarfile.open(fileobj=zr, mode="r|")
            for m in tf:
                count += 1
                if count > MAX_MEMBERS:
                    errs.append("too many entries in the archive")
                    break
                raw = m.name
                if raw in ("", ".", "./"):
                    continue
                if raw.startswith("/") or ".." in raw.split("/"):
                    errs.append(f"unsafe path in archive: {raw!r}")
                    continue
                p = posixpath.normpath(raw)
                if m.islnk():
                    errs.append(f"{p}: hard links are not allowed")
                    continue
                if m.isdev() or m.isfifo():
                    errs.append(f"{p}: device files and FIFOs are not allowed")
                    continue
                if m.mode & 0o6000:
                    errs.append(f"{p}: setuid/setgid bits are not allowed")
                if m.issym():
                    tgt = m.linkname
                    if tgt.startswith("/"):
                        errs.append(f"{p}: absolute symlink target {tgt!r}")
                    else:
                        res = posixpath.normpath(posixpath.join(posixpath.dirname(p), tgt))
                        if res == ".." or res.startswith("../"):
                            errs.append(f"{p}: symlink escapes the archive ({tgt!r})")
                    continue
                if p == "Akg.toml":
                    if not m.isreg() or m.size > 65536:
                        errs.append("Akg.toml must be a regular file under 64 KiB")
                    else:
                        meta = tf.extractfile(m).read()
                    continue
                top = p.split("/")[0]
                if "/" not in p and not m.isdir():
                    errs.append(f"unexpected file at the archive root: {p}")
                    continue
                if top not in TOP_DIRS:
                    errs.append(f"{p}: top-level directory '{top}' is not allowed")
                    continue
                if not (m.isreg() or m.isdir()):
                    errs.append(f"{p}: unsupported entry type")
                    continue
                total += m.size
                if total > MAX_UNPACKED:
                    errs.append("unpacked size is above 1 GiB")
                    break
                if top == "scripts" and not m.isdir():
                    ext = p.rsplit(".", 1)[-1] if "." in p else ""
                    if p.count("/") != 1 or ext not in TRIGGERS:
                        errs.append(f"{p}: scripts/ may only hold files named <anything>.{{{','.join(TRIGGERS)}}}")
                    elif m.size > MAX_SCRIPT:
                        errs.append(f"{p}: script is larger than 256 KiB")
                    else:
                        shown[p] = tf.extractfile(m).read().decode("utf-8", "replace")
    except (zstandard.ZstdError, tarfile.TarError, OSError, EOFError) as e:
        errs.append(f"cannot read the archive (tar + zstd expected): {e}")
        return errs, shown

    if meta is None:
        errs.append("Akg.toml is missing at the archive root")
        return errs, shown
    d, err = parse_toml(meta, "Akg.toml")
    if err:
        errs.append(err)
        return errs, shown
    for k in d:
        if k not in AKG_KEYS:
            errs.append(f"Akg.toml: unknown key '{k}'")
    if d.get("name") != name:
        errs.append(f"Akg.toml: name must be '{name}'")
    if d.get("version") != version:
        errs.append(f"Akg.toml: version must be '{version}'")
    if d.get("arch") != arch:
        errs.append(f"Akg.toml: arch must be '{arch}'")
    if list(d.get("depends", [])) != list(depends):
        errs.append("Akg.toml: depends must equal depends in main.toml")
    cf = d.get("conffiles", [])
    if not isinstance(cf, list) or not all(is_str(x) and not x.startswith("/") and ".." not in x.split("/") for x in cf):
        errs.append("Akg.toml: conffiles must be relative paths")
    tr = d.get("triggers", {})
    if not isinstance(tr, dict):
        errs.append("Akg.toml: [triggers] must be a table")
    else:
        for k, v in tr.items():
            if k not in TRIGGERS:
                errs.append(f"Akg.toml: unknown trigger '{k}'")
            elif not is_str(v) or len(v) > MAX_SCRIPT:
                errs.append(f"Akg.toml: trigger '{k}' must be a string under 256 KiB")
            else:
                shown[f"Akg.toml [triggers] {k}"] = v
    return errs, shown


def show_scripts(pkg, arch, shown):
    gh = bool(os.environ.get("GITHUB_ACTIONS"))
    for label, body in sorted(shown.items()):
        head = f"{pkg} ({arch}): {label}"
        print(f"::group::script {head}" if gh else f"--- script {head}")
        lines = body.splitlines()
        for line in lines[:SHOW_LINES]:
            print(line)
        if len(lines) > SHOW_LINES:
            print(f"... {len(lines) - SHOW_LINES} more lines")
        if gh:
            print("::endgroup::")


def check_files(name, d, download):
    errs = validate_main(name, d)
    if errs or not download:
        return errs
    for a in ARCHES:
        if a not in d:
            continue
        t = d[a]
        tmp = tempfile.mkdtemp(prefix="akgur-")
        dst = os.path.join(tmp, "pkg.akg")
        try:
            digest, size = fetch(t["url"], dst)
        except Exception as e:  # noqa: BLE001
            errs.append(f"[{a}] download failed: {e}")
            continue
        if size != t["size"]:
            errs.append(f"[{a}] size mismatch: main.toml says {t['size']}, file is {size}")
        if digest != t["sha256"]:
            errs.append(f"[{a}] sha256 mismatch: main.toml says {t['sha256']}, file is {digest}")
        if size != t["size"] or digest != t["sha256"]:
            continue
        e2, shown = inspect_akg(dst, name, d["version"], a, d.get("depends", []))
        errs.extend(f"[{a}] {x}" for x in e2)
        show_scripts(name, a, shown)
        print(f"ok  {name} [{a}] {size} bytes, scripts: {len(shown)}")
    return errs


# ------------------------------------------------------------------ built.json


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def empty_built():
    return {"version": 1, "builds": {}}


def valid_built_arch(arch, t):
    return (
        arch in ARCHES
        and isinstance(t, dict)
        and is_str(t.get("url"))
        and bool(URL_RE.match(t["url"]))
        and is_str(t.get("sha256"))
        and bool(SHA_RE.match(t["sha256"]))
        and isinstance(t.get("size"), int)
        and 0 < t["size"] <= MAX_ARCHIVE
    )


def apply_built(name, d, e, built):
    """Add architectures built by CI to the index entry (arch tables of main.toml win)."""
    if "build" not in d:
        return
    b = built.get("builds", {}).get(name)
    if not b or b.get("key") != build_key(name, d) or b.get("version") != d["version"]:
        return
    for arch, t in b.get("arch", {}).items():
        if valid_built_arch(arch, t) and arch not in e["arch"]:
            e["arch"][arch] = {"url": t["url"], "sha256": t["sha256"], "size": t["size"]}


# ------------------------------------------------------------------ commands


def entry(d):
    e = {"version": d["version"], "description": d["description"]}
    for k in ("homepage", "license", "maintainer"):
        if k in d:
            e[k] = d[k]
    e["depends"] = list(d.get("depends", []))
    e["yanked"] = bool(d.get("yanked", False))
    e["arch"] = {a: {"url": d[a]["url"], "sha256": d[a]["sha256"], "size": d[a]["size"]} for a in ARCHES if a in d}
    return e


def cmd_index(a):
    built = load_json(a.built, empty_built()) if a.built else empty_built()
    packages = {}
    bad = 0
    for name in list_packages():
        d, errs = load_main(name)
        if d is not None:
            errs = errs + validate_main(name, d)
        if errs:
            bad += 1
            for e in errs:
                report(e, f"akgur/{name}/main.toml")
            continue
        e = entry(d)
        apply_built(name, d, e, built)
        packages[name] = e
    if bad:
        return 1
    out = {
        "version": 1,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "packages": packages,
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, sort_keys=True, separators=(",", ":"))
        f.write("\n")
    print(f"index: {len(packages)} package(s) -> {a.out}")
    return 0


def cmd_check(a):
    names = a.names or list_packages()
    bad = 0
    for name in names:
        d, errs = load_main(name)
        if d is not None:
            errs = errs + check_files(name, d, a.download) + check_package_dir(name)
        if errs:
            bad += 1
            for e in errs:
                report(e, f"akgur/{name}/main.toml")
        else:
            print(f"ok  {name}")
    return 1 if bad else 0


def git_show(ref, path):
    r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def maintainer_of(data):
    if data is None:
        return None
    d, _ = parse_toml(data, "main.toml")
    m = d.get("maintainer") if d else None
    return m.lower() if is_str(m) else None


def cmd_check_pr(a):
    with open(a.changed, encoding="utf-8") as f:
        changed = [x.strip() for x in f if x.strip()]
    author = a.author.lower()
    owner = author in OWNERS
    names, others = [], []
    for c in changed:
        m = re.match(r"^akgur/([^/]+)/.+$", c)
        if m:
            if m.group(1) not in names:
                names.append(m.group(1))
        else:
            others.append(c)
    errs = []
    if not owner:
        if others:
            errs.append("contributors may only change files inside akgur/<name>/; also changed: " + ", ".join(others))
        if len(names) > 1:
            errs.append("one package per pull request (changed: " + ", ".join(names) + ")")
        if not names and not others:
            errs.append("the pull request changes no package")
    want = "@" + author
    for name in names:
        path = f"akgur/{name}/main.toml"
        head = None
        if os.path.isfile(main_path(name)):
            with open(main_path(name), "rb") as f:
                head = f.read()
        if not owner:
            base_m = maintainer_of(git_show(a.base, path))
            if base_m is not None and base_m != want:
                errs.append(f"{name} belongs to {base_m}; only its maintainer or the repository owners may change it")
            if head is not None and maintainer_of(head) != want:
                errs.append(f"{name}: maintainer must be {want} (the pull request author)")
            if head is None and os.path.isdir(os.path.join(PKG_DIR, name)):
                errs.append(f"{name}: main.toml is missing")
    for e in errs:
        report(e)
    bad = bool(errs)
    for name in names:
        if not os.path.isdir(os.path.join(PKG_DIR, name)):
            print(f"removed {name}")
            continue
        d, e1 = load_main(name)
        if d is not None:
            e1 = e1 + check_files(name, d, True)
        e1 = e1 + check_package_dir(name)
        if e1:
            bad = True
            for e in e1:
                report(e, f"akgur/{name}/main.toml")
        else:
            print(f"ok  {name}")
    return 1 if bad else 0


# ------------------------------------------------------------------ plan


def runner_for(arch):
    return "ubuntu-26.04-arm" if arch in ("aarch64", "arm") else "ubuntu-26.04"


def cmd_plan(a):
    names = set()
    if a.all:
        names.update(list_packages())
    if a.packages:
        names.update(a.packages)
    if a.changed:
        with open(a.changed, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^akgur/([^/]+)/", line.strip())
                if m:
                    names.add(m.group(1))
    built = load_json(a.built, empty_built()) if a.built else empty_built()
    include = []
    bad = 0
    for name in sorted(names):
        d, errs = load_main(name)
        if d is None:
            continue  # the package was removed
        errs = errs + validate_main(name, d) + check_package_dir(name)
        if errs:
            bad += 1
            for e in errs:
                report(e, f"akgur/{name}/main.toml")
            continue
        b = d.get("build")
        if not b:
            continue
        key = build_key(name, d)
        done = {}
        bb = built.get("builds", {}).get(name)
        if bb and bb.get("key") == key and bb.get("version") == d["version"] and not a.force:
            done = bb.get("arch", {})
        for arch in b.get("arches", list(BUILD_ARCHES)):
            if arch in d and isinstance(d[arch], dict):
                continue  # a ready .akg is listed in main.toml: nothing to build
            if arch in done:
                continue  # built earlier from the same inputs
            include.append({"package": name, "arch": arch, "runner": runner_for(arch)})
    out = {"include": include}
    print(json.dumps(out, indent=1))
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write("matrix=" + json.dumps(out, separators=(",", ":")) + "\n")
            f.write("has_work=" + ("true" if include else "false") + "\n")
    print(f"plan: {len(include)} build(s)")
    return 1 if bad else 0


# ------------------------------------------------------------------ publish


def gh_cmd(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True)


def cmd_publish(a):
    results = sorted(glob.glob(os.path.join(a.out, "**", "result-*.json"), recursive=True))
    summary = []
    bad = 0
    for rp in results:
        try:
            with open(rp, encoding="utf-8") as f:
                r = json.load(f)
            name, version, arch, fname = r["name"], r["version"], r["arch"], r["file"]
            sha, size, key = r["sha256"], r["size"], r["key"]
        except (OSError, ValueError, KeyError) as e:
            report(f"{rp}: unreadable build result: {e}")
            bad += 1
            continue
        label = f"{name} [{arch}]"
        if not (is_str(name) and NAME_RE.match(name) and is_str(fname) and ASSET_RE.match(fname)
                and arch in ARCHES and is_str(version) and VERSION_RE.match(version)):
            report(f"{label}: bad build result")
            bad += 1
            continue
        d, errs = load_main(name)
        if d is None or "build" not in d or errs or validate_main(name, d):
            print(f"skip {label}: the package no longer has a valid [build] section")
            continue
        if build_key(name, d) != key or d["version"] != version:
            print(f"skip {label}: built from inputs that are no longer current")
            continue
        wanted = d["build"].get("arches", list(BUILD_ARCHES))
        if arch not in wanted or fname != f"{name}-{version.replace(':', '_')}-{arch}.akg":
            report(f"{label}: unexpected architecture or file name")
            bad += 1
            continue
        path = os.path.join(os.path.dirname(rp), fname)
        if not os.path.isfile(path):
            report(f"{label}: file {fname} is missing")
            bad += 1
            continue
        digest = file_sha256(path)
        n = os.path.getsize(path)
        if digest != sha or n != size or n > MAX_ARCHIVE:
            report(f"{label}: file does not match its build result (sha256 or size)")
            bad += 1
            continue
        e2, shown = inspect_akg(path, name, version, arch, d.get("depends", []))
        show_scripts(name, arch, shown)
        if e2:
            for x in e2:
                report(f"{label}: {x}")
            bad += 1
            continue
        tag = "pkg-" + name + "-" + version.replace(":", "_")
        if gh_cmd("release", "view", tag, "-R", a.repo).returncode != 0:
            p = gh_cmd(
                "release", "create", tag, "-R", a.repo,
                "--title", f"{name} {version}",
                "--notes", f"Built by akgur CI from akgur/{name}/main.toml.",
                "--latest=false",
            )
            if p.returncode != 0 and gh_cmd("release", "view", tag, "-R", a.repo).returncode != 0:
                report(f"{label}: cannot create release {tag}: {p.stderr.strip()}")
                bad += 1
                continue
        p = gh_cmd("release", "upload", tag, path, "-R", a.repo, "--clobber")
        if p.returncode != 0:
            report(f"{label}: upload failed: {p.stderr.strip()}")
            bad += 1
            continue
        url = f"https://github.com/{a.repo}/releases/download/{tag}/{fname}"
        summary.append({
            "name": name, "version": version, "arch": arch, "key": key,
            "url": url, "sha256": digest, "size": n,
        })
        print(f"ok  published {label} -> {url}")
    with open(a.summary, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1)
    print(f"publish: {len(summary)} file(s), {bad} problem(s)")
    return 1 if bad else 0


def cmd_merge(a):
    path = os.path.join(a.idx, "built.json")
    built = load_json(path, empty_built())
    if not isinstance(built.get("builds"), dict):
        built = empty_built()
    for s in load_json(a.summary, []):
        e = built["builds"].get(s["name"])
        if not e or e.get("key") != s["key"] or e.get("version") != s["version"]:
            e = {"key": s["key"], "version": s["version"], "arch": {}}
            built["builds"][s["name"]] = e
        e["arch"][s["arch"]] = {"url": s["url"], "sha256": s["sha256"], "size": s["size"]}
    for n in list(built["builds"]):
        if not os.path.isfile(main_path(n)):
            del built["builds"][n]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(built, f, sort_keys=True, indent=1)
        f.write("\n")
    print(f"merge: {len(built['builds'])} package(s) in built.json")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("index")
    p.add_argument("--out", default="index.json")
    p.add_argument("--built")
    p.set_defaults(fn=cmd_index)
    p = sub.add_parser("check")
    p.add_argument("--download", action="store_true")
    p.add_argument("names", nargs="*")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("check-pr")
    p.add_argument("--base", required=True)
    p.add_argument("--author", required=True)
    p.add_argument("--changed", required=True)
    p.set_defaults(fn=cmd_check_pr)
    p = sub.add_parser("plan")
    p.add_argument("--built")
    p.add_argument("--changed")
    p.add_argument("--packages", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("publish")
    p.add_argument("--out", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--summary", required=True)
    p.set_defaults(fn=cmd_publish)
    p = sub.add_parser("merge")
    p.add_argument("--idx", required=True)
    p.add_argument("--summary", required=True)
    p.set_defaults(fn=cmd_merge)
    a = ap.parse_args()
    sys.exit(a.fn(a))


if __name__ == "__main__":
    main()
