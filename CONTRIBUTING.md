# Publishing a package to akgur

You need: a GitHub account, a fork of this repository, `tar` and `zstd` (`pkg install zstd` in Termux). The format is described in [SPEC.md](SPEC.md).

## 1. Prepare the package directory

The files below the directory mirror `$PREFIX`; `Akg.toml` sits at the root.

```
mytool/
├── Akg.toml
├── bin/mytool
├── lib/libmytool.so
└── scripts/setup.postinst      # optional trigger script
```

`mytool/Akg.toml`:

```toml
name    = "mytool"
version = "1.0.0"
arch    = "aarch64"
depends = ["libc++"]
```

## 2. Build the `.akg`

One file per architecture, built on or for that architecture:

```bash
cd mytool
tar --sort=name --owner=0 --group=0 --numeric-owner -cf - . | zstd -19 -T0 -o ../mytool-aarch64.akg
cd ..
sha256sum mytool-aarch64.akg
stat -c %s mytool-aarch64.akg
```

(`akg pack` will do all of this and print the `main.toml` for you.)

## 3. Upload to a GitHub Release

Create a release (a tag such as `1.0.0`) in your own repository and attach the `.akg` files. Keep the file names and do not replace them later: a changed file no longer matches the hash and will be rejected. For a new build, make a new release and a new pull request.

## 4. Open a pull request

1. Fork this repository.
2. Copy `templates/main.toml` to `akgur/<name>/main.toml` and fill it in: `maintainer` is your GitHub login, the `url`, `sha256` and `size` come from steps 2 and 3.
3. Open a pull request that changes only that file.

CI downloads your files, checks `size` and `sha256`, inspects the archive and prints every script in the log. The owner reads the scripts before merging.

## Updating and removing

- New version: a pull request that edits your `main.toml` (new `version`, `url`, `sha256`, `size`).
- Stop installs of a version that is broken or unsafe: set `yanked = true`.
- Remove the package: a pull request that deletes `akgur/<name>/main.toml`.

Only the maintainer of a package (or the owners of this repository) can change it.
