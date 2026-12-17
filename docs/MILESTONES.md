# Milestones

Work is split into milestones, and each milestone into cards. There are no dates: milestones
are worked roughly in order, and a milestone is complete when all its cards are ticked.

`scripts/sync_bible.py` reads this file to build the progress table in
[BIBLE.md](BIBLE.md#live-status). For it to count correctly:

- A milestone is a level-2 heading that starts with `## Milestone <number>`.
- A card is a checkbox list item (`- [ ]` or `- [x]`) under that heading. Sub-headings
  (`###`) inside a milestone are fine.
- Anything inside a fenced code block is ignored, which is why the template below is fenced.

## Card types

`feature`, `data`, `ml`, `api`, `ui`, `infra`, `docs`, `bug`. What each is for is listed in
[BIBLE.md](BIBLE.md#card-types-and-conventions).

## Card template

```markdown
- [ ] **M<milestone>-<n>** `<type>`: <short title>
  - Goal: <what is true once this card is done>
  - Done when: <how to check it, such as a test, a command or a screenshot>
  - Notes: <links, open questions, the PR that finished it>
```

## Milestone 0: Project Foundation & Living Bible

Make the repo ready for agent-driven work: one place to read context, checks that run the
same locally and in CI, and docs that keep themselves current.

- [x] **M0-1** `docs`: Context hub in `docs/` (Bible, architecture, milestones, decisions, changelog)
- [x] **M0-2** `docs`: Agent onboarding in `AGENTS.md` and `CLAUDE.md`
- [x] **M0-3** `infra`: `scripts/sync_bible.py` with sync, `--check` and `--record-pr` modes, plus tests
- [x] **M0-4** `infra`: `Makefile` targets (`lint`, `format`, `test`, `sync-bible`, `check-bible`, `check`)
- [x] **M0-5** `infra`: PR Checker workflow with the Bible update gate
- [x] **M0-6** `infra`: Post-merge workflow that records merged PRs and re-syncs the Bible
- [x] **M0-7** `docs`: PR template and README

## Milestone 1: To be defined

> **Placeholder.** Defined with the owner once the product vision is written down in
> [BIBLE.md](BIBLE.md#project-overview-and-vision). Add cards here using the template above.
