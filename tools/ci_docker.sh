#!/usr/bin/env bash
# Build one package for one architecture inside a Termux container.
# usage: bash tools/ci_docker.sh <package> <arch>
#
# The repository is mounted read-only; the finished .akg and result-*.json go to ./out.
# The build script of the package is untrusted code: it runs in the container only,
# with no secrets and no write access to the repository.
set -euo pipefail

PKG="${1:?usage: ci_docker.sh <package> <arch>}"
ARCH="${2:?usage: ci_docker.sh <package> <arch>}"

case "$ARCH" in
  aarch64)    PLATFORM=linux/arm64;  IMAGE_ARCH=aarch64 ;;
  arm)        PLATFORM=linux/arm/v7; IMAGE_ARCH=arm ;;
  i686)       PLATFORM=linux/386;    IMAGE_ARCH=i686 ;;
  x86_64|all) PLATFORM=linux/amd64;  IMAGE_ARCH=x86_64 ;;
  *) echo "unknown architecture: $ARCH" >&2; exit 1 ;;
esac

mkdir -p out
chmod 0777 out

docker run --rm --platform "$PLATFORM" \
  -v "$PWD:/work:ro" \
  -v "$PWD/out:/out" \
  -e AKG_PKG="$PKG" \
  -e AKG_ARCH="$ARCH" \
  "termux/termux-docker:${IMAGE_ARCH}" \
  bash /work/tools/ci_inside.sh

ls -l out
