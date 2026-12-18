"""The runbook names every copy of the co-status tenant key (#80).

The ``co-index`` tenant's co-status key has three consumers on this host, and
each reads its own root-only copy: the check-in, ``STATUS_API_KEY`` in
``/etc/socraticode/status.env``; Provisioner's headroom sensor,
``/etc/cannobserv/disk-gc/checkin.key``; and the knob's patch-due check,
``/etc/patching-hosts/status-checkin.key`` (#77). Measured on 2026-12-18:
all three hold the same value. A rotation that misses one leaves that
consumer on the old key.

Until #80, ``deploy/README.md`` named two of the files, the third only the
knob's comment, and nothing said a rotation touches all three. So one
paragraph must name all three full paths and say a rotation replaces all
three. It must be that paragraph: the Read-only key section's "A rotation"
is Qdrant's key (D22), not this one.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = REPO_ROOT / "deploy" / "README.md"
CHECKIN = REPO_ROOT / "deploy" / "index-checkin.sh"
KNOB = REPO_ROOT / ".skills" / "patching-hosts"

STATUS_ENV = "/etc/socraticode/status.env"
DISK_GC_KEY = "/etc/cannobserv/disk-gc/checkin.key"
PATCH_DUE_KEY = "/etc/patching-hosts/status-checkin.key"
COPIES = (STATUS_ENV, DISK_GC_KEY, PATCH_DUE_KEY)

_ROTATION = re.compile(r"(?i)\brotation replaces all three\b")


def _paragraphs(text: str) -> list[str]:
    return [" ".join(block.replace("*", "").split()) for block in re.split(r"\n\s*\n", text)]


def _key_paragraphs(text: str) -> list[str]:
    return [p for p in _paragraphs(text) if all(path in p for path in COPIES)]


def test_runbook_names_every_copy():
    found = _key_paragraphs(RUNBOOK.read_text())
    assert found, f"no paragraph of deploy/README.md names all of {COPIES}"


def test_rotation_replaces_all_three():
    found = _key_paragraphs(RUNBOOK.read_text())
    assert any(_ROTATION.search(p) for p in found), (
        "the paragraph naming the tenant key's copies must say a rotation replaces all three"
    )


def test_read_only_key_rotation_is_not_enough():
    """Qdrant's read-only key's rotation sentence doesn't satisfy the guard."""
    assert not _ROTATION.search("A rotation takes the same steps, and touches no client.")


def test_paths_are_the_consumers_own():
    """The repo's own consumers read the paths the runbook names."""
    assert f". {STATUS_ENV}" in CHECKIN.read_text()
    assert PATCH_DUE_KEY in KNOB.read_text()
