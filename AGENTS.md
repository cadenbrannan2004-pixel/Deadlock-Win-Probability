# Agent onboarding

Required for every AI agent working in this repo. Follow these steps in order.

1. **Read [docs/BIBLE.md](docs/BIBLE.md) first.** It holds the vision, the workflow, card
   conventions and the live status, and links to everything else. Then read the card you were
   given in [docs/MILESTONES.md](docs/MILESTONES.md).
2. **Know your role** ([ADR-001](docs/DECISIONS.md#adr-001-multi-agent-orchestration-and-review-pipeline)):
   Reuse one Orchestrator chat and exactly three persistent worker chats for every task.
   Never create new chats per task.
   - **Orchestrator** plans, tracks progress and offers three options on major decisions.
     Write no code.
   - **Builder** (Claude Opus 5.5 by default, with session changes at the owner's discretion)
     builds on a branch or worktree. Never push to `main`. Open a PR only after the Code Reviewer
     has reviewed the branch.
     Name branches by work type and card, for example `feat/m2-7-power-spikes`.
     Use `feat/`, `fix/`, `docs/`, `refactor/`, `test/` or `chore/`. Do not use `t3/`.
     The Builder must always use a different model from the Code Reviewer.
   - **Code Reviewer** (Gemini 4 Neon) reviews the branch before any PR opens. Report
     findings and leave fixes to the Builder.
   - **PR Reviewer** (Claude Opus 5.5) reviews the opened PR alongside the automated
     PR Checker.
3. **Set up** with Python 3.11 or newer:
   `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`
   Use the Node version in `.nvmrc` and run `npm ci --prefix web` for web checks.
4. **Keep the Bible current in every PR:**
   - Update the narrative docs the change affects: `docs/ARCHITECTURE.md`, tick cards in
     `docs/MILESTONES.md`, add an ADR to `docs/DECISIONS.md` for any significant decision, and
     add an entry under `Unreleased` in `docs/CHANGELOG.md`.
   - Run `make sync-bible` and commit the result. Never edit the `AUTO-SYNC` or `PR-LOG`
     blocks by hand.
5. **Run `make check` before you finish.** It runs lint, format check, tests and the Bible sync
   check, the same as CI. Do not report work as done while it fails. `make format` fixes most
   lint and format issues.
6. **No AI attribution, ever.** Never add `Co-Authored-By` trailers, AI or agent attribution
   footers (such as `Generated with ...`), or a different git author or committer to any commit
   message or PR description. Commits are authored and committed by the owner's configured git
   user only. The PR Checker fails on any of these.

Code style: ruff decides formatting and import order. Use the standard library before adding a
dependency (pre-vetted optional libraries are listed in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#optional-toolkit) for just-in-time use), and add
tests in `tests/` for new logic.

**Frontend:** UI primitives come from Base UI (`@base-ui/react`). No other component library,
and no hand-rolled dialogs, menus, popovers, selects or tooltips. Read the component's docs in
`web/node_modules/@base-ui/react/docs/` before using it (fallback: https://base-ui.com/llms.txt).
Base UI is unstyled: style it with the project's own CSS and tokens. M1-7 installed it with
the M4-5 scaffold.
