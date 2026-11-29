# Contributing

Thanks for helping. The project is young; open an issue before a large change so we can agree on it.

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format .
```

- Write commit messages and pull request titles as [conventional commits](https://www.conventionalcommits.org/):
  `feat: …` (new behaviour), `fix: …` (bug fix), `docs: …`, `chore: …`, `feat!: …` (breaking).
  Pull requests are squash-merged, so the title becomes the commit; release-please builds the
  version and changelog from it.
- Read [AGENTS.md](AGENTS.md) for the rules that tests protect (the same rules apply to people).
- Add a test for every new behaviour and every bug fix, including the request that must be refused.
- Keep docs in [docs/](docs/index.md) in step with the code, in the same pull request.
- Adding an agent (Codex, Cursor, Gemini, …): implement `Backend` from
  `handsfri/backends/base.py`; see [docs/reference/backends.md](docs/reference/backends.md).
- Adding a voice app: test it end to end, then add its OAuth redirect host to the defaults in
  `handsfri/config.py` and to the README.
