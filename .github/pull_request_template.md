## Package

- Name and version:
- Release with the `.akg` files (link):

## Checklist

- [ ] I changed only `akgur/<name>/main.toml` (one package per pull request)
- [ ] `maintainer` is my GitHub login
- [ ] every `.akg` is a tar archive compressed with zstd, with `Akg.toml` at the root (see SPEC.md)
- [ ] `sha256` and `size` in `main.toml` are those of the file in the release (`sha256sum`, `stat -c %s`)
- [ ] I read every trigger script in the package and it does only what the description says
- [ ] the package does not bundle things that are not mine to redistribute

## Scripts

Does the package run scripts on install or removal? If yes, say what they do.
