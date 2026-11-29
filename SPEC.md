# akgur specification (v1)

akgur is a community repository for [akg](https://github.com/lev73748/akg). It works like a Homebrew tap or the AUR: this git repository is the catalogue, and the package files themselves are hosted by their authors in GitHub Releases. No server is needed.

## 1. Overview

```
author ──builds──> mytool-aarch64.akg ──uploads──> GitHub Release
   │
   └─ pull request ─> akgur/mytool/main.toml  (description + URL + sha256)
                              │ CI checks, maintainer reviews, merge
                              v
                      index.json (branch "index")  <── akg update
```

The reviewed `sha256` in `main.toml` pins the exact file. If an author replaces the release asset after the merge, the hash no longer matches and akg refuses to install it.

## 2. Repository layout

```
akgur/<name>/main.toml     one directory per package, only this file
templates/main.toml        template for authors
tools/build_index.py       validation and index builder (used by CI)
index.json                 NOT in main; published to the "index" branch by CI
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

[aarch64]
url    = "https://github.com/user/mytool/releases/download/1.2.0/mytool-aarch64.akg"
sha256 = "64 lowercase hex characters"
size   = 123456                          # bytes

[x86_64]
url    = "..."
sha256 = "..."
size   = 130000
```

Rules:

| Field | Rule |
|---|---|
| `name` | `[a-z0-9][a-z0-9+.-]*`, at most 64 characters |
| `version` | starts with a digit; letters, digits and `. + ~ : -` |
| architecture tables | `aarch64`, `arm`, `x86_64`, `i686`, or a single `all` (not mixed with the others) |
| `url` | `https://github.com/<owner>/<repo>/releases/download/...` only |
| `sha256` | 64 lowercase hex characters, SHA-256 of the `.akg` file |
| `size` | exact size in bytes, at most 200 MiB |

## 4. The .akg file

An `.akg` file is a **tar archive compressed with zstd** (level 19 is recommended: compression is slow once, decompression stays fast for every user).

```
Akg.toml                  metadata and triggers (required, at the archive root)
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
depends     = ["libc++"]      # equal to main.toml
conffiles   = ["etc/mytool.conf"]   # optional; kept when the user edited them

[triggers]                    # optional; short scripts can live here
postinst = """
echo "mytool installed"
"""
```

Allowed top-level directories in the archive: `bin etc include lib libexec opt sbin share var scripts`. Nothing else may sit at the root except `Akg.toml`.

### Triggers

Four triggers exist: `preinst`, `postinst`, `prerm`, `postrm`, called with the same arguments as dpkg maintainer scripts. A trigger is either:

- a text under `[triggers]` in `Akg.toml` (an inline script), or
- a file `scripts/<anything>.<trigger>`, for example `scripts/setup.postinst`. The extension is the trigger name. Use files when the script is long.

For one trigger akg runs the inline script first, then the files in alphabetical order. A script without a `#!` line gets `#!$PREFIX/bin/sh`.

### Archive rules (checked by CI and by akg)

- no absolute paths, no `..` in names;
- no hard links, device files, FIFOs;
- symbolic links must be relative and stay inside the archive;
- no setuid or setgid bits;
- at most 100,000 entries and 1 GiB unpacked; a script is at most 256 KiB.

## 5. index.json

Built by CI on every merge and published to the `index` branch:
`https://raw.githubusercontent.com/lev73748/akgur/index/index.json`

```json
{
  "version": 1,
  "generated": "2026-11-29T10:00:00Z",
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

It carries everything needed to search and install, so akg needs a single request per `akg update` (conditional with `ETag`).

## 6. Client behaviour

- **Hash is mandatory.** The downloaded file is hashed while it is written. A mismatch of sha256 or size rejects the package.
- **`--skip-hash`.** Skips the check for akgur packages only (never for Termux repositories). akg prints a loud warning and requires an interactive `yes`. `-y` does not confirm it.
- **Hosts.** akg follows redirects only to `github.com` and `*.githubusercontent.com`.
- **Scripts.** Before installing a package that contains triggers, akg lists them and asks for confirmation. `-y` accepts.
- **Name conflicts.** If a package exists in a Termux repository and in akgur, akg asks which one to use (`1, 2`). With `-y` the Termux repository wins. `akg install akgur/<name>` forces akgur. `akg search` marks akgur packages with `(akgur)`.
- **Yanked packages** are never installed; an already installed one gets a warning on `akg upgrade`.
- **Installed record.** The package is written to the normal akg status database with the field `Akg-Source: akgur`, so `files`, `uninstall` and `upgrade` work as for any package.

## 7. Maintainer rules

- one package per pull request;
- `maintainer` in `main.toml` must be the PR author (`@login`);
- an existing package can be changed only by its maintainer or by the owners of this repository;
- contributors may touch only `akgur/<name>/main.toml`; changes elsewhere are reviewed by the owners;
- CI downloads every file of the changed package, checks `size` and `sha256`, inspects the archive against section 4 and prints all scripts in the log for review.
