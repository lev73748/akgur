# akgur specification (v2)

akgur is a community repository for [akg](https://github.com/lev73748/akg), built on the same idea as TUR: every package is a folder `akgur/<name>/` with a `main.toml`, and CI builds it for all architectures inside Termux. No server is needed: the built files go to this repository's GitHub Releases, and authors can also list ready `.akg` files hosted anywhere over https.

## 1. Overview

```
akgur/<name>/main.toml  (+ sources, patches, triggers)
        │ pull request: lint, test build for 4 architectures, review
        v  merge
CI builds aarch64, arm, i686, x86_64 in termux-docker
        │ .akg files -> release "<name>-<version>" of this repository
        │ [arch] tables (url, sha256, size, version) -> written into main.toml
        v
index.json (branch "index")  <── akg update / search / install
```

The `sha256` in `main.toml` pins the exact file. If a file is replaced after the merge, the hash no longer matches and akg refuses to install it.

## 2. Repository layout

```
akgur/<name>/main.toml        package description (required)
akgur/<name>/patches/*.patch  applied with patch -p1 before the build (optional)
akgur/<name>/triggers/*.<t>   trigger scripts, t = preinst/postinst/prerm/postrm (optional)
akgur/<name>/src/  or files   local sources, used when [build] names no source or git
templates/main.toml           template for authors
scripts/akgur-build.py        the builder (runs in Termux: CI or your phone)
scripts/termux-ci.sh          prepares the termux-docker container in CI
tools/build_index.py          validation and index builder
index.json                    NOT in main; published to the "index" branch by CI
```

## 3. main.toml

Every key is checked; unknown keys are rejected.

```toml
name        = "mytool"                   # must equal the directory name
version     = "1.2.0"
description = "One line, up to 200 characters"
maintainer  = "@github-login"            # must be the PR author
homepage    = "https://github.com/user/mytool"   # optional, https only
license     = "MIT"                      # optional
depends     = ["libc++", "openssl (>= 3.0)"]     # optional, dpkg syntax
yanked      = false                      # optional, true = do not install

[build]                                  # optional, see section 4
type   = "rust"
source = "https://github.com/user/mytool/archive/refs/tags/v{version}.tar.gz"
sha256 = "..."

[aarch64]                                # a ready .akg for one architecture
url     = "https://..."
sha256  = "64 lowercase hex characters"
size    = 123456                         # bytes
version = "1.2.0"                        # optional, CI writes it
```

A package needs `[build]`, at least one architecture table, or both.

| Field | Rule |
|---|---|
| `name` | `[a-z0-9][a-z0-9+.-]*`, at most 64 characters |
| `version` | starts with a digit; letters, digits and `. + ~ : -` |
| architecture tables | `aarch64`, `arm`, `x86_64`, `i686`, or a single `all` (not mixed with the others) |
| `url` | any `https://` URL |
| `sha256` | 64 lowercase hex characters, SHA-256 of the `.akg` file |
| `size` | exact size in bytes, at most 200 MiB |
| table `version` | if present, the table is used only while it equals `version`; without it the table always counts |

An architecture table that is current (no `version` key, or the same version) means "this architecture is ready": CI does not build it. When `version` changes, the CI-written tables become stale, CI builds the new version and replaces them. Stale tables are not published in the index.

## 4. [build]: building in CI

CI (`.github/workflows/packages.yml`) works like TUR: it takes the packages changed by a push or pull request (any file under `akgur/<name>/`), and builds each one for aarch64, arm, i686 and x86_64 in the matching `termux/termux-docker` container, so the binaries are native Termux binaries. Pull requests get a test build (the files are attached to the run as artifacts). On `main` the files are uploaded to the release `<name>-<version>` of this repository and the architecture tables are committed into `main.toml`.

The same builder runs on a phone:

```sh
pkg install python zstd
python scripts/akgur-build.py build mytool       # -> output/mytool-1.2.0-aarch64.akg
```

### Keys

| Key | Meaning |
|---|---|
| `type` | `autotools`, `make`, `cmake`, `meson`, `rust`, `go`, `python` or `custom` (default) |
| `source` | https URL of an archive: `.tar.gz`, `.tar.xz`, `.tar.bz2`, `.tar.zst`, `.zip` |
| `sha256` | SHA-256 of that archive (strongly recommended) |
| `git`, `ref` | https URL of a git repository, and a tag, branch or commit |
| none of them | local sources: `akgur/<name>/src/` if it exists, otherwise every file next to `main.toml` except `patches/` and `triggers/` |
| `arches` | architectures to build, default all four; `["all"]` = one arch-independent file (built once) |
| `build_depends` | Termux packages to install before the build (`depends` are installed too) |
| `configure_args` | extra arguments for the default commands (bash array `AKG_ARGS`) |
| `prepare` | commands before the build |
| `commands` | commands that replace the defaults of `type` (required for `custom`) |
| `post_install` | commands after the build |
| `conffiles` | files below `$PREFIX` kept when the user edited them |
| `strip` | strip ELF files, default `true` |
| `[build.env]` | extra environment variables |

`{version}` and `{name}` are replaced in `source`, `git`, `ref`, `configure_args` and `[build.env]`. Commands are strings or arrays of strings, run with `bash -euo pipefail` in the source directory.

### Default commands

| type | does |
|---|---|
| `autotools` | `./configure --prefix=$PREFIX` (runs autogen.sh/autoreconf if needed), `make`, `make install DESTDIR=$AKG_DESTDIR` |
| `make` | `make PREFIX=$PREFIX`, `make install DESTDIR=$AKG_DESTDIR PREFIX=$PREFIX` |
| `cmake` | configure with `CMAKE_INSTALL_PREFIX=$PREFIX`, build, `cmake --install` into `$AKG_DESTDIR` |
| `meson` | `meson setup --prefix=$PREFIX`, compile, `meson install` into `$AKG_DESTDIR` |
| `rust` | `cargo install --path . --root $AKG_PKGDIR` (`--locked` if Cargo.lock exists) |
| `go` | `go build -trimpath -o $AKG_PKGDIR/bin/` |
| `python` | `pip install . --no-deps --root $AKG_DESTDIR --prefix $PREFIX` |

### Environment

| Variable | Value |
|---|---|
| `PREFIX` | `/data/data/com.termux/files/usr` |
| `AKG_DESTDIR` | staging root: `make install DESTDIR=$AKG_DESTDIR` |
| `AKG_PKGDIR` | `$AKG_DESTDIR$PREFIX`: files put here end up in `$PREFIX` |
| `AKG_SRCDIR` | the sources (the working directory of the commands) |
| `AKG_PKGFILES` | `akgur/<name>/` in the repository |
| `AKG_NAME`, `AKG_VERSION`, `AKG_ARCH`, `AKG_JOBS` | package name, version, architecture, CPU count |

After the build the builder checks that nothing was installed outside `$PREFIX`, removes `share/info/dir` and `*.la`, strips ELF files, turns absolute symlinks into `$PREFIX` into relative ones, adds `triggers/*` as `scripts/*`, writes `Akg.toml` and packs everything as in section 5.

## 5. The .akg file

An `.akg` file is a **tar archive compressed with zstd** (level 19).

```
Akg.toml                  metadata (required, at the archive root)
bin/mytool                files below mirror $PREFIX
lib/libmytool.so
share/...
scripts/setup.postinst    trigger scripts, NOT installed into $PREFIX
```

### Akg.toml

```toml
name        = "mytool"        # equal to main.toml
version     = "1.2.0"         # equal to main.toml
arch        = "aarch64"       # equal to the architecture table in main.toml
description = "..."           # optional
depends     = ["libc++"]      # equal to main.toml
conffiles   = ["etc/mytool.conf"]   # optional; kept when the user edited them

[triggers]                    # optional; short scripts can live here
postinst = """
echo "mytool installed"
"""
```

Allowed top-level directories in the archive: `bin etc include lib libexec opt sbin share var scripts`. Nothing else may sit at the root except `Akg.toml`.

### Triggers

Four triggers exist: `preinst`, `postinst`, `prerm`, `postrm`, called with the same arguments as dpkg maintainer scripts. A trigger is either a text under `[triggers]` in `Akg.toml`, or a file `scripts/<anything>.<trigger>` (in a recipe: `akgur/<name>/triggers/<anything>.<trigger>`). For one trigger akg runs the inline script first, then the files in alphabetical order. A script without a `#!` line gets `#!$PREFIX/bin/sh`.

### Archive rules (checked by the builder, CI and akg)

- no absolute paths, no `..` in names;
- no hard links, device files, FIFOs;
- symbolic links must be relative and stay inside the archive;
- no setuid or setgid bits;
- at most 100,000 entries and 1 GiB unpacked; a script is at most 256 KiB.

## 6. index.json

Built by CI and published to the `index` branch:
`https://raw.githubusercontent.com/lev73748/akgur/index/index.json`

```json
{
  "version": 1,
  "generated": "2026-12-01T10:00:00Z",
  "packages": {
    "mytool": {
      "version": "1.2.0",
      "description": "...",
      "maintainer": "@user",
      "depends": ["libc++"],
      "yanked": false,
      "arch": {
        "aarch64": { "url": "https://...", "sha256": "...", "size": 123456 }
      }
    }
  }
}
```

Only current architecture tables are published. A package with nothing built for its current version is left out until CI has built it.

## 7. Client behaviour

- **Hash is mandatory.** The downloaded file is hashed while it is written. A mismatch of sha256 or size rejects the package.
- **`--skip-hash`.** Skips the check for akgur packages only (never for Termux repositories). akg prints a loud warning and requires an interactive `yes`. `-y` does not confirm it.
- **Hosts.** Any https host; redirects must stay on https.
- **Scripts.** Before installing a package that contains triggers, akg lists them and asks for confirmation. `-y` accepts.
- **Name conflicts.** If a package exists in a Termux repository and in akgur, akg asks which one to use (`1, 2`). With `-y` the Termux repository wins. `akg install akgur/<name>` forces akgur. `akg search` marks akgur packages with `(akgur)`.
- **Yanked packages** are never installed; an already installed one gets a warning on `akg upgrade`.
- **Installed record.** The package is written to the normal akg status database with the field `Akg-Source: akgur`.

## 8. Maintainer rules

- one package per pull request;
- `maintainer` in `main.toml` must be the PR author (`@login`);
- an existing package can be changed only by its maintainer or by the owners of this repository;
- contributors may touch only files under `akgur/<name>/`; changes elsewhere are reviewed by the owners;
- CI lints the package, test-builds it, downloads every listed file, checks `size` and `sha256`, inspects the archive against section 5 and prints all scripts in the log for review.
