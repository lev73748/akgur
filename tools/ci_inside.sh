#!/usr/bin/env bash
# Runs inside the Termux container (see ci_docker.sh).
# Variables: AKG_PKG (package name), AKG_ARCH (architecture).
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1
export DEBIAN_FRONTEND=noninteractive

pkg update -y
pkg install -y python git tar zstd

python3 /work/tools/akgur_build.py build "$AKG_PKG" --arch "$AKG_ARCH" --out /out
