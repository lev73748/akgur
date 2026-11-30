#!/bin/bash
set -euo pipefail

# Аргументы от workflow: $1 = ARCH, $2 = VERSION
ARCH="${1:?Architecture is required}"
VERSION="${2:?Version is required}"

# Имя пакета берем из имени текущей директории (например, akgur/my-tool -> my-tool)
PKG_NAME=$(basename "$(pwd)")

echo ">>> Building $PKG_NAME v$VERSION for $ARCH"

# 1. Определяем компилятор в зависимости от архитектуры
case "$ARCH" in
  aarch64) CC="aarch64-linux-android-clang" ;;
  arm)     CC="armv7a-linux-androideabi-clang" ;;
  x86_64)  CC="x86_64-linux-android-clang" ;;
  i686)    CC="i686-linux-android-clang" ;;
  *)       echo "Error: Unknown architecture $ARCH"; exit 1 ;;
esac

# Если стандартного компилятора нет, пробуем использовать clang с target флагом
if ! command -v $CC &> /dev/null; then
    if command -v clang &> /dev/null; then
        case "$ARCH" in
            aarch64) TARGET="aarch64-linux-android" ;;
            arm)     TARGET="armv7a-linux-androideabi" ;;
            x86_64)  TARGET="x86_64-linux-android" ;;
            i686)    TARGET="i686-linux-android" ;;
        esac
        CC="clang --target=$TARGET"
        echo "Using generic clang with target: $TARGET"
    else
        echo "Error: No compiler found. Please install Android NDK or cross-compiler."
        exit 1
    fi
fi

# 2. Ищем исходные файлы (.c)
# Если файлов много, компилируем все в один бинарник. 
# Если есть main.c, он будет точкой входа.
SRC_FILES=$(find . -maxdepth 3 -name "*.c" -type f | head -20)

if [ -z "$SRC_FILES" ]; then
    echo "Error: No .c files found in the source directory."
    exit 1
fi

echo "Found sources:"
echo "$SRC_FILES"

# 3. Компиляция
# -static: для автономности бинарника
# -O2: оптимизация
# -o $PKG_NAME: имя выходного файла должно совпадать с именем пакета
$CC -static -O2 -o "$PKG_NAME" $SRC_FILES

echo ">>> Compilation successful: $PKG_NAME"

# 4. Подготовка структуры для .akg
# Создаем папку bin и кладем туда бинарник
mkdir -p bin
cp "$PKG_NAME" bin/

echo ">>> Package structure ready in ./bin/"
ls -l bin/
