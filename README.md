# akgur

Community package repository for [akg](https://github.com/lev73748/akg), the fast package manager for Termux. It is to akg what TUR is to `pkg`: every package is a folder `akgur/<name>/` with a `main.toml`, and CI builds it for aarch64, arm, i686 and x86_64 inside Termux. The built `.akg` files live in this repository's releases; ready files can also be listed directly from any https host. No server is needed.

- Format of packages, `main.toml` and the index: [SPEC.md](SPEC.md)
- How to add a package: [CONTRIBUTING.md](CONTRIBUTING.md)
- Template: [templates/main.toml](templates/main.toml)

## How it works

```
akgur/<name>/main.toml (+ sources)
  -> CI builds .akg for 4 architectures in termux-docker
  -> release "<name>-<version>" + [arch] tables written into main.toml
  -> index.json (branch "index")
  -> akg update / search / install
```

akg searches the Termux repositories and akgur together. `akg search` marks akgur packages with `(akgur)`, `akg install akgur/<name>` installs from akgur explicitly. A package is rejected if its sha256 does not match `main.toml`.

Build a package on your phone:

```sh
pkg install python zstd
python scripts/akgur-build.py build <name>     # -> output/<name>-<version>-<arch>.akg
```

## Security

Packages can contain scripts that run with your privileges. Read what a package does before you install it. Every pull request is checked by CI and reviewed by the owner, who reads the scripts, but a review is not a guarantee. Found a malicious or broken package? Open an issue; a package can be yanked at once.

## На русском

Каталог пакетов для akg от сообщества, по принципу TUR. Каждый пакет — папка `akgur/<name>/` с `main.toml`: в нём указано, откуда брать исходники (архив, git-репозиторий или файлы прямо рядом с `main.toml`) и как собирать. CI собирает пакет внутри Termux под aarch64, arm, i686 и x86_64, выкладывает `.akg` в релизы и сам дописывает хеши в `main.toml`. Готовые файлы можно указать и вручную, с любого https-хоста. Собрать пакет у себя на телефоне: `python scripts/akgur-build.py build <name>`. Формат описан в [SPEC.md](SPEC.md), как добавить пакет — в [CONTRIBUTING.md](CONTRIBUTING.md). Пакет с неверным sha256 akg не установит. Скрипты внутри пакетов запускаются с твоими правами, поэтому читай, что делает пакет, перед установкой.
