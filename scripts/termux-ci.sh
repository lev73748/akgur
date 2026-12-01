#!/data/data/com.termux/files/usr/bin/bash
# Runs inside termux/termux-docker in CI (see .github/workflows/packages.yml):
# updates Termux, installs the base toolchain and calls the builder.
#
# Usage: bash scripts/termux-ci.sh [akgur-build.py build options] NAME...
set -euo pipefail

export PREFIX=/data/data/com.termux/files/usr
export HOME=/data/data/com.termux/files/home
export TMPDIR="$PREFIX/tmp"
export PATH="$PREFIX/bin:$PATH"
export LANG=en_US.UTF-8
export DEBIAN_FRONTEND=noninteractive

APT=(apt-get -y -o Dpkg::Options::=--force-confnew)

echo "==> Updating Termux ($(uname -m))"
"${APT[@]}" update
"${APT[@]}" dist-upgrade
"${APT[@]}" install build-essential git patch python zstd ca-certificates

cd "$(dirname "$0")/.."
exec python scripts/akgur-build.py build --install-deps --out output "$@"
