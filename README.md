# akgur

Community package repository for [akg](https://github.com/lev73748/akg), the fast package manager for Termux. It is to akg what TUR is to `pkg`, with one difference: this repository only holds descriptions and hashes, and the package files live in the authors' GitHub Releases, so no server is needed.

- Format of packages, `main.toml` and the index: [SPEC.md](SPEC.md)
- How to publish a package: [CONTRIBUTING.md](CONTRIBUTING.md)
- Template: [templates/main.toml](templates/main.toml)

## How it works

```
akgur/<name>/main.toml  ->  CI checks the files  ->  index.json (branch "index")  ->  akg update / search / install
```

akg searches the Termux repositories and akgur together. `akg search` marks akgur packages with `(akgur)`, `akg install akgur/<name>` installs from akgur explicitly. A package is rejected if its sha256 does not match `main.toml`.

akgur support arrives in akg 0.6.0.

## Security

Packages can contain scripts that run with your privileges. Read what a package does before you install it. Every pull request is checked by CI and reviewed by the owner, who reads the scripts, but a review is not a guarantee. Found a malicious or broken package? Open an issue; a package can be yanked at once.

## На русском

Каталог пакетов для akg от сообщества, по принципу TUR. Здесь лежат только описания (`main.toml`) и хеши, а сами файлы `.akg` авторы выкладывают в свои GitHub Releases, поэтому сервер не нужен. Формат описан в [SPEC.md](SPEC.md), как добавить свой пакет — в [CONTRIBUTING.md](CONTRIBUTING.md). Пакет с неверным sha256 akg не установит. Скрипты внутри пакетов запускаются с твоими правами, поэтому читай, что делает пакет, перед установкой.
