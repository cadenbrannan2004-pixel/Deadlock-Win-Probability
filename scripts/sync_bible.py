#!/usr/bin/env python3
"""Keep the Living Bible in sync with the repository.

    python scripts/sync_bible.py            rewrite the AUTO-SYNC block of docs/BIBLE.md
    python scripts/sync_bible.py --check    exit 1 if docs/BIBLE.md is out of date
    python scripts/sync_bible.py --record-pr --pr-number N --title T --url U \\
        --merged-at YYYY-MM-DD              log a merged PR in docs/CHANGELOG.md, then sync

The generated block holds no timestamps or commit SHAs, so --check never flakes.
Standard library only.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import re
import sys
from collections import Counter
from pathlib import Path

SYNC_START = "<!-- AUTO-SYNC:START -->"
SYNC_END = "<!-- AUTO-SYNC:END -->"
PR_START = "<!-- PR-LOG:START -->"
PR_END = "<!-- PR-LOG:END -->"

FENCE_RE = re.compile(r"^\s*```.*?^\s*```[^\n]*$", re.M | re.S)
MILESTONE_RE = re.compile(r"^##\s+(Milestone\s+\d+\b.*?)\s*$")
CARD_RE = re.compile(r"^[-*]\s+\[([ xX])\]\s")
ADR_RE = re.compile(r"^##\s+(ADR-\d+)\s*[:—-]\s*(.+?)\s*$", re.M)
STATUS_RE = re.compile(r"^\*\*Status:\*\*\s*(.+?)\s*$", re.M)


class SyncError(Exception):
    """A doc is missing or malformed; reported cleanly instead of a traceback."""


def read(path: Path) -> str:
    if not path.is_file():
        raise SyncError(f"{path} not found")
    return path.read_text(encoding="utf-8")


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def cell(text: str) -> str:
    return text.replace("|", "\\|")


def replace_block(text: str, start: str, end: str, body: str, path: Path) -> str:
    if text.count(start) != 1 or text.count(end) != 1:
        raise SyncError(f"{path} must contain exactly one {start} and one {end}")
    i, j = text.index(start), text.index(end)
    if i > j:
        raise SyncError(f"{path}: {start} must come before {end}")
    return f"{text[: i + len(start)]}\n{body}\n{text[j:]}"


def block_inner(text: str, start: str, end: str, path: Path) -> str:
    replace_block(text, start, end, "", path)  # validates the markers
    return text[text.index(start) + len(start) : text.index(end)]


# --- inventories -----------------------------------------------------------


def module_status(source: str) -> str:
    try:
        body = ast.parse(source).body
    except SyntaxError:
        return "unparseable"
    real = [
        node
        for node in body
        if not isinstance(node, ast.Pass)
        and not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
    ]
    return "implemented" if real else "stub"


def py_files(root: Path, folder: str, pattern: str) -> list[Path]:
    base = root / folder
    if not base.is_dir():
        return []
    return sorted(base.rglob(pattern), key=lambda p: p.relative_to(root).as_posix())


def module_rows(root: Path) -> list[tuple[str, int, str]]:
    rows = []
    for path in py_files(root, "src/soulledger", "*.py"):
        source = path.read_text(encoding="utf-8")
        lines = sum(1 for line in source.splitlines() if line.strip())
        rows.append((path.relative_to(root).as_posix(), lines, module_status(source)))
    return rows


def count_tests(source: str) -> int:
    """`test_*` functions at module level or in `Test*` classes, as pytest collects."""
    try:
        body = ast.parse(source).body
    except SyntaxError:
        return 0
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef)
    nodes = list(body)
    for node in body:
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            nodes += node.body
    return sum(1 for n in nodes if isinstance(n, funcs) and n.name.startswith("test_"))


def inventory_tests(root: Path) -> list[tuple[str, int]]:
    return [
        (
            path.relative_to(root).as_posix(),
            count_tests(path.read_text(encoding="utf-8")),
        )
        for path in py_files(root, "tests", "test_*.py")
    ]


def milestone_rows(text: str) -> list[tuple[str, int, int]]:
    """(title, done, total) per `## Milestone N` heading; fenced code is ignored."""
    rows: list[list] = []
    current = None
    for line in FENCE_RE.sub("", text).splitlines():
        if line.startswith("## "):
            match = MILESTONE_RE.match(line)
            current = [match.group(1), 0, 0] if match else None
            if current:
                rows.append(current)
        elif current and (card := CARD_RE.match(line)):
            current[2] += 1
            current[1] += card.group(1) != " "
    return [tuple(row) for row in rows]


def adr_rows(text: str) -> list[tuple[str, str, str]]:
    """(id, title, status) per `## ADR-NNN: Title` heading; fenced code is ignored."""
    text = FENCE_RE.sub("", text)
    heads = list(ADR_RE.finditer(text))
    rows = []
    for k, head in enumerate(heads):
        section_end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
        status = STATUS_RE.search(text, head.end(), section_end)
        rows.append(
            (head.group(1), head.group(2), status.group(1) if status else "Unknown")
        )
    return rows


def milestone_status(done: int, total: int) -> str:
    if total == 0:
        return "not defined"
    if done == total:
        return "complete"
    return "in progress" if done else "planned"


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["_None yet._"]
    align = ["---:" if h in {"Lines", "Tests", "Cards done"} else "---" for h in header]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(align) + " |"]
    lines += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return lines


def render(root: Path) -> str:
    modules = module_rows(root)
    tests = inventory_tests(root)
    milestones = milestone_rows(read(root / "docs" / "MILESTONES.md"))
    adrs = adr_rows(read(root / "docs" / "DECISIONS.md"))

    statuses = Counter(status for _, _, status in modules)
    done = sum(row[1] for row in milestones)
    total = sum(row[2] for row in milestones)

    out = [
        "<!-- Generated by scripts/sync_bible.py. Do not edit by hand: "
        "run `make sync-bible`. -->",
        "",
        "### Module inventory (`src/soulledger/`)",
        "",
        *table(
            ["Module", "Lines", "Status"],
            [[f"`{path}`", str(n), status] for path, n, status in modules],
        ),
        "",
        f"{len(modules)} modules"
        + "".join(
            f"{', ' if i else ': '}{n} {status}"
            for i, (status, n) in enumerate(sorted(statuses.items()))
        )
        + ". Lines are non-empty lines.",
        "",
        "### Test inventory (`tests/`)",
        "",
        *table(["Test file", "Tests"], [[f"`{p}`", str(n)] for p, n in tests]),
        "",
        f"{sum(n for _, n in tests)} tests in {len(tests)} files.",
        "",
        "### Milestone progress (`docs/MILESTONES.md`)",
        "",
        *table(
            ["Milestone", "Cards done", "Status"],
            [[t, f"{d}/{n}", milestone_status(d, n)] for t, d, n in milestones],
        ),
        "",
        f"{done}/{total} cards complete across {len(milestones)} milestones.",
        "",
        "### Architecture decisions (`docs/DECISIONS.md`)",
        "",
        *table(["ADR", "Title", "Status"], [list(row) for row in adrs]),
        "",
        f"{len(adrs)} ADRs recorded.",
    ]
    return "\n".join(out)


# --- commands --------------------------------------------------------------


def sync(root: Path, check: bool) -> int:
    path = root / "docs" / "BIBLE.md"
    old = read(path)
    new = replace_block(old, SYNC_START, SYNC_END, render(root), path)
    if new == old:
        print("docs/BIBLE.md is in sync.")
        return 0
    if check:
        print(
            "docs/BIBLE.md is out of date with the repository.\nRun: make sync-bible",
            file=sys.stderr,
        )
        return 1
    write(path, new)
    print("Updated docs/BIBLE.md.")
    return 0


def record_pr(root: Path, number: int, title: str, url: str, merged_at: str) -> int:
    if number <= 0:
        raise SyncError("--pr-number must be a positive integer")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", merged_at):
        raise SyncError("--merged-at must look like YYYY-MM-DD")
    try:
        dt.date.fromisoformat(merged_at)
    except ValueError as exc:
        raise SyncError(f"--merged-at: {exc}") from None
    if not re.fullmatch(r"https://\S+", url) or ")" in url:
        raise SyncError("--url must be an https:// URL without spaces or ')'")
    # Titles are untrusted PR text: flatten and escape so they stay one link.
    title = " ".join(title.split()) or "(untitled)"
    title = re.sub(r"([\\\[\]<>`])", r"\\\1", title)

    path = root / "docs" / "CHANGELOG.md"
    text = read(path)
    entries = [
        line
        for line in block_inner(text, PR_START, PR_END, path).splitlines()
        if line.strip()
    ]
    if any(re.match(rf"- #{number}\b", line) for line in entries):
        print(f"PR #{number} is already recorded in docs/CHANGELOG.md.")
    else:
        entries.insert(0, f"- #{number}: [{title}]({url}), merged {merged_at}")
        write(path, replace_block(text, PR_START, PR_END, "\n".join(entries), path))
        print(f"Recorded PR #{number} in docs/CHANGELOG.md.")
    return sync(root, check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: the folder above scripts/)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail if BIBLE.md is stale")
    mode.add_argument("--record-pr", action="store_true", help="log a merged PR")
    parser.add_argument("--pr-number", type=int)
    parser.add_argument("--title")
    parser.add_argument("--url")
    parser.add_argument("--merged-at")
    args = parser.parse_args(argv)

    pr_args = (args.pr_number, args.title, args.url, args.merged_at)
    if args.record_pr and None in pr_args:
        parser.error("--record-pr needs --pr-number, --title, --url and --merged-at")
    if not args.record_pr and any(a is not None for a in pr_args):
        parser.error("--pr-number/--title/--url/--merged-at need --record-pr")

    root = args.root.resolve()
    try:
        if args.record_pr:
            return record_pr(root, *pr_args)
        return sync(root, args.check)
    except SyncError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
