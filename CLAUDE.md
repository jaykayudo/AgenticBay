# Agentic Bay — Workspace Rules

## Git commits

- Commit in sections: split pending changes into separate commits by feature or concern (e.g. a refactor, a new module, a config change, a bug fix), never one catch-all commit. When one file holds changes for several sections, stage only the relevant part for each commit.
- Each commit message is a single line, in the repo's conventional style (`feat: …`, `fix: …`, `refactor: …`, `chore: …`, `docs: …`).
- Do not add a `Co-Authored-By` trailer or any other attribution to commits.
- Only commit what was asked; leave out files the user excludes (e.g. `docs/`, `TODO.md` while brainstorming).


## Commands

- Run all Python tooling through `uv run` (e.g. `uv run pytest`, `uv run ruff check`, `uv run alembic upgrade head`).
