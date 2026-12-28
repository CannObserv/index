#!/usr/bin/env python3
"""#62: label the report's grep sample with TypeSafe Jev, an outside service.

Reads ``label-sample.csv`` (``usage_report.py --sample N``) from ``--out``
(default ``data/``). Two steps, the dry run first:

  uv run scripts/label_sample.py --dry-run
  set -a; . ./.env; set +a; uv run scripts/label_sample.py --send

``--dry-run`` builds the payload and sends nothing. It writes
``jev-payload.json``, every call that may leave, keyed ``c<row>`` with its
``id``, its searches ``s`` and its ``tags``, and ``jev-unsent.csv``
(``tool_use_id,why``), the calls held back. Read both before the send.

``--send`` rebuilds the payload and refuses unless it matches
``jev-payload.json``, so only what the dry run wrote can leave. It asks Jev
(model pinned, ``MODEL``) about every call in 5 shuffled orders, in requests
of at most 40 calls, and keeps a label only when all 5 votes agree. It writes
``jev-votes.csv`` and ``labels.csv`` (the sample's columns plus ``source``:
``jev``, or ``operator`` with the label blank, for split votes and unsent
calls). It never overwrites an existing ``labels.csv`` unless ``--force``.
The key comes from ``TYPESAFE_API_KEY`` in the environment only.

**What leaves the host, per call:** its patterns, each with its binary and
``-F``/``-w`` flags (a ``find``/``Glob`` pattern cut to its last path
segment), and the context tags in ``TAGS``, derived here. Never command text,
a search path, prompt text, a host or repo name, or the ``tool_use_id``.

Files are ``0600`` under ``0700`` and never written through a symlink. Exits 0;
1 when Jev fails or answers out of shape (nothing is written); 64 on a usage
error. Prints counts only. Stdlib only.
"""

import argparse
import csv
import http.client
import io
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage_report as ur  # noqa: E402

URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-1.14.0"  # pinned: an alias moves
ORDERS = 5  # Jev flips ~15% of labels on order alone (#37)
CHUNK = 40
SEED = 1000  # order n is shuffled by random.Random(SEED + n)
RETRIES = 5
MAX_WAIT = 60.0  # seconds: a longer retry-after waits this long
SAMPLE_FIELDS = ["tool_use_id", "host", "repo", "prompt_id", "tool", "call", "siblings", "label"]
VOTE_FIELDS = ["tool_use_id", "votes_exact", "votes_semantic", "jev", "source", "model"]

TASK = (
    "Each call is one or more code searches (binary: pattern; -F fixed string, -w word) "
    "an agent ran in a repo. Tags say what the agent did earlier. Classify each call's intent."
)
DEF = {
    "exact": "The caller already knows the literal text it wants (a message, log line, "
    "symbol, identifier, path, flag, or a value it just wrote) and is locating it.",
    "semantic": "The caller is guessing words for a concept or behaviour it wants to find "
    "(plain words, synonyms joined by |, English phrases); a semantic code search "
    "would have suited it better.",
}

# --- the tags: fixed phrases, derived on the host (meanings: docs/usage-report.md) ---

WRITES_FIRST = "writes first in same command"
AFTER_EDIT = "after a file edit"
AFTER_SEARCH = "after a semantic search"
TAGS = (WRITES_FIRST, AFTER_EDIT, AFTER_SEARCH)
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# Each editor's short options whose value may follow in the same word (``-e…``).
_IN_PLACE = {"sed": set("efl"), "perl": set("eEMmIxCFdD")}

# A pattern shaped like a credential stays home (#61: count by key shape).
_CREDENTIAL = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY"
)


class Unsent(Exception):
    """Why a call stays home: its text is jev-unsent.csv's ``why``."""


class SendError(Exception):
    pass


def _last_segment(glob: str) -> str:
    parts = [p for p in glob.split("/") if p and p != "**"]
    return parts[-1] if parts else glob


def _in_place(arg: str, valued: set) -> bool:
    """``-i`` alone or in a cluster (``perl -pi``, ``sed -Ei``), or ``--in-place``."""
    if arg.startswith("--"):
        return arg == "--in-place" or arg.startswith("--in-place=")
    if not arg.startswith("-"):
        return False
    for ch in arg[1:]:
        if ch == "i":
            return True
        if ch in valued:  # the rest of the word is its value
            return False
    return False


def _writes_first(cmd: str) -> bool:
    """A stage before the first search writes: a redirection to a file, ``tee``,
    an in-place edit, or a here-document (its body may write anything)."""
    for argv, index, stdin_file, out_file in ur._stages(ur._tokens(cmd) or []):
        if any(not s.filter for s in ur._stage_searches(argv, index, stdin_file)):
            return False  # a filter (grep reading a pipe) isn't the call's search
        if out_file or "<<" in argv:
            return True
        argv = ur._strip_prefix(argv)
        head = os.path.basename(argv[0]) if argv else ""
        if head == "tee":
            return True
        if head in _IN_PLACE and any(_in_place(a, _IN_PLACE[head]) for a in argv[1:]):
            return True
    return False


def _earlier(siblings: str) -> list[str]:
    """The calls before this one in its prompt, from ``_context``'s text."""
    parts = siblings.split(" ⏎ ")
    if parts.count("[this call]") != 1:
        raise Unsent("context unreadable")
    return parts[: parts.index("[this call]")]


def tags(row: dict) -> list[str]:
    earlier = _earlier(row["siblings"])
    names = [p.split(" ", 1)[0] for p in earlier]
    out = []
    if row["tool"] == "Bash" and _writes_first(row["call"]):
        out.append(WRITES_FIRST)
    if EDIT_TOOLS & set(names):
        out.append(AFTER_EDIT)
    if any(p.startswith("mcp_tool ") for p in earlier):  # an index call, by _context
        out.append(AFTER_SEARCH)
    return out


def searches(row: dict) -> list[list]:
    """[binary and flags, pattern] per search, as the report's classifier parses it."""
    tool, call = row["tool"], row["call"]
    if tool == "Grep":
        return [["grep", call]]
    if tool == "Glob":
        return [["glob", _last_segment(call)]]
    if tool != "Bash":
        raise Unsent("not a search tool")
    found = ur.bash_searches(call)
    if found is None:
        raise Unsent("does not lex")
    out = []
    for s in found:
        if s.filter:
            continue
        if s.bin == "find":
            out += [["find -name", _last_segment(g)] for g in s.globs] or [["find", None]]
            continue
        if s.pattern is None:
            raise Unsent("pattern from a file")
        flags = "".join(f for f, on in (("F", s.fixed), ("w", s.word)) if on)
        out.append([s.bin + (f" -{flags}" if flags else ""), s.pattern])
    if not out:
        raise Unsent("no search")
    return out


def _names(pattern: str, name: str) -> bool:
    return bool(name) and bool(
        re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", pattern, re.I)
    )


def item(row: dict) -> dict:
    pairs = searches(row)
    found = tags(row)
    patterns = [p for _, p in pairs if p]
    if any(_names(p, row["host"]) or _names(p, row["repo"]) for p in patterns):
        raise Unsent("names its host or repo")
    if any(_CREDENTIAL.search(p) for p in patterns):
        raise Unsent("credential-shaped")
    return {"id": row["tool_use_id"], "s": pairs, "tags": found}


def build(rows: list[dict]) -> tuple[dict, list[dict]]:
    items, unsent = {}, []
    for n, row in enumerate(rows):
        try:
            items[f"c{n}"] = item(row)
        except Unsent as why:
            unsent.append({"tool_use_id": row["tool_use_id"], "why": str(why)})
    return items, unsent


def payload_text(items: dict) -> str:
    return json.dumps(items, indent=1, ensure_ascii=False) + "\n"


def render(it: dict) -> str:
    """The only text of a call that leaves the host."""
    s = " ; ".join(f"{b}: {p!r}" for b, p in it["s"])
    return s + (f" [{', '.join(it['tags'])}]" if it["tags"] else "")


def requests(items: dict) -> list[tuple[int, dict]]:
    """(order, body) for every request the send makes, in order."""
    out = []
    for order in range(ORDERS):
        keys = list(items)
        random.Random(SEED + order).shuffle(keys)
        for i in range(0, len(keys), CHUNK):
            chunk = keys[i : i + CHUNK]
            state = {"task": TASK, "labels": DEF, "calls": {k: render(items[k]) for k in chunk}}
            questions = {
                k: {
                    "type": "choice",
                    "instructions": k,
                    "criteria": {"exact": None, "semantic": None},
                }
                for k in chunk
            }
            out.append((order, {"model": MODEL, "state": state, "questions": questions}))
    return out


# --- the send ------------------------------------------------------------------


def _wait(retry_after, attempt: int) -> float:
    """Seconds to wait: ``retry-after`` when it's a sane delay, else a backoff."""
    try:
        wait = float(retry_after)
    except (TypeError, ValueError):
        wait = -1.0
    return wait if 0 <= wait <= MAX_WAIT else (MAX_WAIT if wait > MAX_WAIT else 0.25 * 2**attempt)


def post(body: dict, key: str) -> dict:
    req = urllib.request.Request(
        URL,
        data=json.dumps(body, separators=(",", ":")).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 529) and attempt < RETRIES - 1:
                time.sleep(_wait((e.headers or {}).get("retry-after"), attempt))
                continue
            try:
                detail = e.read()[:300].decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - no body to show
                detail = ""
            raise SendError(f"HTTP {e.code}: {detail}".replace(key, "[key]")) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            raise SendError(f"{type(e).__name__}: {e}".replace(key, "[key]")) from None
    raise SendError("rate limited: retries exhausted")


def vote(items: dict, key: str) -> tuple[dict, int, int]:
    """Every call's 5 votes, the input tokens billed, and the requests made."""
    votes: dict[str, list[str]] = {k: [] for k in items}
    tokens = 0
    plan = requests(items)
    for _, body in plan:
        reply = post(body, key)
        try:
            if reply["model"] != MODEL:
                raise SendError(f"Jev answered as {reply['model']!r}, not the pinned {MODEL}")
            for k in body["questions"]:
                choice = reply["answers"][k]["choice"]
                if choice not in ur.LABELS:
                    raise SendError(f"{k}: {choice!r} is not exact or semantic")
                votes[k].append(choice)
            tokens += int(reply.get("usage", {}).get("input_tokens", 0))
        except (KeyError, TypeError, ValueError) as e:
            raise SendError(f"a reply out of shape: {type(e).__name__} {e}") from None
    return votes, tokens, len(plan)


def _csv_text(rows: list[dict], fields: list[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def _write(path: Path, text: str, *, exclusive: bool = False) -> None:
    with ur._private_writer(path, exclusive=exclusive) as fh:
        fh.write(text)


# --- the command ---------------------------------------------------------------


def _read_sample(path: Path) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            if not set(SAMPLE_FIELDS) <= set(reader.fieldnames or []):
                raise ur.Usage(f"{path}: needs the columns {', '.join(SAMPLE_FIELDS)}")
            return list(reader)
    except OSError as exc:
        raise ur.Usage(f"{path}: {exc} (write it with usage_report.py --sample N)") from exc


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ur.Usage(message)


def _parser() -> argparse.ArgumentParser:
    p = _Parser(
        description=__doc__.split("\n\n")[0],
        epilog="The key: TYPESAFE_API_KEY in the environment, for --send only.",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="write the payload; send nothing")
    mode.add_argument("--send", action="store_true", help="send the dry run's payload to Jev")
    p.add_argument("--out", type=Path, default=ur.REPO_ROOT / "data")
    p.add_argument("--force", action="store_true", help="overwrite an existing labels.csv")
    return p


def main(argv: list[str]) -> int:
    try:
        if os.geteuid() == 0:
            raise ur.Usage("refusing to run as root")
        args = _parser().parse_args(argv)
        out: Path = args.out
        rows = _read_sample(out / "label-sample.csv")
        items, unsent = build(rows)
        if args.dry_run:
            os.chmod(out, 0o700)
            try:
                _write(out / "jev-payload.json", payload_text(items))
                _write(out / "jev-unsent.csv", _csv_text(unsent, ["tool_use_id", "why"]))
            except OSError as exc:
                raise ur.Usage(f"can't write {out}: {exc}") from exc
            print(
                f"label_sample: {len(items)} calls → {out}/jev-payload.json, {len(unsent)} unsent "
                f"→ {out}/jev-unsent.csv; nothing sent. Read both, then --send."
            )
            return 0
        key = os.environ.get("TYPESAFE_API_KEY", "")
        if not key:
            raise ur.Usage("TYPESAFE_API_KEY is not set: load .env first")
        try:
            on_disk = (out / "jev-payload.json").read_text(encoding="utf-8")
        except OSError as exc:
            raise ur.Usage(f"no payload to send ({exc}): run --dry-run first") from exc
        if on_disk != payload_text(items):
            raise ur.Usage(
                "jev-payload.json doesn't match label-sample.csv: run --dry-run again, read it"
            )
        labels_path = out / "labels.csv"
        if labels_path.is_symlink():
            raise ur.Usage(f"{labels_path} is a symlink: refusing to write through it")
        if labels_path.exists() and not args.force:
            raise ur.Usage(f"{labels_path} exists: --force to overwrite it")
    except ur.Usage as exc:
        print(f"label_sample: {exc}", file=sys.stderr)
        return 64

    try:
        votes, tokens, made = vote(items, key)
    except SendError as exc:
        print(f"label_sample: Jev: {exc}; nothing written", file=sys.stderr)
        return 1

    by_id: dict[str, dict] = {}
    for k, v in votes.items():
        c = Counter(v)
        agreed = v[0] if len(set(v)) == 1 else ""
        by_id[items[k]["id"]] = {
            "tool_use_id": items[k]["id"],
            "votes_exact": c["exact"],
            "votes_semantic": c["semantic"],
            "jev": agreed,
            "source": "jev" if agreed else "operator",
            "model": MODEL,
        }
    labelled = []
    for row in rows:
        v = by_id.get(row["tool_use_id"])
        source = v["source"] if v else "operator"
        label = v["jev"] if v and source == "jev" else ""
        labelled.append({**{f: row[f] for f in SAMPLE_FIELDS}, "label": label, "source": source})
    try:
        _write(out / "jev-votes.csv", _csv_text(list(by_id.values()), VOTE_FIELDS))
        _write(
            labels_path,
            _csv_text(labelled, SAMPLE_FIELDS + ["source"]),
            exclusive=not args.force,
        )
    except OSError as exc:
        print(f"label_sample: can't write {out}: {exc}", file=sys.stderr)
        return 64
    sources = Counter(r["source"] for r in labelled)
    agreed = sum(1 for v in by_id.values() if v["jev"])
    print(
        f"label_sample: {MODEL}, {ORDERS} orders, {made} requests, {tokens} input tokens; "
        f"{agreed}/{len(by_id)} unanimous → {labels_path} "
        f"(jev {sources['jev']}, operator {sources['operator']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
