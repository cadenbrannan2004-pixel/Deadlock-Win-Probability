import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_bible.py"
_spec = importlib.util.spec_from_file_location("sync_bible", SCRIPT)
sb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sb)

BIBLE = (
    "# Bible\n\nIntro.\n\n<!-- AUTO-SYNC:START -->\n<!-- AUTO-SYNC:END -->\n\nTail.\n"
)
MILESTONES = """# Milestones

```markdown
- [ ] **M<n>-<n>** `<type>`: template card, must be ignored
```

## Card types

- [ ] not a card: outside any milestone

## Milestone 0: Foundation

- [x] **M0-1** `docs`: done
- [X] **M0-2** `infra`: done, capital X

## Milestone 1: Model

### Data
- [x] **M1-1** `data`: done
- [ ] **M1-2** `ml`: open

## Milestone 2: Later
"""
DECISIONS = """# Decisions

```markdown
## ADR-NNN: template, must be ignored
**Status:** Proposed
```

## ADR-001: First choice

**Status:** Accepted

## ADR-002: Second | choice

**Status:** Superseded by ADR-003

## ADR-003: No status line
"""
CHANGELOG = (
    "# Changelog\n\n<!-- PR-LOG:START -->\n<!-- PR-LOG:END -->\n\n## Unreleased\n"
)


@pytest.fixture
def repo(tmp_path):
    files = {
        "docs/BIBLE.md": BIBLE,
        "docs/MILESTONES.md": MILESTONES,
        "docs/DECISIONS.md": DECISIONS,
        "docs/CHANGELOG.md": CHANGELOG,
        "src/soulledger/__init__.py": "",
        "src/soulledger/doc_only.py": '"""Just a docstring."""\n\npass\n',
        "src/soulledger/real.py": "# comment\n\nX = 1\n\n\ndef f():\n    return X\n",
        "src/soulledger/service/app.py": "",
        "tests/test_a.py": "def test_one():\n    pass\n\n\nasync def test_two():\n"
        "    pass\n\n\ndef helper():\n    pass\n",
        "tests/sub/test_b.py": "class TestX:\n    def test_three(self):\n        pass\n",
        "tests/conftest.py": "def test_not_counted():\n    pass\n",
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def run(root, *args):
    return sb.main(["--root", str(root), *args])


def bible(root):
    return (root / "docs" / "BIBLE.md").read_text()


def test_module_inventory_detects_stubs(repo):
    assert sb.module_rows(repo) == [
        ("src/soulledger/__init__.py", 0, "stub"),
        ("src/soulledger/doc_only.py", 2, "stub"),
        ("src/soulledger/real.py", 4, "implemented"),
        ("src/soulledger/service/app.py", 0, "stub"),
    ]


def test_unparseable_module_is_flagged():
    assert sb.module_status("def broken(:\n") == "unparseable"


def test_test_inventory_counts_test_functions(repo):
    assert sb.inventory_tests(repo) == [
        ("tests/sub/test_b.py", 1),
        ("tests/test_a.py", 2),
    ]


def test_milestone_parsing_ignores_fences_and_other_sections():
    assert sb.milestone_rows(MILESTONES) == [
        ("Milestone 0: Foundation", 2, 2),
        ("Milestone 1: Model", 1, 2),
        ("Milestone 2: Later", 0, 0),
    ]


def test_adr_parsing():
    assert sb.adr_rows(DECISIONS) == [
        ("ADR-001", "First choice", "Accepted"),
        ("ADR-002", "Second | choice", "Superseded by ADR-003"),
        ("ADR-003", "No status line", "Unknown"),
    ]


def test_sync_writes_block_and_keeps_surrounding_text(repo):
    assert run(repo) == 0
    text = bible(repo)
    assert text.startswith("# Bible\n\nIntro.\n\n<!-- AUTO-SYNC:START -->\n")
    assert text.endswith("<!-- AUTO-SYNC:END -->\n\nTail.\n")
    assert "| `src/soulledger/real.py` | 4 | implemented |" in text
    assert "4 modules: 1 implemented, 3 stub." in text
    assert "3 tests in 2 files." in text
    assert "| Milestone 1: Model | 1/2 | in progress |" in text
    assert "| Milestone 0: Foundation | 2/2 | complete |" in text
    assert "| Milestone 2: Later | 0/0 | not defined |" in text
    assert "3/4 cards complete across 3 milestones." in text
    assert "| ADR-002 | Second \\| choice | Superseded by ADR-003 |" in text


def test_sync_is_idempotent(repo):
    run(repo)
    first = bible(repo)
    run(repo)
    assert bible(repo) == first


def test_check_passes_when_synced_and_fails_when_stale(repo, capsys):
    assert run(repo, "--check") == 1
    assert "Run: make sync-bible" in capsys.readouterr().err
    assert bible(repo) == BIBLE  # --check never writes

    run(repo)
    assert run(repo, "--check") == 0

    (repo / "src/soulledger/features.py").write_text("Y = 2\n")
    assert run(repo, "--check") == 1


@pytest.mark.parametrize(
    "text",
    [
        "# Bible\n",
        "<!-- AUTO-SYNC:START -->\n",
        "<!-- AUTO-SYNC:END -->\n<!-- AUTO-SYNC:START -->\n",
        BIBLE + BIBLE,
    ],
)
def test_bad_markers_fail_cleanly(repo, capsys, text):
    (repo / "docs/BIBLE.md").write_text(text)
    assert run(repo) == 2
    assert run(repo, "--check") == 2
    assert "error:" in capsys.readouterr().err
    assert bible(repo) == text


def test_missing_doc_fails_cleanly(repo, capsys):
    (repo / "docs/DECISIONS.md").unlink()
    assert run(repo) == 2
    assert "DECISIONS.md not found" in capsys.readouterr().err


def record(root, number, title="Add thing", date="2026-12-16"):
    return run(
        root,
        "--record-pr",
        "--pr-number",
        str(number),
        f"--title={title}",
        "--url",
        f"https://github.com/o/r/pull/{number}",
        "--merged-at",
        date,
    )


def pr_log(root):
    text = (root / "docs/CHANGELOG.md").read_text()
    start, end = text.index("<!-- PR-LOG:START -->"), text.index("<!-- PR-LOG:END -->")
    return text[start:end].splitlines()[1:]


def test_record_pr_inserts_newest_first_and_syncs(repo):
    assert record(repo, 1) == 0
    assert record(repo, 12, title="Second [one]") == 0
    assert pr_log(repo) == [
        "- #12: [Second \\[one\\]](https://github.com/o/r/pull/12), merged 2026-12-16",
        "- #1: [Add thing](https://github.com/o/r/pull/1), merged 2026-12-16",
    ]
    assert run(repo, "--check") == 0
    assert (repo / "docs/CHANGELOG.md").read_text().endswith("## Unreleased\n")


def test_record_pr_is_idempotent(repo):
    record(repo, 123)
    record(repo, 12)  # #12 is a prefix of #123, but a different PR
    before = (repo / "docs/CHANGELOG.md").read_text()
    assert record(repo, 123, title="Renamed") == 0
    assert (repo / "docs/CHANGELOG.md").read_text() == before
    assert len(pr_log(repo)) == 2


def test_record_pr_flattens_title_and_allows_leading_dash(repo):
    record(repo, 5, title="-x  multi\nline")
    assert pr_log(repo)[0].startswith("- #5: [-x multi line](")


@pytest.mark.parametrize(
    "args",
    [
        ["--pr-number", "0"],
        ["--merged-at", "2026-13-01"],
        ["--merged-at", "16/12/2026"],
        ["--url", "http://insecure"],
        ["--url", "https://x/a)b"],
    ],
)
def test_record_pr_rejects_bad_input(repo, args):
    base = {
        "--pr-number": "1",
        "--title": "t",
        "--url": "https://github.com/o/r/pull/1",
        "--merged-at": "2026-12-16",
    }
    base[args[0]] = args[1]
    argv = ["--record-pr"] + [f"{k}={v}" for k, v in base.items()]
    assert run(repo, *argv) == 2
    assert pr_log(repo) == []


def test_record_pr_missing_markers(repo, capsys):
    (repo / "docs/CHANGELOG.md").write_text("# Changelog\n")
    assert record(repo, 1) == 2
    assert "PR-LOG" in capsys.readouterr().err


def test_record_pr_requires_all_fields(repo):
    with pytest.raises(SystemExit):
        run(repo, "--record-pr", "--pr-number", "1")


def test_real_repo_runs_from_any_cwd(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_indented_sub_checkboxes_are_not_cards():
    text = (
        "## Milestone 3: X\n\n- [ ] **M3-1** card\n  - [x] sub-step\n    - [ ] deeper\n"
    )
    assert sb.milestone_rows(text) == [("Milestone 3: X", 0, 1)]


def test_planned_milestone_status():
    assert sb.milestone_status(0, 3) == "planned"


def test_count_tests_ignores_strings_and_non_test_classes():
    source = '''
"""
def test_in_docstring():
    pass
"""
TEMPLATE = """def test_in_string(): pass"""


def test_real():
    pass


class TestThing:
    async def test_method(self):
        pass

    def helper(self):
        pass


class Helper:
    def test_not_collected(self):
        pass
'''
    assert sb.count_tests(source) == 2
    assert sb.count_tests("def test_broken(:\n") == 0


def test_zero_modules_renders_cleanly(repo):
    for path in (repo / "src").rglob("*.py"):
        path.unlink()
    run(repo)
    assert "0 modules. Lines are non-empty lines." in bible(repo)


@pytest.mark.parametrize("title", ["", "   ", "\n\t"])
def test_record_pr_empty_title_falls_back(repo, title):
    record(repo, 7, title=title)
    assert pr_log(repo)[0].startswith("- #7: [(untitled)](")


def test_record_pr_escapes_marker_in_title(repo):
    assert record(repo, 9, title="<!-- PR-LOG:END --> sneaky") == 0
    assert (repo / "docs/CHANGELOG.md").read_text().count("<!-- PR-LOG:END -->") == 1
    assert record(repo, 10) == 0
    assert len(pr_log(repo)) == 2


def test_pr_fields_need_record_pr(repo):
    with pytest.raises(SystemExit):
        run(repo, "--pr-number", "1")
