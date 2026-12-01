# Adding a package to akgur

There are two ways. The format is described in [SPEC.md](SPEC.md).

## Way 1: CI builds it (recommended)

Like TUR: you describe how to build the package, CI builds it for aarch64, arm, i686 and x86_64 inside Termux and publishes the files.

1. Fork this repository.
2. Copy `templates/main.toml` to `akgur/<name>/main.toml`, fill in the fields and the `[build]` section.
3. Choose where the sources come from:
   - an archive: `source = "https://.../v{version}.tar.gz"` plus `sha256` of it;
   - a git repository: `git = "https://..."`, `ref = "v{version}"`;
   - local: put the sources into `akgur/<name>/src/` (or straight next to `main.toml`) and set neither `source` nor `git`.
4. Optional: `akgur/<name>/patches/*.patch`, `akgur/<name>/triggers/<anything>.postinst` (or `.preinst`, `.prerm`, `.postrm`).
5. Test it on your phone:

   ```sh
   pkg install python zstd
   python scripts/akgur-build.py build <name>
   ```

   The file appears in `output/`.
6. Open a pull request. CI lints it and test-builds all four architectures (the files are in the run's artifacts). After the merge CI uploads them to a release of this repository and writes the `[aarch64]`, `[arm]`, ... tables into your `main.toml`.

New version: change `version` (and `sha256` of the source). CI builds it again and replaces the tables.

## Way 2: ready files

Build the `.akg` files yourself, host them anywhere over https and list them:

```toml
[aarch64]
url    = "https://example.org/mytool-1.0.0-aarch64.akg"
sha256 = "..."
size   = 123456
```

A listed architecture is never rebuilt by CI, so you can also mix: list some architectures and let `[build]` handle the rest. Manual packing:

```bash
cd mytool    # Akg.toml + bin/ lib/ share/ ... + scripts/
tar --sort=name --owner=0 --group=0 --numeric-owner -cf - . | zstd -19 -T0 -o ../mytool-aarch64.akg
sha256sum ../mytool-aarch64.akg; stat -c %s ../mytool-aarch64.akg
```

Do not replace a file after the merge: it no longer matches the hash and will be rejected.

## Rules

- one package per pull request, changing only `akgur/<name>/`;
- `maintainer` is your GitHub login; only you or the owners can change the package later;
- broken or unsafe version: `yanked = true`; remove the package: delete `akgur/<name>/`;
- every script is printed in the CI log and read by the owner before merging.
