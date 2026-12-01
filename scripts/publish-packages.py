#!/usr/bin/env python3
"""Publish built .akg files to GitHub Releases and update main.toml.

Usage: publish-packages.py <meta.jsonl>

Requires GH_TOKEN and GITHUB_REPOSITORY in the environment.
"""
import json
import os
import re
import subprocess
import sys

ARCHES = ("aarch64", "arm", "x86_64", "i686", "all")
SECTION_RE = re.compile(r"\n\[(?:" + "|".join(ARCHES) + r")\]\s*\n(?:[^\[]*\n)*")


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def gh(*args):
    run(["gh", *args])


def publish(entry, repo):
    pkg = entry["package"]
    arch = entry["arch"]
    ver = entry["version"]
    tag = f"{pkg}-{ver}"
    asset = entry["file"]
    name = os.path.basename(asset)
    url = f"https://github.com/{repo}/releases/download/{tag}/{name}"

    exists = subprocess.run(
        ["gh", "release", "view", tag, "--json", "tagName", "-q", ".tagName"],
        capture_output=True, text=True,
    ).returncode == 0

    if not exists:
        gh("release", "create", tag, "--title", tag,
           "--notes", f"CI build of {pkg} {ver}", asset)
    else:
        gh("release", "upload", tag, asset, "--clobber")
    return url


def update_main(entry, url):
    pkg = entry["package"]
    arch = entry["arch"]
    ver = entry["version"]
    path = os.path.join("akgur", pkg, "main.toml")
    with open(path) as f:
        text = f.read()

    section_re = re.compile(
        rf"\n\[{re.escape(arch)}\]\s*\n(?:[^\[]*\n)*"
    )
    text = section_re.sub("\\n", text)
    if not text.endswith("\n"):
        text += "\n"
    text += (
        f'\n[{arch}]\n'
        f'url     = "{url}"\n'
        f'sha256  = "{entry["sha256"]}"\n'
        f'size    = {entry["size"]}\n'
        f'version = "{ver}"\n'
    )
    with open(path, "w") as f:
        f.write(text)
    print(f"updated [{arch}] in {path}")


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: publish-packages.py <meta.jsonl>")
    repo = os.environ.get("GITHUB_REPOSITORY") or os.environ.get("REPO")
    if not repo:
        sys.exit("GITHUB_REPOSITORY is not set")

    entries = {}
    with open(sys.argv[1]) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            e = json.loads(line)
            entries[(e["package"], e["arch"])] = e  # last wins

    for (pkg, _), e in sorted(entries.items()):
        url = publish(e, repo)
        update_main(e, url)


if __name__ == "__main__":
    main()
