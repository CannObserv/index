"""The knob's ``patch-due`` line: patching-hosts' hourly patch-due check (#77).

The check runs from ``patching-hosts-due.service``, which the vendored skill's
``install-due.sh`` installs, not ``deploy/``: as with the disk GC, the units are
the skill's. It checks in to co-status's ``co-index-patch-due`` monitor
(CannObserv/status#207). These tests read the knob as text, since CI checks
out no submodules, and pin what ``install-due.sh`` would otherwise refuse
(skills/patching-hosts/references/knob.md, due.md).
"""

import re
from pathlib import Path

KNOB = Path(__file__).resolve().parents[2] / ".skills" / "patching-hosts"

# co-index-patch-due, tenant co-index: created disabled 2026-12-17 (status#207).
MONITOR = "01MA285QEEXAQXWX6ZH9G68NH9"
# The skill's own rule for the id (_knob-lib.sh: a ULID, no I, L, O or U).
ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
COMMENT = re.compile(r"(?:^|\s)#")
# A weekday or #N window (knob.md): a dated one never makes a run due.
WEEKDAY_WINDOW = re.compile(r"window (Mon|Tue|Wed|Thu|Fri|Sat|Sun)(#[1-5])? \d\d:\d\d-\d\d:\d\d")


def _lines() -> list[str]:
    """The knob's lines with comments and blanks dropped. ``#`` starts a
    comment only at a line's start or after whitespace (knob.md), so
    ``window Sun#2 …`` keeps its ``#2``."""
    out = []
    for raw in KNOB.read_text().splitlines():
        line = COMMENT.split(raw, maxsplit=1)[0].strip()
        if line:
            out.append(line)
    return out


def test_one_patch_due_line_names_the_monitor_with_the_defaults() -> None:
    """No key file or URL: the defaults, /etc/patching-hosts/status-checkin.key
    (where #77 put the tenant's key) and co-status at http://status:9000, the
    address index-checkin already reaches."""
    lines = [ln.split() for ln in _lines() if ln.split()[0] == "patch-due"]
    assert lines == [["patch-due", MONITOR]]
    assert ULID.fullmatch(MONITOR)


def test_the_line_is_in_the_global_lines() -> None:
    """This one-host knob keeps it in the global lines. knob.md also allows
    an exact ``[host co-index]`` section, but in a glob section it's a
    finding, and the host gets no check."""
    lines = _lines()
    first_section = next((i for i, ln in enumerate(lines) if ln.startswith("[")), len(lines))
    assert any(ln.split()[0] == "patch-due" for ln in lines[:first_section])


def test_the_knob_is_one_install_due_installs() -> None:
    """install-due.sh refuses a host that isn't ``scheduled`` or has no weekday
    or ``#N`` window; patch-due.sh reads such a knob as ``knob``, an alert."""
    lines = _lines()
    assert "posture scheduled" in lines
    assert any(WEEKDAY_WINDOW.fullmatch(ln) for ln in lines)


# The turn-on's docs (#77): the units are the skill's, so the repo's record of
# them is AGENTS.md's Infrastructure table and the runbook, beside the tenant
# key's paragraph (deploy/README.md), whose third copy the check reads.
REPO_ROOT = KNOB.parents[1]
AGENTS = REPO_ROOT / "AGENTS.md"
RUNBOOK = REPO_ROOT / "deploy" / "README.md"
TIMER = "patching-hosts-due.timer"
MONITOR_NAME = "co-index-patch-due"
PATCH_DUE_KEY = "/etc/patching-hosts/status-checkin.key"


def _infrastructure_rows() -> list[str]:
    """The rows of AGENTS.md's unit table, from its header to the first line
    that isn't a row."""
    lines = AGENTS.read_text().splitlines()
    start = lines.index("| Unit | What | Check |")
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(line)
    return rows


def _paragraphs(text: str) -> list[str]:
    return [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]


def test_agents_lists_the_timer_as_the_skills() -> None:
    """One row, naming the monitor it alerts on and install-due.sh, so nobody
    looks for its units in deploy/."""
    rows = [r for r in _infrastructure_rows() if r.startswith(f"| `{TIMER}` |")]
    assert len(rows) == 1, f"AGENTS.md's Infrastructure table needs one {TIMER} row"
    assert "install-due.sh" in rows[0]
    assert MONITOR_NAME in rows[0]


def test_runbook_entry_sits_beside_the_tenant_key_paragraph() -> None:
    """The entry names the timer, the installer, the monitor and its filing,
    and is the paragraph next to the one naming the key's three copies."""
    paragraphs = _paragraphs(RUNBOOK.read_text())
    key = next(i for i, p in enumerate(paragraphs) if PATCH_DUE_KEY in p and "three" in p)
    entries = [
        i
        for i, p in enumerate(paragraphs)
        if TIMER in p and "install-due.sh" in p and MONITOR_NAME in p and "status#207" in p
    ]
    assert entries, f"no runbook paragraph describes {TIMER}"
    assert any(abs(i - key) == 1 for i in entries), "the entry must sit beside the key paragraph"


def test_key_paragraph_names_patch_dues_journal() -> None:
    """A rotation is read on each consumer's next check-in; patch-due's is
    in its service's journal, now that it checks in."""
    paragraphs = _paragraphs(RUNBOOK.read_text())
    key = next(p for p in paragraphs if PATCH_DUE_KEY in p and "three" in p)
    assert "journalctl -u patching-hosts-due" in key
    assert "once #77 turns it on" not in key


def test_deploy_ships_no_patch_due_unit() -> None:
    """The units are install-due.sh's, rendered from the skill's assets:
    a copy in deploy/ would put them under test_installed.py's parity."""
    assert not list((REPO_ROOT / "deploy").glob("patching-hosts-due*"))
