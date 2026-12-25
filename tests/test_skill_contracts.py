"""Contract tests ensuring docs and skills strictly match actual V3 CLI commands and decisions schema."""

from __future__ import annotations

import re
from pathlib import Path

from hn_publisher.cli import main as hn_main
from ph_publisher.cli import main as ph_main

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_FILES = (
    REPO_ROOT / "AGENTS.md",
    REPO_ROOT / "docs" / "RUNBOOK.md",
    REPO_ROOT / "skills" / "publish-hacknews-codex" / "SKILL.md",
    REPO_ROOT / "skills" / "publish-hacknews-codex" / "references" / "recovery.md",
    REPO_ROOT / "skills" / "publish-producthunt-monthly" / "SKILL.md",
)

_PUBLISHER_CMD_RE = re.compile(r"[.\\/]*scripts[\\/]+publisher\.ps1\s+([a-z][a-z0-9-]*)")
_PH_CMD_RE = re.compile(r"[.\\/]*scripts[\\/]+ph2md\.ps1\s+([a-z][a-z0-9-]*)")
_STALE_POSITIONAL_RE = re.compile(r"publisher\.ps1\s+[a-z][a-z0-9-]*\s+hackernews\b")


def test_all_documented_cli_commands_exist_in_v3() -> None:
    hn_commands = set(hn_main.commands.keys())
    ph_commands = set(ph_main.commands.keys())
    missing: list[str] = []
    stale_positional: list[str] = []

    for doc in DOC_FILES:
        text = doc.read_text(encoding="utf-8")
        rel = doc.relative_to(REPO_ROOT).as_posix()
        for cmd in _PUBLISHER_CMD_RE.findall(text):
            if cmd not in hn_commands:
                missing.append(f"{rel}: publisher.ps1 {cmd}")
        for cmd in _PH_CMD_RE.findall(text):
            if cmd not in ph_commands:
                missing.append(f"{rel}: ph2md.ps1 {cmd}")
        for hit in _STALE_POSITIONAL_RE.findall(text):
            stale_positional.append(f"{rel}: {hit}")

    assert not missing, "Documented CLI commands missing from v3:\n" + "\n".join(missing)
    assert not stale_positional, "Stale v2 positional 'hackernews' arg found:\n" + "\n".join(stale_positional)


def test_decisions_log_entries_have_failure_mode_of_alternative() -> None:
    text = (REPO_ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    headings = re.findall(r"^### \d{4}-\d{2}-\d{2} — .+", text, re.MULTILINE)
    failure_modes = re.findall(r"^- Failure mode of alternative:.+", text, re.MULTILINE)
    assert len(headings) >= 4
    assert len(failure_modes) >= len(headings), (
        f"Expected >= {len(headings)} failure mode lines, found {len(failure_modes)}"
    )
