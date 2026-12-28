"""The host runbook's docs, shared by the tests that read it (#104).

``deploy/README.md`` is the entry point. Four task docs under ``docs/`` hold
the sections it outgrew, and its table names every heading they took. A rule
about the whole runbook reads ``RUNBOOK_DOCS``. A test of one section reads the
doc that holds it. ``test_runbook_docs.py`` fails if a doc is left out here.
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRY = REPO_ROOT / "deploy" / "README.md"
COLLECTOR = REPO_ROOT / "docs" / "collector.md"
PROVISIONING = REPO_ROOT / "docs" / "provisioning.md"
STORE_OPERATIONS = REPO_ROOT / "docs" / "store-operations.md"
USAGE_REPORT = REPO_ROOT / "docs" / "usage-report.md"

TASK_DOCS = [COLLECTOR, PROVISIONING, STORE_OPERATIONS, USAGE_REPORT]
RUNBOOK_DOCS = [ENTRY, *TASK_DOCS]
#: How each task doc opens: what makes a doc under ``docs/`` part of the runbook.
PART_OF = "Part of the host runbook, [deploy/README.md](../deploy/README.md)."


def name(doc: Path) -> str:
    return doc.relative_to(REPO_ROOT).as_posix()
