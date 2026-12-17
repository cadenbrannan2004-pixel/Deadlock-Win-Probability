# Changelog

Notable changes, newest first. Write the narrative entries by hand in the PR that makes the change.

## Merged PRs

Managed by `.github/workflows/bible-post-merge.yml` via `scripts/sync_bible.py --record-pr`.
Do not edit between the markers.

<!-- PR-LOG:START -->
- #1: [Milestone 0: Living Bible context hub, sync script, and PR checker](https://github.com/cadenbrannan2004-pixel/Deadlock-Win-Probability/pull/1), merged 2026-12-17
<!-- PR-LOG:END -->

## Unreleased

### Milestone 0: Project Foundation & Living Bible

- Added the context hub in `docs/`: `BIBLE.md`, `ARCHITECTURE.md`, `MILESTONES.md`,
  `DECISIONS.md` (ADR-001, ADR-002) and this changelog.
- Added `AGENTS.md` and `CLAUDE.md` for agent onboarding.
- Added `scripts/sync_bible.py` to generate the Bible's live status, check it, and record merged PRs.
- Added `Makefile` targets that match CI: `lint`, `format`, `test`, `sync-bible`,
  `check-bible`, `check`.
- Added the PR Checker workflow (with the Bible update gate), the post-merge Bible workflow
  and a PR template.
- Added the no-AI-attribution rule (`AGENTS.md`, ADR-001) and a PR Checker job that enforces it.
- Added ruff lint configuration to `pyproject.toml` and sorted the imports in `src/dlwin/ingest.py`.
