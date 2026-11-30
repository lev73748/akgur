#!/data/data/com.termux/files/usr/bin/bash
# Runs INSIDE the Termux container. Builds one package for one architecture
# from its [build] section. Env: PKG (package name), AKG_ARCH (target arch).
set -euo pipefail

: "${PKG:?PKG is not set}" "${AKG_ARCH:?AKG_ARCH is not set}"
cd /repo

echo "==> Installing base toolchain in Termux ($AKG_ARCH)"
pkg install -y clang binutils make pkg-config git tar zstd python >/dev/null 2>&1 || \
  pacman -Sy --noconfirm clang binutils make pkg-config git tar zstd python >/dev/null 2>&1 || true

# Many simple build commands call gcc directly; Termux ships clang.
command -v gcc >/dev/null 2>&1 || ln -sf "$(command -v clang)" "$PREFIX/bin/gcc"

echo "==> Building $PKG for $AKG_ARCH"
python3 scripts/pack-akg.py "$PKG" "$AKG_ARCH"
