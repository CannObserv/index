# `co-index` runbook: the usage report

Part of the host runbook, [deploy/README.md](../deploy/README.md).

## Usage report

`scripts/usage_report.py` (#36) reads the collector's records and writes the
telemetry design's report (§ Report) to `data/` in the checkout. **It never
runs as root:** the read happens through `sudo` at the call, and the script
reads stdin. D21 stays as it is: no group, and no change to the directory's
mode.

```bash
sudo sh -c 'zstd -dcq /var/lib/otelcol/archive/events-*.jsonl.zst; cat /var/lib/otelcol/events-*-size.jsonl /var/lib/otelcol/events.jsonl' 2>/dev/null \
  | uv run scripts/usage_report.py -                # add --sample 120 for #37's sample
```

**Memory: about 3.5 KB a record, roughly 2.4 times the input** (measured
2026-11-27 on synthetic input: 80,000 records in 297 MB and 21 s). Ten VMs
over 90 days come to 0.8–1.25 million records ([Sizes](collector.md#sizes), #34), or 2.8–4.4 GB
of memory, on the host Qdrant and Ollama share, with about 5 GB available.
For a routine
read, pass `--since YYYY-MM-DD`: older records are dropped as they load. Run a
full read with `free -m` in hand.

**`data/` is git-ignored, `0700`, and each file is `0600`.** The design
accepts the output in the checkout. The real calls stay there: never commit,
post or quote them. Issue comments carry counts, shapes and timings only.
**The one exception is the labeller** (2026-12-05, #58): it receives each
sampled call's patterns with their flags, and context tags, from every
cohort repo, private ones included. Nothing else goes ("The
sample's labels", below). Each run rewrites every file it writes, refusing
to write through a symlink. It never touches `labels.csv`,
`ambiguous-labels.csv` or the `jev-*` files. `label-sample.csv` stays until
the next `--sample`.

| File | Holds | Text from the calls? |
|---|---|---|
| `report.md` | the summary: counts, classification beside the agreement line, efficiency, with the caveats | no |
| `counts.csv` | per host, repo and period: `measure`, `value`, including `codebase_search_linked_share` | no |
| `classification.csv` | grep-like calls by class, `rules` and `final` passes, `all` and per period | no |
| `efficiency_calls.csv`, `efficiency_requests.csv` | per call, by tool and class; per `prompt.id`, by path (index-only, grep-only, both, neither, and `unidentified` for a request with an `mcp_tool` call of unknown server) | no |
| `ambiguous.csv` | what the rules left ambiguous and no model label resolves, each with its `prompt.id`'s other calls | **yes** |
| `label-sample.csv` | `--sample N`: grep-like calls drawn by `--seed`, unlabelled, for the labeller | **yes** |
| `jev-payload.json` | `label_sample.py --dry-run`, not a run: what may go to the labeller | **yes**: patterns |
| `jev-unsent.csv` | `label_sample.py --dry-run`: calls held back, with why | no |
| `jev-votes.csv` | `label_sample.py --send`: the votes for each class per `tool_use_id`, Jev's label if unanimous, the model | no |
| `labels.csv` | `label_sample.py --send`: `label-sample.csv` labelled, plus `source` | **yes** |

**Read it this way:**
- **Periods** split at `docs/usage-markers.json`'s reach for the host or the
  repo ([convention](usage-markers.md)). If nothing reached a host and
  repo, that pair has a single period, `unsplit`.
- **The repo** is the client's `vcs.repository.name`. A record without one
  takes its VM's repo from `HOST_REPOS`, since a VM works on one repo (#108:
  `co-registrar`, `co-replicator` and `co-processor` had sent none by
  2026-12-29). The report counts what it filled, as `repo_filled` and in its
  opening lines. A record from a host the map doesn't know stays under `?`.
  Counts for those three VMs from before #108, sibling access above all,
  don't compare.
- **Sessions that search** (#110) has a row per host, repo and period, and one
  for all: the share of sessions that ran a `codebase_search`. In the counts
  it's `sessions`, `sessions:codebase_search`, `sessions:index` and
  `sessions:tool_search`. A session counts once, in the period it opened in,
  with its subagents' calls. One resumed after a marker still counts before
  it. `sessions:tool_search` is a `ToolSearch` of 71 or more input bytes, long
  enough to name a SocratiCode tool: the collector keeps no query, so it's an
  upper bound.
- **`across_files`** (#110) is the grep-like calls that search across files,
  by class. A call that searches only files it names is left out, since the
  index couldn't have replaced it. `find` and `Glob` are in. A Bash command
  counts once, as across files if any search in it is.
- **An index call** is `mcp_tool` naming SocratiCode's server in
  `tool_parameters`. An `mcp_tool` record without that shape is
  `mcp_unidentified`, and its period's `index_calls_floor` is 1. That's every
  MCP call before #54's install (2026-11-27T19:44:20Z). The boundary is in the
  code, by shape, and is no marker.
- **Bash.** Commands are read from `full_command`, or from `tool_input` when
  the 4096-byte cut breaks it. A `grep` or `rg` reading a pipe filters another
  command's output and counts as `bash_filter`, not as a look-alike.
- **A read sweep** is 3 or more Reads in one `prompt.id` before any search
  (`--sweep-reads`).
- **Look-alikes and follow-ups are split by class.** For example,
  `lookalike:bash_search:exact|semantic|ambiguous` and
  `followup:grep_after_search:<class>`. A total alone is no finding: an
  exact-string grep is correct use.
- **Sibling access is split by route** (`sibling:clone`, `sibling:fetch`,
  `sibling:read`), beside `codebase_search_linked`.
- **Agreement** sits on every `classification.csv` row, and beside each
  classification table in `report.md`. That section's heading reads
  "provisional" until a trend is established.
- **Subagents** share their parent's `prompt.id`, so their calls count
  under `subagent:` measures (`subagent:lookalike:grep_tool`, and so on).
  Sweeps and follow-ups are the main thread's. Paths and classes take
  every call.
- **A prompt that spans a marker** credits each follow-up to its grep's
  period, and a sweep to the period of the Read that completes it.
- **Classes.** Rules decide `exact` and `semantic`; the rest is `ambiguous`.
  The examples are in `tests/report/test_usage_report.py`, all synthetic. A
  plain word that isn't on the common-noun list (`COMMON`) stays ambiguous,
  since it may be the project's own term.

**The model pass is a file out and a file back,** with no API call:
1. The session reads `ambiguous.csv`.
2. It writes `ambiguous-labels.csv` with the columns `tool_use_id` and
   `label` (`exact` or `semantic`; other columns are ignored).
3. The next run folds the labels in.

**The sample's labels** (#37; amended 2026-12-05, #58: the design's
§ Report → Confidence; scripted by #62). TypeSafe Jev, an external service,
labels `label-sample.csv`, as the checkout's user, never as root:

```bash
# first, a report run with --sample N (above)
uv run scripts/label_sample.py --dry-run         # sends nothing
# read data/jev-payload.json and data/jev-unsent.csv
set -a; . ./.env; set +a
uv run scripts/label_sample.py --send            # --force replaces labels.csv
```

1. **The dry run** writes `jev-payload.json`, every call that may leave,
   and `jev-unsent.csv`, the calls held back with why. It needs no key.
   Per call, only this leaves:
   - its patterns, each with its binary and `-F`/`-w` flags (`grep -Fw`);
   - a `find` or `Glob` pattern cut to its last path segment;
   - its context tags, below.

   No command text, search path, prompt text, host or repo name, or
   `tool_use_id` goes. A call goes as `c<row>`. A pattern goes as written,
   whatever term or path fragment it holds.
2. **The send** rebuilds the payload and refuses unless it matches
   `jev-payload.json`, so only what the dry run wrote can leave.
   - It asks Jev, `jev-1.14.0` pinned (`MODEL`), about each call 5 times, in
     shuffled orders (seeded), at most 40 calls a request.
   - A reply naming another model fails the run.
   - A label is kept only where all 5 agree.
   - It writes `jev-votes.csv` and `labels.csv`: the sample's rows, plus
     `source`. That's `jev` for a unanimous label, or `operator` with the
     label blank, for split votes and unsent calls.
   - It won't replace an existing `labels.csv` without `--force`, and it
     checks before sending.
   - Jev or a reply out of shape exits 1, and nothing is written.

**The context tags** are derived on the host, from the call and from the
calls before it in its `prompt.id` (`siblings`):

| Tag | Means |
|---|---|
| `writes first in same command` | a stage before the call's first search writes: a redirection to a file (not `/dev/…`, not `2>&1`), `tee`, `sed -i`/`perl -i`, or a here-document, whose body may write anything. So the pattern may be text the command just wrote |
| `after a file edit` | an earlier call in the prompt is `Edit`, `Write`, `MultiEdit` or `NotebookEdit` |
| `after a semantic search` | an earlier call in the prompt went to the index |

**A call stays home** in `jev-unsent.csv`, labelled by the operator, with
its `why`:
- `does not lex`: Bash that doesn't lex;
- `no search`: only filters;
- `pattern from a file`: `grep -f`;
- `context unreadable`: `siblings` doesn't name `[this call]` once;
- `not a search tool`;
- `names its host or repo`: a pattern holds its row's host or repo name as
  a word, case ignored;
- `credential-shaped`: by key prefix.

The key is `TYPESAFE_API_KEY` in `.env`: never an argument, and never
printed. Private repos' calls go to Jev too (operator, 2026-12-05). Jev
allows 80 requests and 100,000 tokens a second, and its `429` is retried
after `retry-after`. #37's 120 calls took 41,400 input tokens over 5 orders.

**Agreement.** Every run then measures the whole classifier against those
labels:
- with a Wilson 95% interval;
- counting an ambiguous call that no model label has resolved as a
  disagreement.

A trend is established only when the lower bound reaches
`--agreement-threshold`: 0.80, which #37 kept (operator, 2026-12-03). A
session model never labels `labels.csv`. Jev does, so the agreement is
against Jev, not a human. No trend reads as established on it until a human
spot-check of Jev, or a human-labelled sample, is decided (#58).

Exits 0; 1 when no record was read (a refused `sudo` reads as none); 64 on a
usage error: a bad argument; a bad label, markers or cohort file; an input
file it can't read; an `--out` it can't write; or a run as root. A label file names each `tool_use_id` once, as `exact` or
`semantic`. A row with a blank label is skipped, and columns other than
`tool_use_id` and `label` are ignored. A BOM is fine.
