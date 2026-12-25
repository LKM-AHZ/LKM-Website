# Repository Guidelines

## Project Structure & Module Organization

This root repository owns local orchestration, `docker-compose.yml`, deployment assets in `deploy/`, and cross-project documentation. The application directories are independent Git submodules:

- `LKM-desktop/`: Flutter desktop client; application code in `lib/`, tests in `test/`, and embedded mini apps in `webf/`.
- `LKM-service/`: FastAPI backend; business modules in `app/`, assemble root in `boot/`, business migrations in `alembic/`, and tests in `tests/`.
- `LKM-bot/`: Python bot in `bot/` and tests in `tests/`; the admin panel UI lives in `LKM-desktop/webf/bot-panel/`.

Neither repository has a standalone `core/` package any more: shared infrastructure lives inside the application package on each side.

- `LKM-service`: `app/` is the single top-level package — business modules (`app/modules`), contracts (`app/contracts`), flows (`app/flows`) and the former `core/` infrastructure (`app/db`, `app/bus`, `app/ports`, `app/storage`, `app/plugins`, plus `app/config.py`, `app/err.py`, …). `boot/` remains the composition root. An import-linter contract keeps the infrastructure layer from depending on business modules.
- `LKM-auth`: `auth/` holds the authentication domain plus its own infrastructure (`auth/db`, `auth/bus`, `auth/ports`, `auth/storage`, `auth/flows`), together with the `alembic/` chain.

`LKM-service` consumes `LKM-auth` through `PYTHONPATH` (CI checks it out at `LKM-service/LKM-auth`; locally keep it at `LKM-Website/LKM-auth`, i.e. `../LKM-auth` from `LKM-service`). Cross-repository calls go over HTTP only — no cross-repo imports.

Make code changes and commits in the owning submodule/repository. Check its own `AGENTS.md` when present; update the root submodule pointer separately.

## Build, Test, and Development Commands

Run `git submodule update --init --recursive` after cloning. From the root, `./dev.sh` (Linux/macOS) or `./dev.ps1` (Windows PowerShell 5.1+, and pwsh on any OS) installs dependencies and starts the backend, its AUTH process and the Flutter desktop client; `back` limits it to the services, `desktop` to the client, and adding `--no-run` only installs dependencies. `docker compose config` validates the full stack configuration before deployment.

Run checks from the relevant submodule:

- Desktop: `flutter analyze && flutter test`; run the `webf/` package checks when changing mini apps.
- Backend (from `LKM-service`, with `LKM-auth` at `../LKM-auth`): `uv run pytest && uv run ty check --extra-search-path ../LKM-auth app boot scripts ../LKM-auth/auth && PYTHONPATH=../LKM-auth uv run lint-imports && uv run ruff check --config pyproject.toml app boot scripts ../LKM-auth/auth && uv run python scripts/check_raw_sql.py && uv run python scripts/check_migrations.py`.
- Bot: `python -m pytest`.
- Root contracts/docs: `cd LKM-service && uv run pytest tests/deploy -q`, `python3 scripts/check_doc_links.py`, `python3 scripts/check_submodule_pointers.py`.

## Coding Style & Testing Guidelines

Use four spaces and `snake_case` for Python; backend Ruff uses an 88-character line limit. Dart uses the repository formatter and existing naming patterns. The bot panel in `LKM-desktop/webf/bot-panel` uses its existing TypeScript conventions. Name Python tests `test_*.py` and Dart tests `*_test.dart`. Add focused regression tests for behavior changes. Backend `pytest` excludes `integration` tests by default; database tests require PostgreSQL. No repository-wide coverage threshold is documented.

## Commit & Pull Request Guidelines

Recent root commits use short Chinese change summaries, without an enforced prefix. Use a specific subject that names the change. Commit each repository's work in that repository first, then commit its updated pointer in the root. `LKM-auth` is also a root submodule pointer. A pull request should explain the change, list checks run and results, link an issue when applicable, and call out migrations or configuration changes. Include screenshots for visible UI changes.

## Security & Configuration

Use `.env.example` as a template. Never commit `.env`, private keys, tokens, or database backups. Review `docs/development/DEVELOPMENT.md` for local setup and `docs/deployment/DEPLOYMENT.md` before production changes.
