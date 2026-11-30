#!/usr/bin/env python3
"""Publish built .akg files to a GitHub Release and update main.toml.

Usage: publish-akg.py dist/meta.jsonl
Requires: gh CLI authenticated with write access (GITHUB_TOKEN env),
git configured. For every line {package, arch, version, sha256, size} it
uploads dist/<package>-<arch>.akg to the release tag
<package>-<version> in the current repository and rewrites the
architecture tables in akgur/<package>/main.toml.
"""
import json
import os
import re
import subprocess
import sys

ARCHES = ("aarch64", "arm", "x86_64", "i686", "all")
SECTION_RE = re.compile(
    r"\n\[(?:" + "|".join(ARCHES) + r")\]\s*\n(?:[^\[]*\n)*"
)


def gh(*args):
    subprocess.run(["gh", *args], check=True)


def publish(entry, repo):
    pkg, arch, version = entry["package"], entry["arch"], entry["version"]
    tag = f"{pkg}-{version}"
    asset = entry["file"]
    url = f"https://github.com/{repo}/releases/download/{tag}/{os.path.basename(asset)}"
    print(f"==> {pkg} {arch}: uploading {os.path.basename(asset)} to release {tag}")
    out = subprocess.run(
        ["gh", "release", "view", tag, "--json", "tagName", "-q", ".tagName"],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        gh("release", "create", tag, "--title", tag,
           "--notes", f"CI build of {pkg} {version}", asset)
    else:
        gh("release", "upload", tag, asset, "--clobber")
    return url


def update_main(entry, url):
    pkg, arch = entry["package"], entry["arch"]
    path = os.path.join("akgur", pkg, "main.toml")
    with open(path) as f:
        text = f.read()
    text = SECTION_RE.sub("\n", text)
    if not text.endswith("\n"):
        text += "\n"
    text += (
        f"\n[{arch}]\n"
        f'url    = "{url}"\n'
        f'sha256 = "{entry["sha256"]}"\n'
        f"size   = {entry['size']}\n"
    )
    with open(path, "w") as f:
        f.write(text)
    print(f"==> {pkg}: updated [{arch}] table in main.toml")


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: publish-akg.py <meta.jsonl>")
    repo = os.environ.get("GITHUB_REPOSITORY", "lev73748/akgur")
    seen = {}
    with open(sys.argv[1]) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            seen[(entry["package"], entry["arch"])] = entry  # last build wins
    for (pkg, _), entry in sorted(seen.items()):
        url = publish(entry, repo)
        update_main(entry, url)


if __name__ == "__main__":
    main()
