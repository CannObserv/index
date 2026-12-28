# co-index — Agent Guidelines

Be terse. Prefer fragments over full sentences. Skip filler and preamble. Lead with the answer or action.

## Project Overview

Deploy surface and operator tooling for **`co-index`**, the cohort's shared SocratiCode store: Qdrant (:6333, TLS, API key) and Ollama (:11434) on one VM, used by every cohort repo's `codebase_search`. Since D21 it also receives the cohort's Claude Code telemetry: an OpenTelemetry Collector (:4318, no auth).

**Nothing on a production path depends on it** (D9). An outage degrades search on the cohort's VMs and stops no service.

Moved out of CannObserv/notifier with history (notifier#90, #1). **A bare `#N` in history before that move, or `notifier#N` anywhere, is a notifier issue.** From here on, `#N` means this repo.

Design record, with every decision (D0–D23): [docs/plans/2026-09-11-shared-qdrant-vm-design.md](docs/plans/2026-09-11-shared-qdrant-vm-design.md). Host runbook: [deploy/README.md](deploy/README.md), with [provisioning and TLS](docs/provisioning.md), the [collector](docs/collector.md), [store operations](docs/store-operations.md) (backup, engine change, Qdrant upgrade) and the [usage report](docs/usage-report.md).

<!-- BEGIN socraticode-policy -->
## Code Exploration Policy

SocratiCode is the preferred semantic-search tool here once indexed (manifest
`.socraticodecontextartifacts.json`). Its MCP tools are **deferred** — schemas
load only after the `ToolSearch` prefetch that
`.claude/hooks/socraticode-reminder.sh` prints each session.

**Negative rule.** Use SocratiCode MCP tools first for semantic questions
("where is X", "how does Y work", "what depends on Z"). Reach for `grep`/`rg`
only on exact strings (error messages, log lines, known symbols). Reserve the
Explore subagent for path-pattern walks, not semantic search.

> **The dependency graph here is LOW-YIELD** — 2 edges across 34
> files, 69.7% unresolved (2026-11-07). `codebase_graph_query`,
> `codebase_impact` and `codebase_flow` answer empty rather than erroring, so
> **treat empty graph output as tool failure, not as absence** — "No dependency
> information found" means the resolver failed, never that nothing depends on
> the file. Use `rg -n 'from <module> import|import <module>|<script>\.sh'` instead:
> most of this repo is shell, which calls scripts by name.

| Goal | Tool |
|------|------|
| Where is X defined / how does Y work / what touches Z | `codebase_search` |
| Exact string or regex (errors, log lines, known symbols) | `grep` / `rg` |
| Imports/dependents of a file · blast radius of a change | `grep` / `rg` — graph low-yield |

Full tool table, prefetch hook, per-tool guidance: [`docs/SOCRATICODE.md`](docs/SOCRATICODE.md).
<!-- END socraticode-policy -->

## Development Methodology

TDD required. Red → Green → Refactor. No production code without a failing test first.

## Environment & Tooling

Python ≥3.12, uv ≥0.13.5 (`required-version`, #25), pytest, ruff. No Python package: the tests drive shell scripts as subprocesses. `test_otelcol_pipeline.py` (D21) and `test_qdrant_backup_restore.py` (D23) also run the pinned images: they need Docker, passwordless `sudo` and `zstd`, pull each image once, and fail rather than skip on `co-index` and in CI.

`pre-commit` runs ruff only, never pytest. Only CI (`.github/workflows/ci.yml`: `attest`, `lint`, `test`) proves correctness. For a PR whose head was shipped through `push.sh` (`gate/local` = `success`, #50), `test` skips on the PR run. The merge commit carries no status, so `main`'s push run runs `test` on a runner after every merge.

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pre-commit install   # once per clone
```

## Layout

| Path | Role |
|---|---|
| `deploy/` | Everything installed on `co-index`: `qdrant.service`/`qdrant-run.sh`, `ollama.service`/`ollama-run.sh`/`ollama-slim/`, `qdrant-cert-renew.*` (D14), `qdrant-backup.*` (D23), `index-checkin.*` (D10/D16) with `engine-fingerprint.*` (D19) and `link-check.py` over `cohort.json`, the cohort's one repo list (#38), `tailnet-bind.sh` (D3), `setup.sh.template` (first boot); the collector's `otelcol.service`/`otelcol-run.sh`/`otelcol.yaml` and `otelcol-retention.*` (D21); for patching (#9), `index-inflight.sh`, `qdrant-recovery.sh`, `apt-preferences.d/tailscale`; Node's apt source and pins (D20) |
| `.skills/patching-hosts` | The `patching-hosts` knob: windows, quiet ranges, services, health, in-flight gate, Tailscale and NodeSource origins. `datastore qdrant` and `backup`: `recovery-point.sh` counts Qdrant's collections, then starts `qdrant-backup.service` for the snapshot (D23). `recovery`: `qdrant-recovery.sh query`, as `exedev`, through the read-only key (D22). `patch-due`: co-status's `co-index-patch-due` (#77). `qdrant-recovery.sh` is for the steps the skill doesn't run, plus `check` after a step |
| `.skills/attest-local-gate` | `on` (#50): `shipping-work`'s `push.sh` runs `scripts/pre-ship.sh` on the clean, committed tree, pushes, and posts `gate/local` = `success` on the SHA. Read from the commit |
| `.skills/merge_mode` | `pr` (#65): work reaches `main` only by a PR merged on GitHub ("Landing"). Read from the primary checkout by `shipping-work` and the skills refresh hook. |
| `.skills/pr_merge` | `on-green` (#72): `shipping-work`'s `pr-merge.sh` merges the agent's own `pr`-mode ship once every check on its head is green, then the skill runs the post-merge pass (gregoryfoster/skills#760). Dependabot's and the refresh hook's PRs stay operator merges |
| `scripts/install_qdrant_key.sh` | Installs the store's single API key into a *client* repo's `.claude/settings.local.json`. Key on stdin only, atomic 0600 write, refuses a target git would commit |
| `scripts/qdrant-ro-key.sh` | Mints and rotates Qdrant's read-only key (D22, #40): `qdrant.env` and `/etc/socraticode/qdrant-ro.key` (`0640 root:qdrant-ro`), for `qdrant-recovery.sh query` as the knob user. Root, run from the checkout. Takes effect at Qdrant's next restart: in a window |
| `scripts/reembed.py` | Re-embeds the store from its own payloads on an engine change (D19, #11). `--dry-run` is the gate and the drift check; `--apply` rewrites `dense` only. Procedure: docs/store-operations.md |
| `scripts/nodesource.sh` | Installs Node from NodeSource (`install`, root, fingerprint-checked key) and checks the host against `deploy/` (`check`). Refuses while `exedev` is in group `docker` (D20). Run from the checkout |
| `scripts/pre-ship.sh` | `shipping-work`'s gate (#3): CI's steps, in CI's order, stops at the first failure. Dev-only |
| `scripts/usage_report.py` | Usage report (#36), never as root; [markers](docs/usage-markers.md) (#35). Runbook: docs/usage-report.md |
| `scripts/label_sample.py` | Labels the report's sample with TypeSafe Jev (#62), the repo's one outside call: `--dry-run` writes what may leave and sends nothing, `--send` sends only that. Runbook: docs/usage-report.md |
| `tests/deploy/`, `tests/report/` | Behaviour and drift tests for the above |
| `.socraticode.json`, `.socraticodeignore`, `.socraticodecontextartifacts.json` | This repo's own SocratiCode client (D20, #18): `projectId: index`, no linked projects, the store's `env` block and the pin in `.claude/settings.json`. Guarded by `tests/ci/test_socraticode_config.py` |
| `.github/dependabot.yml` | `github-actions` + `uv` (dev group), weekly, 7-day cooldown (#23). PRs merge on GitHub like any other, after a runner `test`: [docs/dependabot.md](docs/dependabot.md) |
| `tests/ci/` | Guards: the Dependabot config, where CI and clones get uv (`test_uv_source.py`), the attestation's CI side (`test_ci_attestation.py`: every trigger, attested or not), the PR-only landing (`test_merge_mode.py`). `test_dependabot.py` is the `adopting-dependabot` asset: edit its ADAPT block only |

**Clients run `install_qdrant_key.sh` from a read-only clone of this repo** (public, no credential), never a copy: its tests pin exactly the properties a copy loses first. Procedure, and rotation: [docs/installing-the-key.md](docs/installing-the-key.md).

## Infrastructure

exe.dev VM `co-index` (`pdx`, 2 vCPU / 8 GB / 30 GB, proxy `private`), tailnet node `index`, `tag:index`. Clients reach `https://index.taild0fb76.ts.net:6333`. The short name fails TLS verification (D14).

| Unit | What | Check |
|---|---|---|
| `qdrant.service` | Docker, bound to the tailnet address only (D3) | collections + point counts |
| `ollama.service` | Docker, slim CPU image, `nomic-embed-text` (D5, D7) | `/api/tags` |
| `otelcol.service` | Docker, `otelcol-contrib` pinned by digest, OTLP/HTTP `:4318` on the tailnet address only; allowlisted JSONL in `/var/lib/otelcol`, root-only (D21) | the knob's `health` line; `otel:collector`, `otel:write`, `otel:memory` |
| `otelcol-retention.timer` | daily 03:30 UTC: zstd, 90-day prune, 1 GiB cap | `sudo journalctl -u otelcol-retention`; `otel:retention` |
| `qdrant-cert-renew.timer` | weekly, `Persistent=true` | `systemctl list-timers` |
| `qdrant-backup.timer` | Sundays 06:30 UTC: a full snapshot to Cloud Storage, kept 14 days (D23) | `sudo journalctl -u qdrant-backup`; `co-index-backup` alerts |
| `index-checkin.timer` | every 10 min → co-status's dead-man's timer (CannObserv/status) | a missed check-in alerts there |
| `cannobserv-disk-gc.timer` | the cohort disk GC, daily 05:15 UTC (#16). Provisioner's, installed by the `maintaining-host-disk` skill, not from `deploy/` | `sudo journalctl -u cannobserv-disk-gc` |
| `cannobserv-disk-headroom.timer` | every 10 min, `/` at 85/80 → `co-index-disk-headroom` (CannObserv/status#72) | a missed check-in alerts there |
| `patching-hosts-due.timer` | hourly, the knob's `patch-due` check (#77). The skill's, from `install-due.sh`, not `deploy/` | `co-index-patch-due` (CannObserv/status#207) alerts |
| Node 26 (`nodejs`) | not a unit: NodeSource apt. No unit or deploy script runs it (D20) | `bash scripts/nodesource.sh check` |

`qdrant.service`, `ollama.service` and `otelcol.service` are `Requires=docker.service`: **restarting Docker restarts all three.**

**Where this repo is worked on: `co-index` itself** (D15, which amends D8; D18; D20). One checkout of *this* repo. **Never** a client checkout or a commit to a client repo. Node is for this repo's own SocratiCode client only, and only once `exedev` is out of group `docker` (D20). This host may index `index` and nothing else (D11).

**Credentials:** `.env` (git-ignored, 0600) holds `GH_TOKEN`, scoped to this repo only, and one `GH_TOKEN_<REPO>` per cohort repo, for issues there only (D18): `GH_TOKEN="$GH_TOKEN_NOTIFIER" gh issue create -R CannObserv/notifier …`. Also `TYPESAFE_API_KEY`, for the sample's external labeller, TypeSafe Jev (#37; named 2026-12-05, #58): only `scripts/label_sample.py --send` reads it, from the environment. Load with `set -a; . ./.env; set +a`. Plain `git push` works: a credential helper in this clone's `.git/config` reads `GH_TOKEN` from `.env` when git asks, so the token is never in argv, a URL or a tracked file. The skills refresh hook pushes its branch through it. `.git/config` isn't tracked, so a new clone sets it once:

```bash
git config credential.https://github.com.helper ''
git config --add credential.https://github.com.helper '!f() { test "$1" = get || exit 0; echo username=x-access-token; sed -n "s/^GH_TOKEN=//p" /home/exedev/index/.env | sed "s/^/password=/"; }; f'
```

## Conventions

**Commits:** `#<n> [type]: <description>`, or `[type]: <description>` without an issue. Types: feat, fix, refactor, docs, test, chore.

**Dates:** UTC; ISO 8601.

**Cross-repo:** issues only on sibling cohort repos, never commits.

**Landing** (#65, #72): only through a PR merged on GitHub, by merge commit. **The shipping agent merges its own ship, on green CI:** `.skills/pr_merge` is `on-green`, so `shipping-work`'s `pr-merge.sh` merges once every check run and status on the pushed head reads `success`, `skipped` or `neutral`. A ruleset on `main` (`29394609`, read with `gh api repos/CannObserv/index/rulesets/29394609`) refuses any push there, the operator's included (no bypass). It requires `lint`, `attest` and `test` on the PR's head, strict off (#80; by API only, docs/dependabot.md), no approval, and the `merge` method only. `.skills/merge_mode` is `pr`, so one "ship it" covers the whole landing ([pr-mode.md](skills/shipping-work/references/pr-mode.md), "Merge on green"). Its steps, which the skill runs, start from a worktree on a topic branch, in one shell that ran `set -a; . /home/exedev/index/.env; set +a`: the worktree has no `.env`, and `gh` posts the status, opens the PR and merges it.
1. `bash /home/exedev/index/skills/shipping-work/scripts/push.sh` runs the gate, pushes the topic branch, then posts `gate/local` on the SHA. Exit 1 or 2 pushed nothing. `ATTESTATION NOT POSTED` is still exit 0, and the PR's `test` will run.
2. `gh pr create --base main`, its title in the commit convention: the merge commit takes it. `Closes #<n>` only as pr-mode.md says. On an attested head the PR run skips `test`, and `main`'s push run runs it on the merge commit, so the report reads that run by job.
3. `bash /home/exedev/index/skills/shipping-work/scripts/pr-merge.sh merge <pr> <sha>` waits, then runs `gh pr merge --merge --match-head-commit <sha>`. Run it in the background or with `--timeout` under 600: Claude Code's Bash tool stops a foreground command at 10 minutes. On any stop nothing is merged and the PR stays open: exit 5 on a conflict (`DIRTY`) is step 4, exit 4 resumes on "ship it", and for any other, report the exit and the reason (pr-mode.md's table). Never merge by hand around it.
4. A conflict: `git fetch -q origin main && git merge origin/main` on the topic branch, resolve, ship again (no force push).
5. On exit 0, the skill runs the post-merge pass in the deploy checkout: `wait-main` on the merge's push run, then `git switch main`, `git pull --ff-only`, `git submodule update --init --recursive`, `bash .skills/doctor.sh`, then Step 8, the held issues, and the worktree's removal. GitHub deletes the topic branch. **A pull by hand runs the doctor after it** (#76): `git switch main && git pull --ff-only && bash .skills/doctor.sh`. A pull doesn't move `skills-vendor/`. The doctor fast-forwards it to the merged pointer, or says on stderr why it can't, still exiting 0: then run the `git submodule update` it names (gregoryfoster/skills#761).

Never commit on the deploy checkout's `main`. A plain `git push -u origin <topic>` attests nothing, so the PR's `test` runs on a runner. That's the route for a change whose gate is red on `co-index` only for host state that follows the landing (a `deploy/` change's `test_installed.py` parity; live embed tests while a client index run holds Ollama). Run the rest of the gate with those deselected, push plainly, open the PR, and land it with step 3's `pr-merge.sh merge <pr> <sha>`. It waits on the runner's `test`, which is green before the install because `test_installed.py` skips off `co-index`. Then pull by hand as in step 5, and install. Dependabot's and the skills hook's refresh PRs are runner-tested the same way, and **the operator merges them**: neither is a `shipping-work` ship ([docs/dependabot.md](docs/dependabot.md)). **Never post `gate/local` by hand**, and never make it a required status.

## Agent Skills

Vendored as submodules under `skills-vendor/` (gregoryfoster/skills, obra/superpowers), symlinked into `skills/` and `.claude/skills/`. Add or refresh with the `managing-skills` skill. A `SessionStart` hook (`.claude/settings.json`) refreshes them once per UTC day on `main` and proposes the bump as one PR from `skills/submodule-refresh`, which later sessions update; log in `.git/skills-update.log`. `.skills/doctor.sh` repairs dangling skill symlinks (`git submodule update --init`); a fresh clone's first session fails its hook until it has run.
