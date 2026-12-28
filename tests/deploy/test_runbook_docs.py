"""The runbook is one entry point and four task docs, and nothing points at a
section that moved out from under it (#104).

``deploy/README.md`` outgrew the per-doc budget, so four tasks moved to
``docs/``. Comments in installed files still say ``deploy/README.md,
"Backup"``: editing one is a host change, so they stay, and the entry point's
table takes each old name to its doc in one hop. That holds only while the
table is complete, so this checks it from both sides: against the docs'
headings, and against the pointers tracked files carry.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
from runbook import ENTRY, PART_OF, REPO_ROOT, RUNBOOK_DOCS, TASK_DOCS, name

#: A row of the entry point's table: the doc, then every name it answers to.
ROW = re.compile(r"^\| \[[^\]]+\]\(\.\./(docs/[a-z-]+\.md)\) \| (.+) \|$", re.M)
LINK = re.compile(r"\]\(([^)\s]+)\)")
#: ``deploy/README.md, "Backup"``, once comment markers and line ends are gone.
POINTER = re.compile(r'((?:deploy|docs)/[\w-]+\.md)`?, \\?"([^"\\]+)\\?"')


def _prose(text: str) -> str:
    """``text`` without its fenced blocks, whose ``#`` lines are comments."""
    kept, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            kept.append(line)
    return "\n".join(kept)


def _headings(doc: Path) -> list[str]:
    """``doc``'s headings below its title."""
    return re.findall(r"^#{2,} (.+)$", _prose(doc.read_text()), re.M)


def _anchors(doc: Path) -> set[str]:
    """GitHub's slugs for ``doc``'s headings."""
    titles = re.findall(r"^#+ (.+)$", _prose(doc.read_text()), re.M)
    return {re.sub(r"[^\w\- ]", "", t.lower()).replace(" ", "-") for t in titles}


def _table() -> dict[str, list[str]]:
    return {doc: re.findall(r'"([^"]+)"', names) for doc, names in ROW.findall(ENTRY.read_text())}


def test_every_task_doc_is_listed() -> None:
    """The rules that read the whole runbook read this list: a doc left out of
    it goes unchecked, in silence."""
    parts = [d for d in (REPO_ROOT / "docs").glob("*.md") if PART_OF in d.read_text()]
    assert sorted(parts) == sorted(TASK_DOCS)
    assert sorted(_table()) == sorted(name(d) for d in TASK_DOCS)


@pytest.mark.parametrize("doc", TASK_DOCS, ids=name)
def test_the_table_names_what_moved(doc: Path) -> None:
    """Every heading, and any other name only if the doc has it in bold."""
    named = _table()[name(doc)]
    assert set(_headings(doc)) - set(named) == set()
    text = doc.read_text()
    assert [n for n in set(named) - set(_headings(doc)) if f"**{n}" not in text] == []


def test_every_pointer_resolves() -> None:
    """A tracked file's ``deploy/README.md, "X"`` is a heading there, or in the
    table. One that names a task doc is among that doc's names in the table."""
    table = _table()
    known = {**table, name(ENTRY): [*_headings(ENTRY), *(n for ns in table.values() for n in ns)]}
    tracked = subprocess.run(
        ["git", "ls-files", "deploy", "scripts", "tests", "docs", ".skills", "AGENTS.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    found: list[tuple[str, str, str]] = []
    for path in tracked:
        file = REPO_ROOT / path
        if file == Path(__file__) or not file.is_file():
            continue
        flat = " ".join(re.sub(r"^\s*#+ ", "", ln) for ln in file.read_text().splitlines())
        found += [(path, *to) for to in POINTER.findall(" ".join(flat.split())) if to[0] in known]
    assert any(p.startswith("deploy/") for p, _, _ in found), "the control: installed files do"
    assert any(doc != name(ENTRY) for _, doc, _ in found), "the control: so do the new pointers"
    assert [f for f in found if f[2] not in known[f[1]]] == []


@pytest.mark.parametrize("doc", RUNBOOK_DOCS, ids=name)
def test_every_relative_link_resolves(doc: Path) -> None:
    dead = []
    for link in LINK.findall(_prose(doc.read_text())):
        if "://" in link:
            continue
        path, _, anchor = link.partition("#")
        to = (doc.parent / path).resolve() if path else doc
        if not to.exists() or (anchor and anchor not in _anchors(to)):
            dead.append(link)
    assert dead == []


@pytest.mark.parametrize("doc", TASK_DOCS, ids=name)
def test_agents_and_the_search_manifest_carry_it(doc: Path) -> None:
    assert f"]({name(doc)})" in (REPO_ROOT / "AGENTS.md").read_text()
    manifest = json.loads((REPO_ROOT / ".socraticodecontextartifacts.json").read_text())
    assert f"./{name(doc)}" in {a["path"] for a in manifest["artifacts"]}
