# Agent onboarding

Required for every AI agent working in this repo. Follow these steps in order.

1. **Read [docs/BIBLE.md](docs/BIBLE.md) first.** It holds the vision, the workflow, card
   conventions and the live status, and links to everything else. Then read the card you were
   given in [docs/MILESTONES.md](docs/MILESTONES.md).
2. **Know your role** ([ADR-001](docs/DECISIONS.md#adr-001-multi-agent-orchestration-and-review-pipeline)):
   - Implementation agent (Claude Opus 5.5): build on your own branch or worktree. Never push
     to `main` and never open a PR until the review agent has reviewed the branch.
   - Review agent (Gemini 4 Neon): review the branch before the PR. Report findings; do not
     rewrite the work.
   - Orchestrator: plan, track, and offer three options on major decisions. Write no code.
     Launch each implementation and review agent as a standalone top-level thread starting at
     `medium` reasoning (`effort: "medium"` / `thought_level: "medium"`), so the owner can see
     it in the sidebar and adjust its reasoning level or skills.
3. **Set up** with Python 3.11 or newer:
   `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`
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
dependency, and add tests in `tests/` for new logic.
