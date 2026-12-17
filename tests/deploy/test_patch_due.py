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
