# Playlistr

Design: SPEC.md. Setup and deploy: README.md.

## Commits and releases

- Every commit message is a [Conventional Commit](https://www.conventionalcommits.org):
  `<type>(<optional scope>): <description>`, imperative, lower-case description.
  - `feat` → minor release, `fix` / `perf` → patch, `!` after the type or a `BREAKING CHANGE:` footer → breaking
    (minor while on 0.x). `docs` `style` `refactor` `test` `build` `ci` `chore` `revert` → no release.
  - Scopes in use: `service`, `matching`, `ytm`, `api`, `ui`, `mcp`, `db`, `docker`, `ci`, `deps`.
  - One logical change per commit; split unrelated changes rather than picking the "biggest" type.
- Never edit `project.version` or `CHANGELOG.md` by hand, and never create `v*` tags manually:
  python-semantic-release does both in CI on every push to `main` (config in `pyproject.toml`).
- `scripts/check-commit-msg.sh` enforces the format; enable it locally with
  `git config core.hooksPath .githooks`. CI checks every pushed commit too.

## Commands

- Tests: `uv run pytest` (all against `FakeYTM`, no network)
- Run locally: `YTM_FAKE=1 MCP_AUTH=none DATA_DIR=./data uv run python -m app.main`
- Preview the next release: `uv run semantic-release --noop version --print`

On this machine `uv` is `py -3.11 -m uv`.

## Code

All logic lives in `app/service.py`; `api.py`, `ui.py` and `mcp_server.py` stay thin adapters.
Everything YouTube Music-specific goes through `app/ytm.py` (`RealYTM` / `FakeYTM`).
