"""The runbook's ``docker`` commands go through ``sudo`` (D20, #18).

D20 takes ``exedev`` out of group ``docker``: an operator's ``docker`` call
runs as root or fails at the socket. Every ``docker`` command in a code block
of the runbook (every doc of it, #104), a comment's included, is written
``sudo docker``.
Prose that names a command (``docker stop qdrant`` as an out-of-band
SIGTERM, say) describes a hazard and isn't checked.
"""

import re

from runbook import COLLECTOR, ENTRY, RUNBOOK_DOCS, STORE_OPERATIONS, name

BARE = re.compile(r"(?<!sudo )\bdocker [a-z]")


def _code_lines() -> list[tuple[str, int, str]]:
    lines = []
    for doc in RUNBOOK_DOCS:
        fenced = False
        for n, line in enumerate(doc.read_text().splitlines(), 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
            elif fenced:
                lines.append((name(doc), n, line))
    return lines


def test_every_doc_with_docker_commands_is_read() -> None:
    """The control, by doc: one of them alone would hide the others dropping out."""
    found = {doc for doc, _, line in _code_lines() if "docker " in line}
    assert found == {name(d) for d in (ENTRY, COLLECTOR, STORE_OPERATIONS)}


def test_every_docker_command_goes_through_sudo() -> None:
    bare = [f"{doc}:{n}: {line.strip()}" for doc, n, line in _code_lines() if BARE.search(line)]
    assert bare == []
