"""Behaviour tests for scripts/label_sample.py, the sample's external labelling (#62).

#37 labelled the report's grep sample (``label-sample.csv``) with TypeSafe Jev,
an outside service, by hand. This step is now code:

- **the dry run** builds the payload from ``label-sample.csv`` and writes
  ``jev-payload.json`` and ``jev-unsent.csv``. It sends nothing and needs no key;
- **the send** asks Jev about each call in 5 shuffled orders, keeps a label only
  when all 5 agree, and writes ``jev-votes.csv`` and ``labels.csv``. It sends
  only what the dry run wrote, and the key comes from ``TYPESAFE_API_KEY`` only.

**What may leave the host, per call:** its patterns with their ``-F``/``-w``
flags, and host-derived context tags. Never command text, a search path, prompt
text, or a host or repo name.

Every row here is synthetic, and no test reaches the network: a guard below
refuses any socket connection, and the send goes through a fake ``urlopen``.
"""

import csv
import http.client
import importlib.util
import io
import json
import re
import socket
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "label_sample.py"
FIELDS = ["tool_use_id", "host", "repo", "prompt_id", "tool", "call", "siblings", "label"]
SEP = " ⏎ "
KEY = "ts-test-key-0123456789abcdef"


def _load():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("label_sample", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["label_sample"] = module
    spec.loader.exec_module(module)
    return module


ls = _load()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any socket connection fails the test: nothing here may reach the network."""

    def refuse(*args, **kwargs):
        raise AssertionError(f"a test reached for the network: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


# --- synthetic sample ----------------------------------------------------------

_seq = iter(range(1, 1_000_000))


def row(call: str, *, tool: str = "Bash", before=(), after=(), **kw) -> dict:
    """One label-sample.csv row; ``before``/``after`` are its siblings' parts."""
    n = next(_seq)
    siblings = SEP.join([*before, "[this call]", *after])
    base = {
        "tool_use_id": f"toolu_{n:04d}",
        "host": "co-alpha",
        "repo": "alpha",
        "prompt_id": f"prompt-{n}",
        "tool": tool,
        "call": call,
        "siblings": siblings,
        "label": "",
    }
    return {**base, **kw}


def write_sample(out: Path, rows: list[dict]) -> None:
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (out / "label-sample.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# --- a fake Jev ----------------------------------------------------------------


class FakeJev:
    """Records each request; answers by a rule, as Jev's systemone endpoint does.

    ``choose(n, key, text)`` gets the request's index ``n``: it is the order
    only while each order fits one request (40 calls or fewer)."""

    def __init__(self, choose=None, model=None, fail=None):
        self.requests: list[dict] = []
        self.choose = choose or (lambda n, key, text: "exact")
        self.model = model or ls.MODEL
        self.fail = fail  # a list of HTTPErrors to raise first

    def __call__(self, req, timeout=None):
        body = req.data
        self.requests.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "headers": {k.lower(): v for k, v in req.header_items()},
                "data": body,
            }
        )
        if self.fail:
            raise self.fail.pop(0)
        doc = json.loads(body)
        n = len(self.requests) - 1
        answers = {
            k: {"choice": self.choose(n, k, doc["state"]["calls"][k]), "confidence": 0.9}
            for k in doc["questions"]
        }
        reply = {"model": self.model, "answers": answers, "usage": {"input_tokens": 100}}
        return io.BytesIO(json.dumps(reply).encode())


@pytest.fixture
def jev(monkeypatch):
    fake = FakeJev()
    monkeypatch.setattr(ls.urllib.request, "urlopen", fake)
    monkeypatch.setattr(ls.time, "sleep", lambda s: None)
    monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
    return fake


def dry(out: Path) -> int:
    return ls.main(["--dry-run", "--out", str(out)])


def send(out: Path, *extra: str) -> int:
    return ls.main(["--send", "--out", str(out), *extra])


# --- the payload ---------------------------------------------------------------


def test_the_payload_holds_patterns_flags_and_tags_only(tmp_path, jev) -> None:
    rows = [
        row("cd /srv/alpha && grep -rn 'retry' src/ | head"),
        row("rg -Fw 'Thing.make(' lib/ tests/"),
        row("git -C /srv/alpha grep -e foo -e bar -- docs"),
        row("find /srv/alpha/src -name '*cache*.py' -type f"),
        row("retry|backoff", tool="Grep"),
        row("src/**/*.toml", tool="Glob"),
        row("grep -F -- '--flag' Makefile"),
    ]
    out = tmp_path / "data"
    write_sample(out, rows)
    assert dry(out) == 0
    payload = json.loads((out / "jev-payload.json").read_text())
    assert payload == {
        "c0": {"id": rows[0]["tool_use_id"], "s": [["grep", "retry"]], "tags": []},
        "c1": {"id": rows[1]["tool_use_id"], "s": [["rg -Fw", "Thing.make("]], "tags": []},
        "c2": {
            "id": rows[2]["tool_use_id"],
            "s": [["git grep", "foo"], ["git grep", "bar"]],
            "tags": [],
        },
        "c3": {"id": rows[3]["tool_use_id"], "s": [["find -name", "*cache*.py"]], "tags": []},
        "c4": {"id": rows[4]["tool_use_id"], "s": [["grep", "retry|backoff"]], "tags": []},
        "c5": {"id": rows[5]["tool_use_id"], "s": [["glob", "*.toml"]], "tags": []},
        "c6": {"id": rows[6]["tool_use_id"], "s": [["grep -F", "--flag"]], "tags": []},
    }
    assert read_csv(out / "jev-unsent.csv") == []
    assert jev.requests == []


def test_a_find_without_a_name_is_sent_as_find_alone(tmp_path, jev) -> None:
    out = tmp_path / "data"
    r = row("find /srv/alpha -type f -newer stamp")
    write_sample(out, [r])
    assert dry(out) == 0
    assert json.loads((out / "jev-payload.json").read_text())["c0"]["s"] == [["find", None]]


def test_the_payload_parses_as_the_report_does(tmp_path, jev) -> None:
    """The brief: one parser. The pairs are the report's own non-filter searches."""
    cmd = "grep -l 'a b' docs/*.md | xargs rg 'c|d' ; ls | grep -v tmp"
    out = tmp_path / "data"
    write_sample(out, [row(cmd)])
    assert dry(out) == 0
    pairs = json.loads((out / "jev-payload.json").read_text())["c0"]["s"]
    expect = [[s.bin, s.pattern] for s in ls.ur.bash_searches(cmd) if not s.filter]
    assert pairs == expect == [["grep", "a b"], ["rg", "c|d"]]


# --- the tags ------------------------------------------------------------------

WRITES = ls.WRITES_FIRST
EDIT = ls.AFTER_EDIT
SEARCH = ls.AFTER_SEARCH


def test_the_vocabulary_is_three_fixed_phrases() -> None:
    assert ls.TAGS == (
        "writes first in same command",
        "after a file edit",
        "after a semantic search",
    )


@pytest.mark.parametrize(
    "cmd,tagged",
    [
        ("echo 'x = 1' > conf.ini && grep -n 'x = 1' conf.ini", True),
        ("printf 'a\\n' >> notes.txt; rg -F 'a' notes.txt", True),
        ("make 2>&1 | tee build.log; grep -c ERROR build.log", True),
        ("sed -i 's/a/b/' f.txt && grep -n b f.txt", True),
        ("perl -i -pe 's/a/b/' f.txt; grep b f.txt", True),
        ("python3 - <<'EOF'\nopen('o.txt', 'w').write('hi')\nEOF\ngrep hi o.txt", True),
        ("make >/dev/null 2>&1; grep -rn TODO src", False),
        ("cd src && grep -rn TODO .", False),
        ("grep -rn TODO src > todo.txt", False),  # writes after its search
        ("sed -n '1,5p' f.txt; grep x f.txt", False),
        ("grep -rn TODO src <<< 'x'", False),
        ("ls | grep -v t; echo x > f; grep -rn x .", True),  # CR 2: a filter isn't a search
    ],
)
def test_writes_first_is_a_write_before_the_first_search(tmp_path, jev, cmd, tagged) -> None:
    out = tmp_path / "data"
    write_sample(out, [row(cmd)])
    assert dry(out) == 0
    tags = json.loads((out / "jev-payload.json").read_text())["c0"]["tags"]
    assert (WRITES in tags) is tagged, tags


@pytest.mark.parametrize(
    "before,after,expect",
    [
        (["Edit /srv/alpha/a.py"], [], [EDIT]),
        (["Write /srv/alpha/b.md"], [], [EDIT]),
        (["MultiEdit /srv/alpha/a.py"], [], [EDIT]),
        (["NotebookEdit /srv/alpha/n.ipynb"], [], [EDIT]),
        ([], ["Edit /srv/alpha/a.py"], []),
        (["Read /srv/alpha/a.py", "Bash ls"], [], []),
        (['mcp_tool codebase_search {"query":"how retries work"}'], [], [SEARCH]),
        (["mcp_tool codebase_symbol {}"], [], [SEARCH]),
        (["mcp_tool"], [], []),  # another MCP server: not the index
        ([], ['mcp_tool codebase_search {"query":"q"}'], []),
        (["Edit x", 'mcp_tool codebase_search {"query":"q"}'], [], [EDIT, SEARCH]),
    ],
)
def test_context_tags_come_from_earlier_calls_in_the_prompt(
    tmp_path, jev, before, after, expect
) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src", before=before, after=after)])
    assert dry(out) == 0
    assert json.loads((out / "jev-payload.json").read_text())["c0"]["tags"] == expect


def test_tags_keep_the_vocabularys_order(tmp_path, jev) -> None:
    out = tmp_path / "data"
    r = row(
        "echo x > f; grep x f",
        before=['mcp_tool codebase_search {"query":"q"}', "Edit f"],
    )
    write_sample(out, [r])
    assert dry(out) == 0
    assert json.loads((out / "jev-payload.json").read_text())["c0"]["tags"] == [
        WRITES,
        EDIT,
        SEARCH,
    ]


# --- what stays unsent ---------------------------------------------------------


@pytest.mark.parametrize(
    "kw,why",
    [
        ({"call": "grep -rn 'unclosed src"}, "does not lex"),
        ({"call": "ls -la | grep -v tmp"}, "no search"),
        ({"call": "grep -rf patterns.txt src"}, "pattern from a file"),
        ({"call": "grep -rn alpha_client src"}, "names its host or repo"),
        ({"call": "rg -n 'CO-ALPHA' deploy"}, "names its host or repo"),
        ({"call": "grep -rn ALPHA src"}, "names its host or repo"),
        ({"call": "x", "tool": "Glob"}, None),
        ({"call": "alpha/**/*.py", "tool": "Glob"}, None),  # the path is cut first
        ({"call": "grep -rn ghp_" + "A" * 36 + " src"}, "credential-shaped"),
        ({"call": "grep -rn x src", "siblings": "Bash ls"}, "context unreadable"),
        ({"call": "grep -rn x src", "siblings": "[this call] ⏎ [this call]"}, "context unreadable"),
        ({"call": "grep x", "tool": "Read"}, "not a search tool"),
    ],
)
def test_a_call_that_cant_go_as_the_rule_allows_stays_unsent(tmp_path, jev, kw, why) -> None:
    out = tmp_path / "data"
    r = {**row("grep -rn x src"), **kw}
    write_sample(out, [r])
    assert dry(out) == 0
    payload = json.loads((out / "jev-payload.json").read_text())
    unsent = read_csv(out / "jev-unsent.csv")
    if why is None:
        assert list(payload) == ["c0"] and unsent == []
    else:
        assert payload == {}
        assert unsent == [{"tool_use_id": r["tool_use_id"], "why": why}]


def test_an_unsent_call_keeps_its_place_in_the_numbering(tmp_path, jev) -> None:
    out = tmp_path / "data"
    rows = [row("grep a src"), row("ls | grep -v b"), row("grep c src")]
    write_sample(out, rows)
    assert dry(out) == 0
    payload = json.loads((out / "jev-payload.json").read_text())
    assert {k: v["id"] for k, v in payload.items()} == {
        "c0": rows[0]["tool_use_id"],
        "c2": rows[2]["tool_use_id"],
    }


# --- the dry run ---------------------------------------------------------------


def test_the_dry_run_sends_nothing_and_needs_no_key(tmp_path, jev, monkeypatch, capsys) -> None:
    monkeypatch.delenv("TYPESAFE_API_KEY")
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src"), row("ls | grep -v x")])
    called = []
    monkeypatch.setattr(ls, "post", lambda *a, **k: called.append(a))
    assert dry(out) == 0
    assert called == [] and jev.requests == []
    assert {p.name for p in out.iterdir()} == {
        "label-sample.csv",
        "jev-payload.json",
        "jev-unsent.csv",
    }
    printed = capsys.readouterr().out
    assert "1 calls" in printed and "1 unsent" in printed and "nothing sent" in printed
    assert "retry" not in printed


def test_its_files_are_0600_under_0700_and_never_written_through_a_link(tmp_path, jev) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    out.chmod(0o755)
    target = tmp_path / "elsewhere"
    target.write_text("untouched")
    (out / "jev-payload.json").symlink_to(target)
    assert dry(out) == 64
    assert target.read_text() == "untouched"
    (out / "jev-payload.json").unlink()
    assert dry(out) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in ("jev-payload.json", "jev-unsent.csv"):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600


def test_no_sample_is_a_usage_error(tmp_path, jev, capsys) -> None:
    assert dry(tmp_path / "data") == 64
    assert "label-sample.csv" in capsys.readouterr().err


def test_a_sample_missing_a_column_is_a_usage_error(tmp_path, jev) -> None:
    out = tmp_path / "data"
    out.mkdir()
    (out / "label-sample.csv").write_text("tool_use_id,call\nx,grep a\n")
    assert dry(out) == 64


def test_it_refuses_to_run_as_root(tmp_path, jev, monkeypatch, capsys) -> None:
    monkeypatch.setattr(ls.os, "geteuid", lambda: 0)
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 64
    assert "root" in capsys.readouterr().err
    assert not (out / "jev-payload.json").exists()


def test_one_mode_is_required(tmp_path, jev) -> None:
    assert ls.main(["--out", str(tmp_path)]) == 64
    assert ls.main(["--dry-run", "--send", "--out", str(tmp_path)]) == 64


def test_no_option_takes_the_key() -> None:
    res = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--help"], capture_output=True, text=True, check=True
    )
    assert "TYPESAFE_API_KEY" in res.stdout
    options = set(re.findall(r"--[a-z][a-z-]*", res.stdout))
    assert options == {"--help", "--dry-run", "--send", "--out", "--force"}


# --- what leaves the host ------------------------------------------------------

SECRET = {
    "host": "co-zulu-host",
    "repo": "zulu-repo",
    "prompt_id": "prompt-zulu-secret",
}


def test_what_leaves_is_the_rendered_pairs_and_tags_and_nothing_else(tmp_path, jev) -> None:
    """The proof the issue asks for: every byte sent, against the rule."""
    rows = [
        row(
            "cd /home/someone/zulu-repo/private && GH_TOKEN=s3cr3t grep -rnw "
            "'handle_retry' ./internal/billing | head -5",
            before=["Edit /home/someone/zulu-repo/private/x.py", "Bash cat /etc/zulu.conf"],
            after=["Bash rm -rf /home/someone/zulu-repo/private/tmp"],
            **SECRET,
        ),
        row("/home/someone/zulu-repo/**/*.sql", tool="Glob", **SECRET),
    ]
    out = tmp_path / "data"
    write_sample(out, rows)
    assert dry(out) == 0
    assert send(out) == 0
    assert len(jev.requests) == ls.ORDERS  # 2 calls: one chunk per order
    for req in jev.requests:
        assert req["url"] == "https://api.typesafe.ai/v1/systemone"
        assert req["method"] == "POST"
        assert req["headers"]["authorization"] == f"Bearer {KEY}"
        assert req["headers"]["content-type"] == "application/json"
        text = req["data"].decode()
        for leak in (
            "home",
            "someone",
            "zulu",
            "private",
            "internal",
            "billing",
            "GH_TOKEN",
            "s3cr3t",
            "head",
            "/etc",
            "toolu_",
            "prompt",
            KEY,
        ):
            assert leak not in text, leak
        doc = json.loads(text)
        assert set(doc) == {"model", "state", "questions"}
        assert doc["model"] == "jev-1.14.0"
        assert set(doc["state"]) == {"task", "labels", "calls"}
        assert doc["state"]["task"] == ls.TASK
        assert doc["state"]["labels"] == ls.DEF
        assert doc["state"]["calls"] == {
            "c0": "grep -w: 'handle_retry' [after a file edit]",
            "c1": "glob: '*.sql'",
        }
        assert doc["questions"] == {
            k: {"type": "choice", "instructions": k, "criteria": {"exact": None, "semantic": None}}
            for k in ("c0", "c1")
        }


def test_the_send_sends_only_what_the_dry_run_wrote(tmp_path, jev, capsys) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert send(out) == 64  # no dry run yet
    assert "--dry-run" in capsys.readouterr().err
    assert dry(out) == 0
    write_sample(out, [row("grep -rn retry src"), row("grep -rn other src")])
    assert send(out) == 64  # the sample changed since
    assert dry(out) == 0
    payload = out / "jev-payload.json"
    payload.write_text(payload.read_text().replace("retry", "edited"))
    assert send(out) == 64  # the payload was edited
    assert jev.requests == []


# --- the key -------------------------------------------------------------------


def test_without_the_key_the_send_stops_before_any_request(
    tmp_path, jev, monkeypatch, capsys
) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    monkeypatch.delenv("TYPESAFE_API_KEY")
    assert send(out) == 64
    assert "TYPESAFE_API_KEY" in capsys.readouterr().err
    assert jev.requests == []


def test_an_api_error_never_shows_the_key(tmp_path, jev, capsys) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    echo = f'{{"error": "bad key Bearer {KEY}"}}'.encode()
    jev.fail = [
        urllib.error.HTTPError(ls.URL, 401, "Unauthorized", {}, io.BytesIO(echo)),
    ]
    assert send(out) == 1
    seen = capsys.readouterr()
    assert "401" in seen.err
    assert KEY not in seen.out + seen.err
    assert not (out / "labels.csv").exists() and not (out / "jev-votes.csv").exists()


def test_a_network_error_never_shows_the_key(tmp_path, jev, capsys) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    jev.fail = [urllib.error.URLError(f"refused {KEY}")]
    assert send(out) == 1
    seen = capsys.readouterr()
    assert KEY not in seen.out + seen.err


@pytest.mark.parametrize(
    "header,wait",
    [("Wed, 21 Oct 2026 07:28:00 GMT", 0.25), ("86400", 60.0), ("-5", 0.25), ("nan", 0.25)],
)
def test_a_retry_after_that_isnt_a_sane_delay_backs_off_instead(
    tmp_path, jev, monkeypatch, header, wait
) -> None:
    """CR 1: an HTTP-date crashed the send; a huge delay would hang it."""
    waits = []
    monkeypatch.setattr(ls.time, "sleep", waits.append)
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    jev.fail = [urllib.error.HTTPError(ls.URL, 429, "Too Many", {"retry-after": header}, None)]
    assert send(out) == 0
    assert waits == [wait]


def test_a_broken_response_fails_cleanly(tmp_path, jev, capsys) -> None:
    """CR 4: http.client's own errors aren't OSError, and escaped as a traceback."""
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    jev.fail = [http.client.IncompleteRead(b"{")]
    assert send(out) == 1
    assert "nothing written" in capsys.readouterr().err
    assert not (out / "labels.csv").exists()


def test_a_rate_limit_is_retried_after_its_wait(tmp_path, jev, monkeypatch) -> None:
    waits = []
    monkeypatch.setattr(ls.time, "sleep", waits.append)
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    jev.fail = [urllib.error.HTTPError(ls.URL, 429, "Too Many", {"retry-after": "2"}, None)]
    assert send(out) == 0
    assert waits == [2.0]
    assert len(jev.requests) == ls.ORDERS + 1


# --- the votes -----------------------------------------------------------------


def _five(n: int) -> list[dict]:
    return [row(f"grep -rn pattern{i} src") for i in range(n)]


def test_each_call_is_asked_in_five_shuffled_orders_of_at_most_40(tmp_path, jev) -> None:
    out = tmp_path / "data"
    rows = _five(90)
    write_sample(out, rows)
    assert dry(out) == 0
    assert send(out) == 0
    assert len(jev.requests) == 5 * 3  # 40 + 40 + 10 per order
    orders = []
    for i in range(5):
        keys = []
        for req in jev.requests[i * 3 : i * 3 + 3]:
            calls = json.loads(req["data"])["state"]["calls"]
            assert len(calls) <= 40
            keys += list(calls)
        assert sorted(keys) == sorted(f"c{n}" for n in range(90))
        orders.append(keys)
    assert len({tuple(o) for o in orders}) == 5  # every order differs


def test_the_orders_are_seeded(tmp_path, monkeypatch) -> None:
    global _seq
    runs = []
    for _ in range(2):
        fake = FakeJev()
        monkeypatch.setattr(ls.urllib.request, "urlopen", fake)
        monkeypatch.setenv("TYPESAFE_API_KEY", KEY)
        out = tmp_path / f"d{len(runs)}"
        _seq = iter(range(1, 1_000_000))
        write_sample(out, _five(50))
        assert dry(out) == 0
        assert send(out) == 0
        runs.append([list(json.loads(r["data"])["state"]["calls"]) for r in fake.requests])
    assert runs[0] == runs[1]


def test_a_label_is_kept_only_when_all_five_agree(tmp_path, jev, capsys) -> None:
    rows = _five(3) + [row("ls | grep -v x")]
    split = "pattern1"

    def choose(n, key, text):  # one request per order here
        if split in text:
            return "semantic" if n == 4 else "exact"
        return "semantic" if "pattern2" in text else "exact"

    jev.choose = choose
    out = tmp_path / "data"
    write_sample(out, rows)
    assert dry(out) == 0
    assert send(out) == 0
    votes = read_csv(out / "jev-votes.csv")
    assert list(votes[0]) == [
        "tool_use_id",
        "votes_exact",
        "votes_semantic",
        "jev",
        "source",
        "model",
    ]
    assert [(v["votes_exact"], v["votes_semantic"], v["jev"], v["source"]) for v in votes] == [
        ("5", "0", "exact", "jev"),
        ("4", "1", "", "operator"),
        ("0", "5", "semantic", "jev"),
    ]
    assert {v["model"] for v in votes} == {"jev-1.14.0"}
    labels = read_csv(out / "labels.csv")
    assert list(labels[0]) == FIELDS + ["source"]
    assert [(r["tool_use_id"], r["label"], r["source"]) for r in labels] == [
        (rows[0]["tool_use_id"], "exact", "jev"),
        (rows[1]["tool_use_id"], "", "operator"),
        (rows[2]["tool_use_id"], "semantic", "jev"),
        (rows[3]["tool_use_id"], "", "operator"),  # unsent
    ]
    assert [r["call"] for r in labels] == [r["call"] for r in rows]
    for name in ("labels.csv", "jev-votes.csv"):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600
    printed = capsys.readouterr().out
    assert "pattern" not in printed and "2/3 unanimous" in printed


def test_the_report_reads_the_labels_it_writes(tmp_path, jev) -> None:
    out = tmp_path / "data"
    rows = _five(2)
    write_sample(out, rows)
    assert dry(out) == 0
    assert send(out) == 0
    assert ls.ur.read_labels(out / "labels.csv") == {r["tool_use_id"]: "exact" for r in rows}


def test_a_reply_from_another_model_fails_the_run(tmp_path, jev, capsys) -> None:
    jev.model = "jev-1.15.0"
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    assert send(out) == 1
    assert "jev-1.15.0" in capsys.readouterr().err
    assert not (out / "labels.csv").exists()


def test_a_reply_without_a_label_fails_the_run(tmp_path, jev) -> None:
    jev.choose = lambda n, key, text: "maybe"
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    assert send(out) == 1
    assert not (out / "labels.csv").exists()


# --- labels.csv is never overwritten unasked --------------------------------------


def test_an_existing_labels_file_stops_the_send_before_any_request(tmp_path, jev, capsys) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    (out / "labels.csv").write_text("hand labels\n")
    assert send(out) == 64
    assert "--force" in capsys.readouterr().err
    assert jev.requests == []
    assert (out / "labels.csv").read_text() == "hand labels\n"
    assert send(out, "--force") == 0
    assert read_csv(out / "labels.csv")[0]["source"] == "jev"


def test_labels_are_never_written_through_a_link_even_forced(tmp_path, jev) -> None:
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    assert dry(out) == 0
    target = tmp_path / "elsewhere"
    target.write_text("untouched")
    (out / "labels.csv").symlink_to(target)
    assert send(out, "--force") == 64
    assert target.read_text() == "untouched"
    assert jev.requests == []


# --- the command line ----------------------------------------------------------


def test_the_dry_run_runs_as_a_command(tmp_path) -> None:
    """The documented command, as a subprocess; any request would hit a dead proxy."""
    out = tmp_path / "data"
    write_sample(out, [row("grep -rn retry src")])
    env = {"PATH": "/usr/bin:/bin", "https_proxy": "http://127.0.0.1:9", "no_proxy": ""}
    res = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--dry-run", "--out", str(out)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert json.loads((out / "jev-payload.json").read_text())["c0"]["s"] == [["grep", "retry"]]


@pytest.mark.parametrize(
    "cmd,tagged",
    [
        ("perl -pi -e 's/a/b/' f.txt; grep b f.txt", True),
        ("sed -Ei 's/a+/b/' f.txt && grep b f.txt", True),
        ("sed -E 's/i/b/' f.txt; grep b f.txt", False),
        ("sed -n -e 's/a/b/p' f.txt; grep b f.txt", False),
        ("perl -Ilib -Mstrict -e 'print 1' > /dev/null; grep b f.txt", False),  # values
    ],
)
def test_an_in_place_edit_in_an_option_cluster_writes(tmp_path, jev, cmd, tagged) -> None:
    """CR 3: only a leading -i counted, so perl -pi and sed -Ei were missed."""
    out = tmp_path / "data"
    write_sample(out, [row(cmd)])
    assert dry(out) == 0
    tags = json.loads((out / "jev-payload.json").read_text())["c0"]["tags"]
    assert (WRITES in tags) is tagged, tags
