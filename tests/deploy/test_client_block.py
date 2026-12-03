"""Drift tests for the client ``env`` block the pilot confirmed (#34).

**The runbook's block is the one cohort VMs copy.** Each VM pastes it into its
own ``~/.claude/settings.json`` (a repo can't carry ``OTEL_*`` exporters), so
a wrong value there is wrong on ten hosts at once, and nothing on this host
would notice: the collector only sees what arrives.

**It sends to the collector this repo runs.** The endpoint's port is the
receiver's in ``deploy/otelcol.yaml``, by the tailnet name ``index``: the
name the store's client configuration already gives Ollama
(``OLLAMA_URL=http://index:11434``, design record § Client configuration).
Only co-index's own resolution was checked (#34).

**It sends no content.** The prompt, response, tool-output and raw-body gates
stay unset: the collector would drop them, but only after they had crossed the
tailnet. The account-UUID opt-out was added in the pilot, so account IDs never
leave the client.

**It is the design's list plus that opt-out.** The design's § Clients names
the starting set; the pilot confirmed it and added one variable. A variable
added to either alone is drift.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "deploy" / "README.md"
DESIGN = REPO_ROOT / "docs" / "plans" / "2026-11-04-index-usage-telemetry-design.md"
OTELCOL = REPO_ROOT / "deploy" / "otelcol.yaml"

#: Added by the pilot (operator, 2026-11-23); the design's list lacks it.
PILOT_ADDED = {"OTEL_METRICS_INCLUDE_ACCOUNT_UUID": "false"}
#: Content gates: off by default, and never set by the block.
CONTENT_GATES = {
    "OTEL_LOG_USER_PROMPTS",
    "OTEL_LOG_ASSISTANT_RESPONSES",
    "OTEL_LOG_TOOL_CONTENT",
    "OTEL_LOG_RAW_API_BODIES",
}


def _section(text: str, heading: str) -> str:
    """The body of the markdown section headed exactly ``heading``."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(f"\n{heading}\n") + len(heading) + 2
    nxt = re.search(rf"^#{{1,{level}}} ", text[start:], re.MULTILINE)
    return text[start : start + nxt.start()] if nxt else text[start:]


def _runbook_block() -> dict[str, str]:
    """The ``env`` object in the runbook's one client block."""
    body = _section(README.read_text(), "### Clients")
    blocks = re.findall(r"```json\n(.*?)```", body, re.DOTALL)
    assert len(blocks) == 1, f"one json block under ### Clients, found {len(blocks)}"
    parsed = json.loads(blocks[0])
    assert list(parsed) == ["env"], "the block is a settings.json fragment: {'env': {...}}"
    return parsed["env"]


def _design_block() -> dict[str, str]:
    body = _section(DESIGN.read_text(), "### Clients")
    block = re.search(r"```\n(.*?)```", body, re.DOTALL).group(1)
    # A comment is whitespace then "#", the design's style: a "#" inside a value stays.
    pairs = (re.split(r"\s#", line)[0].strip() for line in block.splitlines())
    return dict(p.split("=", 1) for p in pairs if p)


def test_the_runbook_carries_one_client_block_of_strings():
    env = _runbook_block()
    assert env
    assert all(isinstance(v, str) for v in env.values()), "settings.json env values are strings"


def test_it_is_the_designs_list_plus_the_pilots_opt_out():
    assert _runbook_block() == {**_design_block(), **PILOT_ADDED}


def test_it_sends_to_this_repos_collector_by_tailnet_name():
    port = re.search(r"endpoint: [\d.]+:(\d+)", OTELCOL.read_text()).group(1)
    env = _runbook_block()
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == f"http://index:{port}"
    assert env["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"


def test_it_sends_no_content_and_no_account_ids():
    env = _runbook_block()
    assert not CONTENT_GATES & env.keys()
    assert env["OTEL_METRICS_INCLUDE_ACCOUNT_UUID"] == "false"
    assert env["CLAUDE_CODE_ENABLE_TELEMETRY"] == "1"


def test_it_names_the_vm_in_an_attribute_the_collector_keeps():
    env = _runbook_block()
    assert env["OTEL_RESOURCE_ATTRIBUTES"] == "cohort.host=<vm>"
    assert '"cohort.host"' in OTELCOL.read_text()
