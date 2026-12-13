"""Work reaches ``main`` through a pull request merged on GitHub (#65).

**The knob.** ``.skills/merge_mode`` reads ``pr``, so ``shipping-work`` ships
in two passes and the skills refresh hook proposes its bump as one PR from
``skills/submodule-refresh``. Parsed as the hook and ``merge-mode.sh`` parse
it: whole-line ``#`` comments and blank lines ignored, exactly one word.

**No direct-push recipe.** A ruleset on ``main`` (no bypass) refuses a push
there, so a doc that still tells you to push by SHA, or says this repo merges
no PRs, sends the next landing into a refusal. The design record under
``docs/plans/`` is history, and isn't read here.

**A submodule update after every pull** (#69). The refresh lands as a PR, and
``git pull`` doesn't move ``skills-vendor/``, so the next ``.skills/doctor.sh``
rolls the tracked ``.skills/doctor.sh`` back to the old submodule's copy and
dirties the deploy checkout. Every ``git pull`` these docs prescribe is
followed by ``git submodule update``, and AGENTS.md says why once. Both go
when gregoryfoster/skills#761 ships, and so do these two tests. Exempt, on
purpose: ``docs/installing-the-key.md``'s ``git -C ~/index pull``, a client's
clone, made without its submodules, where the update is a no-op and no
doctor runs. ``_PULL`` passes it over only because of ``-C``.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB = REPO_ROOT / ".skills" / "merge_mode"

# Every doc an agent follows to land work, and the workflows' comments.
_DOCS_DIR = REPO_ROOT / "docs"
DOCS = sorted(
    [REPO_ROOT / "AGENTS.md"]
    + [p for p in _DOCS_DIR.rglob("*.md") if "plans" not in p.relative_to(_DOCS_DIR).parts]
    + list((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
)

# A push that moves main directly, by SHA or by branch name.
_PUSH_TO_MAIN = re.compile(r"git push\b[^\n`]*\s(?:\S*:)?(?:refs/heads/)?main\b")
# What the docs said while main moved only by direct pushes.
# A pull these docs prescribe, and how soon its submodule update must follow.
_PULL = re.compile(r"git pull\b")
_UPDATE = "git submodule update"
_UPDATE_WITHIN = 80
_UPSTREAM = "gregoryfoster/skills#761"
_RETIRED = ("straight to main", "merges no PRs", "no PRs merged on GitHub", "`main` is linear")


def _words(text: str) -> list[str]:
    words: list[str] = []
    for line in text.splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            words += parts
    return words


def test_knob_is_pr():
    assert KNOB.is_file() and not KNOB.is_symlink()
    assert _words(KNOB.read_text()) == ["pr"]


def test_docs_found():
    names = {p.relative_to(REPO_ROOT).as_posix() for p in DOCS}
    assert {"AGENTS.md", "docs/dependabot.md", ".github/workflows/ci.yml"} <= names
    assert not any(n.startswith("docs/plans/") for n in names)


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_no_direct_push_to_main(doc: Path):
    text = doc.read_text()
    hits = [m.group(0) for m in _PUSH_TO_MAIN.finditer(text)]
    hits += [s for s in _RETIRED if s in " ".join(text.split())]
    assert not hits, f"{doc.name} still lands by a direct push to main: {hits}"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_every_pull_updates_submodules(doc: Path):
    text = " ".join(doc.read_text().split())
    bare = [
        text[m.start() : m.start() + _UPDATE_WITHIN]
        for m in _PULL.finditer(text)
        if _UPDATE not in text[m.end() : m.start() + _UPDATE_WITHIN]
    ]
    assert not bare, f"{doc.name}: a pull with no {_UPDATE} after it: {bare}"


def test_agents_md_says_why_once():
    text = " ".join((REPO_ROOT / "AGENTS.md").read_text().split())
    assert text.count(_UPSTREAM) == 1, f"AGENTS.md should cite {_UPSTREAM} once"
