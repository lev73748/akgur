#!/usr/bin/env python3
"""akgur: package validation and index.json builder (see SPEC.md).

Subcommands:
  index                 build index.json from akgur/*/main.toml (no downloads)
  check [names...]      validate packages; --download also fetches every .akg,
                        checks size and sha256 and inspects the archive
  check-pr              checks for a pull request (used by CI)

Needs Python 3.11+. The archive inspection needs the 'zstandard' module.
"""
import argparse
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
MAIN_KEYS = {"name", "version", "description", "homepage", "license", "maintainer", "depends", "yanked", "build", *ARCHES}
AKG_KEYS = {"name", "version", "arch", "description", "depends", "conffiles", "triggers"}
TABLE_KEYS = {"url", "sha256", "size", "version"}
BUILD_KEYS = {"type", "source", "sha256", "git", "ref", "arches", "build_depends", "configure_args",
              "prepare", "commands", "post_install", "env", "conffiles", "strip"}
BUILD_TYPES = ("autotools", "make", "cmake", "meson", "rust", "go", "python", "custom")
LOCAL_SKIP = {"main.toml", "patches", "triggers"}

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,63}$")
VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+~:\-]*$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
URL_RE = re.compile(r"^https://[A-Za-z0-9.\-]+(:[0-9]+)?/\S+$")
MAINT_RE = re.compile(r"^@[A-Za-z0-9\-]+$")

MAX_ARCHIVE = 200 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_MEMBERS = 100_000
MAX_SCRIPT = 256 * 1024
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


def is_str_list(v):
    return isinstance(v, list) and all(is_str(x) and x.strip() for x in v)


def is_script(v):
    return is_str(v) or is_str_list(v)


def current_arches(d):
    """Architecture tables that describe the current version. A table without
    'version' is a hand-written prebuilt file and always counts."""
    out = []
    for a in ARCHES:
        t = d.get(a)
        if isinstance(t, dict) and t.get("version", d.get("version")) == d.get("version"):
            out.append(a)
    return out


def check_pkg_dir(name):
    """Checks patches/ and triggers/ next to main.toml. Returns (errors, trigger scripts)."""
    errs, shown = [], {}
    base = os.path.join(PKG_DIR, name)
    tdir = os.path.join(base, "triggers")
    if os.path.isdir(tdir):
        for fn in sorted(os.listdir(tdir)):
            p = os.path.join(tdir, fn)
            ext = fn.rsplit(".", 1)[-1] if "." in fn else ""
            if not os.path.isfile(p) or ext not in TRIGGERS:
                errs.append(f"triggers/{fn}: must be a file named <anything>.{{{','.join(TRIGGERS)}}}")
            elif os.path.getsize(p) > MAX_SCRIPT:
                errs.append(f"triggers/{fn}: larger than 256 KiB")
            else:
                with open(p, "rb") as f:
                    shown[f"triggers/{fn}"] = f.read().decode("utf-8", "replace")
    pdir = os.path.join(base, "patches")
    if os.path.isdir(pdir):
        for fn in sorted(os.listdir(pdir)):
            if not fn.endswith((".patch", ".diff")):
                errs.append(f"patches/{fn}: only *.patch and *.diff files are allowed")
    return errs, shown


def has_local_sources(name):
    base = os.path.join(PKG_DIR, name)
    return any(e not in LOCAL_SKIP for e in os.listdir(base))


def validate_build(name, build):
    errs = []
    if not isinstance(build, dict):
        return ["[build] must be a table"]
    for k in build:
        if k not in BUILD_KEYS:
            errs.append(f"[build] unknown key '{k}'")
    kind = build.get("type", "custom")
    if kind not in BUILD_TYPES:
        errs.append(f"[build].type must be one of: {', '.join(BUILD_TYPES)}")
    src, git = build.get("source"), build.get("git")
    if src is not None and git is not None:
        errs.append("[build]: use either source or git, not both")
    if src is not None and (not is_str(src) or not URL_RE.match(src)):
        errs.append("[build].source must be an https:// archive URL")
    if git is not None and (not is_str(git) or not URL_RE.match(git)):
        errs.append("[build].git must be an https:// repository URL")
    if "ref" in build and (git is None or not is_str(build["ref"]) or not build["ref"]):
        errs.append("[build].ref needs [build].git and must be a string")
    if "sha256" in build and (src is None or not is_str(build["sha256"]) or not SHA_RE.match(build["sha256"])):
        errs.append("[build].sha256 needs [build].source and must be 64 lowercase hex characters")
    if src is None and git is None and not has_local_sources(name):
        errs.append("[build] has no sources: set source or git, or put the sources next to main.toml")
    arches = build.get("arches")
    if arches is not None:
        if not is_str_list(arches) or not arches or len(set(arches)) != len(arches):
            errs.append("[build].arches must be a non-empty list without repeats")
        elif arches != ["all"] and not all(a in BUILD_ARCHES for a in arches):
            errs.append('[build].arches: aarch64, arm, i686, x86_64, or just ["all"]')
    for k in ("build_depends", "configure_args", "conffiles"):
        if k in build and not (isinstance(build[k], list) and all(is_str(x) for x in build[k])):
            errs.append(f"[build].{k} must be an array of strings")
    for c in build.get("conffiles", []) if isinstance(build.get("conffiles"), list) else []:
        if is_str(c) and (c.startswith("/") or ".." in c.split("/")):
            errs.append(f"[build].conffiles: '{c}' must be relative to $PREFIX")
    for k in ("prepare", "commands", "post_install"):
        if k in build and not is_script(build[k]):
            errs.append(f"[build].{k} must be a string or an array of strings")
    if kind == "custom" and not build.get("commands"):
        errs.append('[build]: type = "custom" needs commands')
    env = build.get("env")
    if env is not None and (not isinstance(env, dict) or not all(is_str(k) and is_str(v) for k, v in env.items())):
        errs.append("[build.env] must be a table of string values")
    if "strip" in build and not isinstance(build["strip"], bool):
        errs.append("[build].strip must be true or false")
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
    if dep is not None and not is_str_list(dep):
        errs.append("depends must be a list of non-empty strings")
    ya = d.get("yanked")
    if ya is not None and not isinstance(ya, bool):
        errs.append("yanked must be true or false")

    build = d.get("build")
    if build is not None:
        errs.extend(validate_build(name, build))
    if os.path.isdir(os.path.join(PKG_DIR, name)):
        errs.extend(check_pkg_dir(name)[0])

    arches = [a for a in ARCHES if a in d]
    if not arches and build is None:
        errs.append("define [build] or at least one architecture table")
    if "all" in arches and len(arches) > 1:
        errs.append("[all] cannot be combined with other architectures")
    for a in arches:
        t = d[a]
        if not isinstance(t, dict):
            errs.append(f"[{a}] must be a table")
            continue
        for k in t:
            if k not in TABLE_KEYS:
                errs.append(f"[{a}] unknown key '{k}'")
        if not is_str(t.get("url")) or not URL_RE.match(t["url"]):
            errs.append(f"[{a}] url must be an https:// URL")
        if not is_str(t.get("sha256")) or not SHA_RE.match(t["sha256"]):
            errs.append(f"[{a}] sha256 must be 64 lowercase hex characters")
        sz = t.get("size")
        if not isinstance(sz, int) or isinstance(sz, bool) or not (0 < sz <= MAX_ARCHIVE):
            errs.append(f"[{a}] size must be an integer from 1 to {MAX_ARCHIVE}")
        tv = t.get("version")
        if tv is not None and (not is_str(tv) or not VERSION_RE.match(tv)):
            errs.append(f"[{a}] version is malformed")
    return errs


# ------------------------------------------------------------------ downloads


def host_ok(url):
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.hostname)


def fetch(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "akgur-ci"})
    h = hashlib.sha256()
    n = 0
    with urllib.request.urlopen(req, timeout=120) as r:
        if not host_ok(r.geturl()):
            raise ValueError(f"redirected to a non-HTTPS URL: {r.geturl()}")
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
    show_scripts(name, "source", check_pkg_dir(name)[1])
    current = current_arches(d)
    for a in ARCHES:
        if a not in d:
            continue
        t = d[a]
        if a not in current:
            print(f"note {name} [{a}] is for version {t.get('version')}, CI will build {d['version']}")
            continue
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
    if "build" in d and not current:
        print(f"note {name}: nothing built yet, CI builds it after the merge")
    return errs


# ------------------------------------------------------------------ commands


def entry(d, arches):
    e = {"version": d["version"], "description": d["description"]}
    for k in ("homepage", "license", "maintainer"):
        if k in d:
            e[k] = d[k]
    e["depends"] = list(d.get("depends", []))
    e["yanked"] = bool(d.get("yanked", False))
    e["arch"] = {a: {"url": d[a]["url"], "sha256": d[a]["sha256"], "size": d[a]["size"]} for a in arches}
    return e


def cmd_index(a):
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
        arches = current_arches(d)
        if not arches:
            print(f"skip {name}: nothing built for {d['version']} yet")
            continue
        packages[name] = entry(d, arches)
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
            errs = errs + check_files(name, d, a.download)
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
        m = re.match(r"akgur/([^/]+)/", c)
        if m:
            if m.group(1) not in names:
                names.append(m.group(1))
        else:
            others.append(c)
    errs = []
    if not owner:
        if others:
            errs.append("contributors may only change files under akgur/<name>/; also changed: " + ", ".join(others))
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
    for e in errs:
        report(e)
    bad = bool(errs)
    for name in names:
        if not os.path.isfile(main_path(name)):
            print(f"removed {name}")
            continue
        d, e1 = load_main(name)
        if d is not None:
            e1 = e1 + check_files(name, d, True)
        if e1:
            bad = True
            for e in e1:
                report(e, f"akgur/{name}/main.toml")
        else:
            print(f"ok  {name}")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("index")
    p.add_argument("--out", default="index.json")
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
    a = ap.parse_args()
    sys.exit(a.fn(a))


if __name__ == "__main__":
    main()
