"""Work reaches ``main`` through a pull request merged on GitHub (#65).

**The knob.** ``.skills/merge_mode`` reads ``pr``, so ``shipping-work`` ships
in two passes and the skills refresh hook proposes its bump as one PR from
``skills/submodule-refresh``. Parsed as the hook and ``merge-mode.sh`` parse
it: whole-line ``#`` comments and blank lines ignored, exactly one word.

**No direct-push recipe.** A ruleset on ``main`` (no bypass) refuses a push
there, so a doc that still tells you to push by SHA, or says this repo merges
no PRs, sends the next landing into a refusal. The design record under
``docs/plans/`` is history, and isn't read here.

**The doctor after every pull** (#76). ``git pull`` doesn't move
``skills-vendor/``, so a merged refresh leaves the old submodule commit checked
out. Since gregoryfoster/skills#761 the doctor fast-forwards it, or says why it
can't, and the skill's post-merge pass runs it after the pull. Every ``git
pull`` these docs prescribe is followed by ``bash .skills/doctor.sh``, and none
still names #69's workaround as pending on #761. Exempt, on purpose:
``docs/installing-the-key.md``'s ``git -C ~/index pull``, a client's clone,
made without its submodules, where no doctor runs. ``_PULL`` passes it over
only because of ``-C``.

**Agents merge their own ships on green CI** (#72). ``.skills/pr_merge``
reads ``on-green``, under the same grammar as ``merge_mode``, so
``shipping-work``'s ``pr-merge.sh`` merges a ``pr``-mode ship once every check
on its head is green, and AGENTS.md names the knob. What stays an operator
merge is what no ``shipping-work`` ship lands: Dependabot's PRs, the hand
route in ``docs/dependabot.md``, and the skills hook's refresh PRs. Outside
``docs/dependabot.md``, which is that scope's own runbook, every clause that
says the operator merges must name one of them. ``docs/dependabot.md`` must
still say it, and say why ``pr_merge`` doesn't reach its PRs.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KNOB = REPO_ROOT / ".skills" / "merge_mode"
PR_MERGE = REPO_ROOT / ".skills" / "pr_merge"
DEPENDABOT_DOC = REPO_ROOT / "docs" / "dependabot.md"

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
# A pull these docs prescribe, and how soon the doctor must follow it (#76).
_PULL = re.compile(r"git pull\b")
_DOCTOR = "bash .skills/doctor.sh"
_DOCTOR_WITHIN = 100
# #69's workaround, worded as waiting on the upstream fix that has now shipped.
_PENDING_761 = re.compile(r"goes when gregoryfoster/skills#761 ships")
_RETIRED = ("straight to main", "merges no PRs", "no PRs merged on GitHub", "`main` is linear")
# Who merges: the operator, only for PRs no shipping-work ship lands (#72).
_OPERATOR_MERGES = re.compile(r"operator merges?\b", re.IGNORECASE)
_NOT_A_SHIP = ("Dependabot", "refresh PR", "hand route")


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


def test_pr_merge_is_on_green():
    assert PR_MERGE.is_file() and not PR_MERGE.is_symlink()
    assert _words(PR_MERGE.read_text()) == ["on-green"]


def test_agents_md_names_pr_merge():
    text = (REPO_ROOT / "AGENTS.md").read_text()
    assert "`.skills/pr_merge`" in text
    assert "pr-merge.sh" in text


def _clauses(text: str) -> list[str]:
    flat = " ".join(text.replace("*", "").split())
    return re.split(r"(?<=[.;])\s+", flat)


@pytest.mark.parametrize(
    "doc",
    [d for d in DOCS if d != DEPENDABOT_DOC],
    ids=lambda p: p.relative_to(REPO_ROOT).as_posix(),
)
def test_operator_merges_no_agent_ship(doc: Path):
    hits = [
        c
        for c in _clauses(doc.read_text())
        if _OPERATOR_MERGES.search(c) and not any(w in c for w in _NOT_A_SHIP)
    ]
    assert not hits, f"{doc.name} has the operator merging an agent's ship: {hits}"


def test_dependabot_doc_keeps_operator_merges():
    text = " ".join(DEPENDABOT_DOC.read_text().replace("*", "").split())
    assert "The operator merges, never an agent" in text
    assert "`.skills/pr_merge`" in text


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
def test_every_pull_runs_the_doctor(doc: Path):
    text = " ".join(doc.read_text().split())
    bare = [
        text[m.start() : m.start() + _DOCTOR_WITHIN]
        for m in _PULL.finditer(text)
        if _DOCTOR not in text[m.end() : m.start() + _DOCTOR_WITHIN]
    ]
    assert not bare, f"{doc.name}: a pull with no {_DOCTOR} after it: {bare}"
    assert not _PENDING_761.search(text), f"{doc.name} still waits on #761"


def test_docs_prescribe_a_pull():
    pulls = sum(len(_PULL.findall(d.read_text())) for d in DOCS)
    assert pulls >= 4, "the doctor guard checks nothing if no doc prescribes a pull"
