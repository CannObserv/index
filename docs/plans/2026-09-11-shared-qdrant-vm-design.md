# A shared index VM for the cohort — `co-index`

**Status:** in flight — **Phases 0–5 done** (2026-09-12). Phase 6 is the soak;
Phase 7 is the cohort's adoption, and needs an explicit go
**Issue:** [CannObserv/notifier#57](https://github.com/CannObserv/notifier/issues/57)
**Moved:** from CannObserv/notifier on 2026-09-29, with history (CannObserv/notifier#90).
D15–D20 amend D5, D8, D9, D10, D11, D15, the ACL and Out of scope; D21 adds the
telemetry collector and amends D17 and the ACL; D22 extends D4; D23 amends D6.
**Cohort:** the fifth VM, and the first that is not a service. Pattern from
[notifier#43](https://github.com/CannObserv/notifier/issues/43); phase spine and
provisioning lessons from
[replicator#88](https://github.com/CannObserv/replicator/issues/88)
**Measurements:** [#57 comment](https://github.com/CannObserv/notifier/issues/57#issuecomment-5640555349)
— Q1–Q5 answered against `socraticode@1.13.3`'s source

## Problem

Two failures, one cause.

**Cross-repo search is gone.** `SOCRATICODE_LINKED_PROJECTS` points a project at
sibling checkouts **by absolute path**. That worked only while all four services
shared `/home/exedev` on one box. CannObserv/notifier#43 moved notifier out; broker, archiver and
replicator followed. No VM has a sibling checkout any more, and nothing
announced the loss.

**The install itself is ephemeral.** Measured on this VM today: no `node`, no
`~/.claude/plugins`, no Qdrant image, no Qdrant volume. `.git/socraticode-health.log`
has five entries and every one of them says `node not on PATH — skipped`, the
oldest 2026-08-31. The daily hook reported it five times and repaired nothing,
by design (CannObserv/notifier#21). The last measured index is the 2026-08-22 figure still written
into `docs/SOCRATICODE.md`.

Everything that vanished lived under `$HOME` or in Docker's local state.
Everything that survived is in git. **The durable half belongs off the service
VM.**

And the rebuild cost is paid four times: a first index pulls the Qdrant image,
the Ollama image and `nomic-embed-text` before embedding starts, then spends
~75 min per ~1100 files on a 2-vCPU box — four times over, for four disjoint
indexes that cannot see each other.

## What the measurements changed

Read the [#57 comment](https://github.com/CannObserv/notifier/issues/57#issuecomment-5640555349)
for the citations. Four results move this design:

1. **Nothing is persisted locally.** Six Qdrant collections per project — code
   chunks, dependency graph, context artifacts, and three symbol-graph shards —
   plus one instance-global `socraticode_metadata`. The only disk writes in the
   package are a lockfile and a log. Centralizing Qdrant centralizes *all* of
   it, not embeddings only. The issue's hedge is struck.
2. **Cross-repo search needs a checkout on disk, but not an indexed one.**
   `loadLinkedProjects()` gates on `fs.existsSync`; the collection it then
   addresses comes from the linked repo's own `projectId`, not from its path. A
   bare read-only clone is enough.
3. **Node is required wherever sessions run**, because the MCP server is a local
   `npx` subprocess. Docker is what a shared store removes, not the toolchain.
   That decides Q4 against shape (b), which had no other argument.
4. **Cross-collection results are ordered by raw cosine**, so two collections
   embedded by different models are silently mis-ordered rather than rejected.
   D7 is load-bearing.

## Decisions

| # | Decision | Rationale |
|---|---|---|
| **D0** | **Every cohort repo commits `.socraticode.json` with a fixed `projectId`.** Lands **first**, needs no VM. Notifier by commit; the other three by issue. | Without it the project id is `sha256(abs_path)[:12]`, so every git worktree is a separate project with its own six collections and its own ~75-minute first index — this repo uses worktrees routinely. It is also the durable fix for the path fragility that opened this issue, and it makes the shared store legible: `codebase_notifier`, not `codebase_a1b2c3d4e5f6`. |
| **D1** | **exe.dev VM `co-index`, tailnet `index`, `tag:index`, `pdx`**, **2 vCPU / 8 GB / 30 GB**, proxy `private`. Never `set-region`. If exe.dev refuses the name, **stop and ask** — do not improvise. | The cohort `co-<name>` pattern with a bare tailnet name. Named for the role, not the product, so swapping Qdrant later does not make the node name a lie. **2 vCPU is a deliberate acceptance, not an oversight:** embedding is CPU-bound and now shared, so concurrent first-indexes queue behind each other. That cost is paid once per repo and is unattended; RAM and disk are where a shared store actually grows, hence 8 GB / 30 GB against the cohort's 4/20. Revisit only if steady-state incremental indexing — not the first index — is observed to queue. |
| **D2** | **Single-tag Tailscale key, tag set before the first join.** | Tags bind at device registration; `tailscale up --reset` does not retag, and a multi-tag key cannot be narrowed with `--advertise-tags` (CannObserv/notifier#43 F1). |
| **D3** | **Both services bind this host's tailnet address alone**, never `0.0.0.0`, published that way by Docker (`-p <tailnet-ip>:6333:6333`). The address is resolved in the same process that binds. | Same reasoning as `notifier.service`, and the same trap: systemd reads every `EnvironmentFile=` before `ExecStartPre` runs, so no pre-step can put the address into the environment `ExecStart` sees. Reuse `scripts/tailnet_bind.sh` (`/proc/net/fib_trie`, never `ip addr`; non-zero on timeout). |
| **D4** | **Qdrant on :6333 with `QDRANT_API_KEY` set. Ollama on :11434 with no authentication, and that is written down.** | Tailnet-only is not authorization. The asymmetry is real: Ollama has no auth to enable, and `/api/pull` lets any cohort node pull an arbitrary model onto the shared box. Accepted with the note rather than proxied — a path-filtering reverse proxy costs more than the exposure is worth on a node with no production role (D9). |
| **D5** | **One shared Ollama, `OLLAMA_MODE=external` set explicitly on every client**, running replicator#88's slim CPU-only image retagged `ollama/ollama:latest`. | The default `OLLAMA_MODE` is `auto`, which falls back to a **Docker** pull when it finds no local Ollama — on a VM with no Docker that is a slow, confusing failure. The slim image is 221 MB against 9.19 GB and its embeddings are bitwise identical to the fat image's, so it forces no re-index and fragments no vectors. Its Dockerfile lands in `deploy/index/ollama-slim/`, answering the "say where it belongs" in replicator#88. **The `ollama/ollama:latest` tag is load-bearing** — `ensureOllamaContainerReady` guards on presence only, so an untag or a `docker image prune -a` silently re-pulls 9.19 GB. |
| **D6** | **Persistent volume, and the restore path is a re-index — not a backup.** Success is a **timed** from-empty re-index in the runbook, not an exercised restore. | The entire store is derived from four git repos. A volume keeps a reboot from costing hours; engineering backup-and-restore for derived data buys less than it costs. Operator's call — this is a deliberate reduction of the acceptance criteria as filed. |
| **D7** | **One embedding backend, pinned explicitly cohort-wide:** `EMBEDDING_MODEL=nomic-embed-text`, `EMBEDDING_DIMENSIONS=768`, set in each VM's environment rather than left to the provider default. | Cross-collection merge orders by raw cosine, which is comparable only within one model. Mixed models give **silently mis-ordered** cross-repo results — no error. Pinning both values makes the shared premise explicit at each client instead of implicit in one library default. |
| **D8** | **Shape (a): each service VM indexes its own repo.** `co-index` holds no checkout, no repo credential and no Node (amended by D15, D18 and D20). Sibling repos are **read-only HTTPS clones** under `/home/exedev`, and `linkedProjects` is committed as `["../archiver", "../broker", "../replicator", "../watcher"]` — relative, so it is portable. | Q4. Shape (b)'s one advantage — a single toolchain — does not exist, because Node is needed wherever sessions run. (b) also wants read access to all four repos and a checkout-refresh job. Relative linked paths mean a VM missing a sibling clone simply searches less; **the health hook reports resolved-vs-configured**, so that degrade is announced rather than silent. |
| **D9** | **Nothing on any production path depends on `co-index`.** It is developer tooling. An outage degrades search on four VMs and stops no service. | Scopes D4's accepted exposure, D6's dropped backup (D23 takes one, off the VM), and the ACL below. Worth stating because a fifth always-on VM otherwise looks like a fifth thing that can take the cohort down. |
| **D10** | **`co-index` checks in to notifier's dead-man's timer (CannObserv/notifier#56)** on a systemd timer. | The second argument in CannObserv/notifier#57 is that a per-VM install fails *silently*. A store whose absence is announced is the fix, and this repo already runs the mechanism. It makes `tag:index` a `src` in exactly one rule — the same amendment `tag:broker` took in broker#3. |
| **D11** | **One host per `projectId`, enforced by convention.** For `index`, that host is `co-index` (D20). | The index lock is `os.tmpdir()/socraticode-locks/<projectId>-<op>` — **host-local**. A shared Qdrant gives no shared lock, so two hosts indexing one project write the same collections concurrently with nothing stopping them. Natural under D8; written down so nobody later adds a helpful central re-index cron. |
| **D14** | **Qdrant serves TLS, and `QDRANT_URL` names the node's full MagicDNS name.** Discovered in Phase 4, 2026-09-12: SocratiCode **refuses** to send `QDRANT_API_KEY` to a non-HTTPS, non-localhost host — *"Refusing to send the API key over a non-TLS connection."* D4 as originally written was therefore not implementable. | Three ways out, and the choice matters. **Dropping the key** contradicts D4's own premise that tailnet-only is not authorization. **A localhost forwarder on each client** is accepted by the guard (a `localhost` URL is exempt) and the hop stays WireGuard-encrypted, but it satisfies a safety check by routing around it and adds a moving part per client VM. **TLS** meets the guard on its own terms. Tailscale's own certs are the cheap form of it — auto-renewing, real chain of trust — and need `DNS → HTTPS Certificates` enabled for the tailnet; the failure when it is off is `your Tailscale account does not support getting TLS certs`, which reads like a plan limit and is not one. Fallback if it truly is unavailable: our own CA plus `NODE_EXTRA_CA_CERTS` on each client. **Consequence for D8's env block:** the URL becomes `https://index.taild0fb76.ts.net:6333`, not `http://index:6333`, because the short MagicDNS name does not match the certificate's SAN. |
| **D13** | **A temporary `tag:notifier → tag:index:22` admin edge, and `--ssh` at join, both removed at the end of Phase 3.** **Done 2026-10-01 (CannObserv/index#7).** The edge and the `ssh` block were retired on 2026-09-13, restored for CannObserv/notifier#90, and removed again on 2026-09-29 (notifier's `docs/reference/tailscale.md`). `--ssh` stayed on at the node, where it showed as a health warning, until 2026-10-01. | D1 says `tag:index` exposes no service port and the host is administered over public `ssh co-index.exe.xyz`. That is the steady state, and it is not reachable from a session on another exe.dev VM — exe.dev VMs are isolated from each other, which is the premise the tailnet exists to answer. Without a build-phase edge there is no host from which to run Phase 3. Replicator#88 D5 is the proven shape, including the trap it names: Tailscale SSH needs **both** an `acls` rule and an `ssh` block — without the network rule the node never appears in the peer's netmap and the `ssh` rule is never consulted, which presents as a DNS failure rather than a permission denial. |
| **D12** | **`QDRANT_COLLECTION_PREFIX` is never set, and `SOCRATICODE_BRANCH_AWARE` is never `"true"`.** Asserted by a test, like `NOTIFIER_BIND_HOST`. | The prefix is prepended to the global `socraticode_metadata` collection too, so one VM setting it splits the cohort namespace silently. Branch-awareness appends the branch to the project id: a fresh six-collection set per branch. Both are the same failure class — a widening or a fragmenting that every health check still calls green. |
| **D15** (2026-09-29, amends D8) | **`co-index` may hold a checkout of `CannObserv/index` alone, a token scoped to that one repo, and an agent session for it.** Still no *client* checkout, no client-repo credential and no Node toolchain. An editor's private runtime (VS Code Remote-SSH's Node under `~/.vscode-server`) is not one. The index repo itself is not indexed. *D20 amends the last two: Node for this repo's own SocratiCode client, and `index` is indexed here.* | D8 exists to prevent central indexing (shape (b)): client checkouts, credentials for all four repos, and a Node toolchain for SocratiCode. A checkout of this host's own ops repo reintroduces none of them. The host needs a session of its own anyway: its OS patch run applies packages locally. Before this, the only way to operate it was D13's admin edge from notifier, which was built for provisioning and never meant to be the steady state. D11 is unchanged, because nothing here indexes. The Node that D8 bars is SocratiCode's, the toolchain that makes a host able to index. VS Code's server runs nothing of the kind, but it is not free: on 2026-09-29, with a session attached, its processes held ~1.2 GB PSS, and ~6.2 GB of 7.9 GB was available, against ~7.0 GB measured earlier without it (CannObserv/index#1). (CannObserv/notifier#90.) |
| **D16** (2026-09-29, amends D10 and Out of scope) | **The deploy surface lives in `CannObserv/index`, and the check-in reports to co-status, not notifier.** | notifier is publication only (CannObserv/notifier#83), and co-status took over the dead-man's timers there. The out-of-scope line below, *"notifier owns it because notifier is the only cohort repo carrying SocratiCode config"*, stopped being the deciding fact: every cohort repo depends on the store. Moved with history (CannObserv/notifier#90, CannObserv/index#1). **ACL, 2026-10-01 (CannObserv/index#7):** the live policy had `tag:index → tag:status:9000` by the cutover (no check-in has failed since 2026-09-11), but this record's ACL block and the runbook kept `tag:notifier:9000`. The notifier edge stayed live, unused, until 2026-10-01. |
| **D17** (2026-10-01, amends D9 and the ACL; amended 2026-11-20 with D21) | **The store's clients are every cohort VM:** `tag:notifier`, `tag:watcher`, `tag:archiver`, `tag:replicator`, `tag:broker`, `tag:status`, `tag:observo-primary`, `tag:power-map`, `tag:processor`, `tag:address-validator`, `tag:provisioner`, `tag:usa-wa`, `tag:wslcb`, on `:6333,11434` and, for the collector, `:4318` (D21). A new cohort VM is added to the live policy, then here and to both ACL blocks. **`:4318` is recorded ahead of the live policy:** it was not yet live on 2026-11-20, and the live rule gains it at rollout, after the pilot (CannObserv/index#34). | Recorded after the fact: on 2026-09-30 the live policy already admitted the first eight, while this record named the first four (CannObserv/index#7). **It lagged again by 2026-11-20 (CannObserv/index#33):** the live policy admitted twelve, and this record named eight. `tag:processor` (node `co-processor`), `tag:address-validator`, `tag:provisioner` and `tag:usa-wa` had joined since. The operator confirmed all twelve as store clients, and `tailscale status --json` on `co-index` listed the same twelve peers. **And again by 2026-12-04 (CannObserv/index#60):** the live policy admitted a thirteenth, `tag:wslcb` (node `wslcb`, CannObserv/wslcb-licensing-tracker, for its #234), and `test_acl_doc.py` went red on `co-index` until this row named it. The policy still isn't readable from this host, but a peer's tags are, so `tests/deploy/test_acl_doc.py` now holds this row to the peers `co-index` sees. D16's reason is the reason here: every cohort repo's `codebase_search` depends on the store. D9 holds. Wherever this record says "four VMs" (D9, client configuration), read every cohort VM. D4's accepted Ollama exposure (`/api/pull`) widens with the client list, on the same terms, and so does D21's unauthenticated ingest. |
| **D18** (2026-10-01, amends D15) | **`co-index` may hold one fine-grained PAT per cohort repo, `GH_TOKEN_<REPO>` in `.env`, for filing and commenting on issues there and nothing else.** Still no client checkout, no Node toolchain (until D20, for this repo only), and no commit to a client repo. `GH_TOKEN` alone is this repo's. | Cross-repo findings land as issues on the sibling repo, and before this, the operator had to relay them by hand: CannObserv/index#7's notifier follow-up was refused under `GH_TOKEN` and filed as CannObserv/notifier#98 under `GH_TOKEN_NOTIFIER`. D15 barred client credentials because, with a checkout and Node, they make central indexing (shape (b), D8) possible. A token alone indexes nothing, and the checkout and Node stay barred, so D11 is unchanged. **The bound is a convention, not a scope:** each token's permissions are not readable from this host, so "issues only" holds by agreement unless each is scoped to Issues read/write and Metadata read. Narrowing them is the operator's. |
| **D19** (2026-10-17, amends D11 and D5) | **The embedding engine is pinned, and changing it is a store-wide re-embed run from `co-index`.** `ollama/ollama` is pinned by version and digest; the check-in fingerprints the engine (`ollama:engine`). When a chosen upgrade moves vectors, `scripts/reembed.py` overwrites each point's `dense` vector from its own payload, in a window the owner approves, only in collections whose text it reproduced at cosine ≥ 0.999999 for every point on the old engine. A collection that fails that gate falls back to its owner's re-index. | A new Ollama can change `nomic-embed-text`'s vectors with model, prefixes and dimensions unchanged (#11: 0.40.5 case-folds), and SocratiCode neither records the engine nor re-embeds unchanged files: the store goes silently mixed, and under D7 one stale collection mis-orders every cross-repo search. Eight client re-indexes in one window leave the merge mixed until the last finishes. The re-embed writes to collections their hosts own, which D11 forbids for *indexing*; it is limited to the vector the engine produced, changes no payload, chunk or id, and is gated on exact reproduction. Plan: [2026-10-16-embedding-engine-change.md](2026-10-16-embedding-engine-change.md). |
| **D20** (2026-11-02, amends D15; touches D8, D11 and D18) | **`co-index` may run a SocratiCode client for this repo alone, and becomes the one host that indexes `projectId: index`.** Node 26 from NodeSource's apt repo (`node_26.x`), installed the way CannObserv/processor installs its Node. Still no client checkout, no client credential beyond D18's issue tokens, and no central or cross-repo indexing: a sibling appears here only as a link stub, one `.socraticode.json` and no source. No store unit or deploy script runs `node` or `npx`. **`exedev` is out of group `docker` before Node lands,** so a session can't start containers, and operator `docker` calls go through `sudo`. An index run (the first, or a sweep) starts only when `index-inflight.sh` reads 0, under a memory cap like the install's (#18). | Decided by the operator on 2026-10-30 (CannObserv/index#18, #21). **Why Node no longer means shape (b).** D8 named three legs: client checkouts, read access to every repo, and Node. D20 admits only Node, and only for the checkout D15 already allows. The credential leg never barred (b) on its own, because a public repo clones with no credential (this one and processor do). What holds the line is the checkout bar and D11, and both are conventions, like D18's tokens. D11 holds: `co-index` indexes `index` and nothing else. D19's re-embed is unchanged. It still runs here in an owner-approved window with `index-inflight.sh` at 0, and that gate now also waits out this repo's own run. **Version.** Node 26, this repo's own choice: it became Active LTS on 2026-10-28 and is supported to 2029-04-30, while 24 entered maintenance on 2026-10-20 and ends 2028-04-30. A fresh install on a line already in maintenance would only buy a major move later. processor runs 24 and status chose 24 (CannObserv/status#76), so the cohort's Node majors differ, which nothing here depends on. SocratiCode supports 26 from 1.13.1 (gregoryfoster/skills#269), and its native dependencies are N-API, so they need no rebuild for a new major. `/usr/bin/node` is on every `$PATH`, the store units' included. "Not on a store unit's path" means no unit depends on it, in D9's sense. NodeSource is a third-party origin, so the patching knob follows `deb.nodesource.com` as processor's does. The server pin is `socraticode@1.16.1` or newer, never older (CannObserv/notifier#72). **Resources.** The store and the client share 2 vCPU and 8 GB (D1). Embedding runs in `ollama.service` whichever client asks, so this repo's run costs the store what any client's does. What's new is the client process on the same box. The repo is small: 51 tracked first-party files (#18), against D1's ~1100 files in ~75 min. **The fallback.** Without the settings `env` block, SocratiCode runs managed mode (Client configuration). `socraticode@1.16.1` then starts `socraticode-qdrant` from `qdrant/qdrant:v1.17.0` on 16333/16334 and `socraticode-ollama` from `ollama/ollama:latest` on 11435, published with no host IP, so on every interface. Ollama falls back as well, because `auto` probes `localhost:11434` and the store's Ollama binds only the tailnet address (D3). Cohort clients close that route by disabling `docker.socket` (CannObserv/status#76), but here Docker runs the store. Leaving group `docker` does the same for the session, and the store's units run as root, so they keep Docker. SocratiCode's bare `docker` then fails at `docker info`, before it creates a container or pulls an image. **Belt-and-braces, not relied on.** The health hook's check for listeners beyond loopback (16333/16334/11435, gregoryfoster/skills#494) detects a fallback, but it runs once per UTC day at SessionStart, so it reports a session late. Deleting `qdrant/qdrant:v1.17.0` (#13's rollback, on or after 2026-11-06) removes only a 77 MB "no pull". The ACL above admits store clients only to `:6333,11434` (and, with D21, `:4318`), so a fallback's ports aren't reachable over the tailnet. Measured 2026-11-02: no Node, `exedev` in group `docker`, ~6.0 GB of 7.9 GB available, `/` at 50%. |
| **D21** (2026-11-20, amends D17 and the ACL) | **`co-index` receives the cohort's Claude Code telemetry: a third role, as an OTLP receiver.** `otelcol-contrib`, pinned by version and digest, runs as a Docker unit beside the store's (`otelcol.service`), published on the tailnet address only (D3), OTLP/HTTP on `:4318`. **No ingest auth**, on D4's terms. It keeps `tool_result` and `api_request` events and the `claude_code.active_time.total` metric, each through an allowlist of attributes. Every other event, metric and attribute is dropped before anything is written, and known token shapes are masked. Files are plain JSONL under `/var/lib/otelcol` (`0700 root:root`), rotated at 8 MB. `otelcol-retention.timer` compresses each rotated file with zstd into `archive/`, prunes at 90 days and holds the directory to 1 GiB. The check-in reports `otel:collector`, `otel:bytes` and `otel:retention`. Since CannObserv/index#47 it also reports `otel:write` and `otel:memory`, from the collector's journal: the empty export proves the listener, not the write. Clients are turned on per VM, never from here (CannObserv/index#34, then one issue per cohort repo). | Approach A of [the telemetry design](2026-11-04-index-usage-telemetry-design.md), which the operator chose on 2026-11-04. Built in CannObserv/index#33. **Why:** nobody can see whether agents use the index or reach past it for grep, and the operator wants to change instructions and watch what the change does. **D9 holds.** Clients export asynchronously, so a dead collector loses data and stops nothing. It adds no client checkout and no credential, and D11 is untouched. **No ingest auth, restated.** The ACL bounds who can send (D17's tags), the port only accepts writes, and a forged event can skew a count and read nothing. `cohort.host` is whatever the client says it is: the collector doesn't stamp the peer's address. A bearer token would be a second shared secret on every VM, for that. **What it holds** is new for this host: Bash commands and file paths from every cohort VM, private repos' among them. So the directory is root's alone, the pipeline is an allowlist at the resource, the scope, the record and the datapoint (Claude Code puts `user.email` and the account and organisation IDs on every record, not only the resource), a processor that errs loses its batch, and nothing is kept past 90 days. `tool_input` is kept only for Grep, Glob, Bash, Read (its path alone), Agent (and Task, its older name) and the SocratiCode MCP tools, so no Edit, Write or NotebookEdit content is written. **Every MCP call's `tool_name` is the literal `mcp_tool`,** so a SocratiCode call is the one whose `tool_parameters` names SocratiCode's server (`plugin_socraticode_socraticode`, or `socraticode` standalone), in the client's exact shape: any other server's arguments aren't kept, and in any other shape neither `tool_parameters` nor `tool_input` is, since a release that put arguments in `tool_parameters` would write every server's. Until CannObserv/index#54 the rules matched `mcp__<server>__<tool>`, a name no client sends, and every MCP call lost both fields. `tool_parameters` is kept only where Claude Code's documentation fills it: Bash, Agent, Skill and MCP tools. Each kept string is cut at 4096 bytes, because `full_command` arrives untruncated and a heredoc is file contents by another route. So a long `tool_parameters` may not parse as JSON. **Kept beyond the telemetry design's list**, as `tool_result`'s fields that need no content flag: `event.name`, `event.timestamp`, `event.sequence` (the documented ordering), `request_id`, `decision_type`, `decision_source` and `error_type`. On `api_request`: `request_id`, to join the two, and the 5-minute and 1-hour cache-creation counts. `error`, the full message, is dropped. The pilot may trim these (CannObserv/index#34). **An allowlist of keys wasn't enough,** measured against the image: a map or a list under a listed key passed the masking and the cut, which read strings only, and a record's severity text, a scope's name, a metric's description and a datapoint's exemplars were written as sent. So attributes are flattened before the allowlist, each such field is blanked, only a sum is kept under the metric's name, and a point with an exemplar goes whole. Not covered: trace and span IDs, a metric's unit, and a bytes value under a listed key. **Redaction masks shapes, not secrets:** the GitHub token prefixes (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`), `github_pat_`, `sk-ant-`, `tskey-`, `csk_` (co-status's API keys, CannObserv/index#61), an `api-key`, `api_key` or `apikey` value as a header, a dict entry or a parameter, an `Authorization` header's whole value, a bearer value, and 32 hex or more after a name holding `key`, `token`, `secret` or `password`. A secret in no known shape is written: `user:pass@host` in a URL, `curl -u`, a cloud provider's keys. **Where the build differs from the design's storage line, measured on `otelcol-contrib` 0.165.0 (2026-11-20).** The file exporter's `compression: zstd` compresses each batch behind a length prefix, which `zstd -d` refuses, so the exporter writes plain JSONL and a daily host run compresses the rotated files into standard streams. They go into a subdirectory, because the exporter's rotation library treats a `…-size.jsonl.zst` beside the rotated files as a backup of its own and deletes all but the newest few (20 planted, 14 left after two rotations). Rotation is by size only, so a file is pruned whole, 90 days after its last write, and a record can outlive 90 days by one 8 MB file's span. The file can't be smaller: under rotation the exporter refuses one export larger than a file, and a full client batch of 512 records at the cut is 4.9 MB. The exporter creates its files `0644` and has no option for it, so the `0700` directory is what keeps other users out, and the retention run sets every file `0600`. **The container** runs as root, so its files are root's, with every capability dropped, a read-only root filesystem and a 256 MiB limit (it idles at 41 MiB, against D1's 8 GB shared with Qdrant and Ollama). **Sizes.** The design's estimate is 5–10 MB a day uncompressed for the cohort and about a tenth compressed: 45–90 MB for 90 days. The 1 GiB cap is some 11 times the high end, and under a fifth of the 5.4 GB that `/` had left to its 80% alert on 2026-11-20. Past it the oldest compressed files go. The exporter keeps at most 8 rotated files per signal, so uncompressed data tops out at 144 MB however fast a client sends. **Measured by #34:** ten VMs over 90 days come to about 140–220 MB on disk, so the cap is 5–8 times that (runbook, "Sizes"). `otel:bytes` reports at 512 MiB, before the cap deletes anything. The pilot's measured sizes replace the estimate (CannObserv/index#34). **The ACL** gains `:4318` on D17's rule. It is recorded there and in both ACL blocks ahead of the live policy, which gains it at rollout, after the pilot. **Not built:** traces (no pipeline: the port answers 404), a copy off the VM, and any backend or dashboard. Pipeline: `deploy/otelcol.yaml`, run for real by `tests/deploy/test_otelcol_pipeline.py`. Runbook: `deploy/README.md`, "Collector". |
| **D22** (2026-11-08, extends D4) | **Qdrant has a second key, read-only (`service.read_only_api_key`), held on `co-index` alone, for the patching knob's `recovery` line.** It's in `qdrant.env` beside the admin key, and in `/etc/socraticode/qdrant-ro.key`, `0640 root:qdrant-ro`; `/etc/socraticode` is `0750 root:qdrant-ro`, and the knob user (`exedev`) is the group's one member. `scripts/qdrant-ro-key.sh mint` makes and rotates it, and Qdrant takes it at its next start. Clients keep the admin key, and no client ever holds this one. (D21, the collector, is CannObserv/index#33's, and landed after this.) | Decided by the operator on 2026-11-07 (CannObserv/index#40). After a step that restarted Qdrant, and after the reboot, a patching run proves the store with a real query: `qdrant-recovery.sh query`, the knob's `recovery` line. The skill runs knob commands as the knob user, never root, so that committing the knob can't get a command run as root, and the admin key is root-only. `sudo` in the line would work only through `exedev`'s `NOPASSWD: ALL`, and defeat that rule. D4 requires a key and doesn't say there's only one. **What the key can do,** measured on the pinned v1.20.0 (2026-11-08, a scratch container): list collections, read a collection's info, query and count points. It can also scroll points (measured 2026-11-13 on the live v1.20.0 store, CannObserv/index#46). The scroll answered with a point's stored `dense` vector, and `query` searches with that vector, so it calls no Ollama. Every write was refused with 403, `Global manage access is required`: creating or deleting a collection, upserting or deleting points, and a snapshot. **What it reaches:** every collection's payloads, which is every cohort repo's indexed code. `exedev` has `NOPASSWD: ALL`, so this is no new reach on this host, only a narrower path to it. **Why a group, not `root:exedev`, and not `adm`:** the group names the purpose, and the knob user can change without a `chown`. `adm` reads every log on the host. `runuser` sets the groups at each call, so the knob's commands see a new member with no re-login. **Rotation** reruns `mint`, then a restart. Unlike the admin key's, it touches no client. |
| **D23** (2026-12-23, amends D6) | **The Qdrant store is backed up off the VM, weekly, and each backup is kept 14 days.** `qdrant-backup.timer` takes a full-storage snapshot on Sundays and streams it to a Google Cloud Storage bucket, create only. A patching run starts the same unit, so its recovery point is fresh. **A re-index stays the fallback**, and D6's timed figure stays the measure of it. Only the store: the collector's files (D21) aren't in it. | Decided by the operator on 2026-12-23 (CannObserv/index#93). **What changed since D6.** D6 weighed a backup against re-indexing four repos. The store now holds thirteen repos' collections: 66 collections and 88,618 points on 2026-12-22, against the 42,449 points whose re-embedding was timed at 8 hours (2026-10-17). Each patching run already took a full snapshot, and the owner copied it off the VM by hand: that copy was the only thing between a lost disk and a full re-index. **Why weekly and 14 days,** not the cohort's nightly and 30: the store can be rebuilt from the repos, so a week-old copy is enough, and thirty nightly copies of 2.82 GB would hold about 85 GB. **What a restore gives back** is the store as it was at the snapshot. Each client's next index run brings its own collections up to date. **Credentials.** The host gains a service account that can create and read objects in that one bucket. It can't delete or overwrite one, so a compromised host can add backups and destroy none; the bucket's own lifecycle rule removes them. The unit runs as a system user of its own, and systemd hands it the admin key, which a snapshot needs. The read-only key (D22) is refused a snapshot's creation and deletion, but can download one that exists (measured on v1.20.0, 2026-12-23): no new reach, since it reads every payload already. **What the bucket holds** is every cohort repo's indexed code, private repos' among it, so it's private, and its name is kept out of this public repo's run records. D9 holds: a failed backup stops no service, and co-status hears it. |

## Design

### Client configuration

Six variables, identical on all four VMs except the key:

```
QDRANT_MODE=external
QDRANT_URL=https://index.taild0fb76.ts.net:6333   # D14: TLS, and the FULL name
OLLAMA_MODE=external
OLLAMA_URL=http://index:11434
EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIMENSIONS=768
QDRANT_API_KEY=…                      # secret, per host, never committed
```

**`QDRANT_URL` must be set, not `QDRANT_HOST`.** Two reasons. `QDRANT_MODE=external`
refuses to start without it. And the fallback it would otherwise take is
`` `${QDRANT_API_KEY ? "https" : "http"}://${QDRANT_HOST}:${QDRANT_PORT}` `` —
an API key with no URL makes the client assume **https** against a plaintext
tailnet endpoint, and the resulting TLS error reads like a network fault.
`QDRANT_PORT` defaults to **16333** (the managed container's host-side mapping),
not to Qdrant's own 6333, which is the second half of the same trap.

**Delivery — settled by measurement, 2026-09-11.** Claude Code's `env` settings
key is documented as setting variables "for every session and its subprocesses",
naming MCP servers, hooks and Bash tool calls, and it is settable from any file.
The plugin's `.mcp.json` declares no `env` of its own, so the server inherits
exactly that. Therefore:

- the five non-secret values go in this repo's committed
  `.claude/settings.json` `env` block, where they are self-documenting and
  travel with the checkout;
- `QDRANT_API_KEY` goes in `.claude/settings.local.json`, already git-ignored.

**The caveat is a silent one, so it is written down rather than discovered.**
Most `env` values "apply only after each teammate trusts the folder". On a
freshly cloned cohort VM, an untrusted workspace means the block does not
apply, `QDRANT_MODE` reverts to `managed` and `OLLAMA_MODE` to `auto` — and
SocratiCode then tries to start **Docker containers** on a host that has none,
rather than reporting a missing configuration. Phase 4's gate therefore
includes trusting the folder and confirming `codebase_health` names the
external endpoints, not a container.

**`co-index` is the exception: it has Docker, because Docker runs the store.**
There, the same fallback would start real containers next to the store, on
every interface. D20 takes `exedev` out of group `docker`, so the
`docker run` fails instead.

Rejected fallback, which needed none of that: `/etc/socraticode/env` sourced
from a profile snippet, key at 0600. It works unconditionally but puts the key
in every process's environment on the host and keeps the cohort's shared
configuration out of version control, where the trust gate above is the only
thing it buys.

### ACL

Steady state, as amended by D16, D17 and D21. **`:4318` is recorded ahead of
the live policy** (not yet live on 2026-11-20): the live rule gains it at
rollout, after the pilot (CannObserv/index#34).

```jsonc
{
  "tagOwners": { "tag:index": ["autogroup:admin"] },
  "acls": [
    // D17: every cohort VM is a client of the store, on 6333 and 11434.
    // D21: and of the collector, on 4318. Nothing else.
    { "action": "accept",
      "src": ["tag:notifier", "tag:watcher", "tag:archiver", "tag:replicator",
              "tag:broker", "tag:status", "tag:observo-primary", "tag:power-map",
              "tag:processor", "tag:address-validator", "tag:provisioner",
              "tag:usa-wa", "tag:wslcb"],
      "dst": ["tag:index:6333,11434,4318"] },
    // D10, D16: co-index checks in to co-status's dead-man's timer. Port 9000 only.
    { "action": "accept", "src": ["tag:index"], "dst": ["tag:status:9000"] }
  ]
}
```

D13's build-phase scaffolding, added with the steady state and removed at the
end of Phase 3:

```jsonc
{
  // D13: BUILD PHASE ONLY. Without the acls rule the ssh block is never consulted.
  "acls": [
    { "action": "accept", "src": ["tag:notifier"], "dst": ["tag:index:22"] }
  ],
  "ssh": [
    { "action": "accept", "src": ["tag:notifier", "autogroup:member"],
      "dst": ["tag:index"], "users": ["exedev", "root"] }
  ]
}
```

**In the steady state** `tag:index` opens no port 22: administer over the public
`ssh co-index.exe.xyz`, or from this host's own session (D15). A peer is
visible only through an `acls` rule — an `ssh` block alone leaves the node
absent from the netmap, where a missing rule looks like a DNS failure rather
than a permission denial (archiver#193, replicator#88).

**This inverts notifier's posture, and the doc has to say so.**
`docs/reference/tailscale.md` currently asserts *"notifier still lists no rule
with itself as a `src`: notifier initiates nothing across the tailnet —
verified, not assumed."* Both halves of that die here: notifier gains an
outbound edge to `index`, and `index` gains one back to notifier. The claim is
amended in Phase 5, not left standing.

**Since D16 (removed 2026-10-01, CannObserv/index#7) the second half no longer
holds:** `index` has no edge to notifier. notifier's edge to `index` stands, as
one of D17's store clients. (notifier's copy: CannObserv/notifier#98.)

### What is centralized, and what is not

| Capability | After this change |
|---|---|
| `codebase_search` on this repo | shared store |
| `codebase_search` **across cohort repos** | shared store, **`includeLinked: true`**, sibling clone present |
| `codebase_impact`, `graph_query`, `flow`, `symbol` | shared store, **single project always** |
| `codebase_context_search` | shared store, **single project always** |

`resolveLinkedCollections` has exactly one caller in the package. The honest
claim is **cross-repo semantic code search** — never cross-repo impact
analysis — and `docs/SOCRATICODE.md` says it in those words.

`includeLinked` defaults to **false**, so the `AGENTS.md` policy block must tell
agents to pass it for cross-repo questions. Without that line the capability
exists and nobody uses it.

## Testing

TDD, in the repo, before any VM exists:

- `tests/deploy/test_socraticode_config.py` — `.socraticode.json` parses, its
  `projectId` is `notifier`, and `linkedProjects` are relative (D0, D8).
- The `NOTIFIER_BIND_HOST` pattern extended to D12: neither
  `QDRANT_COLLECTION_PREFIX` nor `SOCRATICODE_BRANCH_AWARE=true` appears in any
  env file, unit, or settings file.
- `tests/deploy/test_index_unit.py` — the two container units order
  `After=tailscaled.service` with no `Wants=`, and publish to a resolved
  address rather than `0.0.0.0` (D3).

Unmeasurable from here and therefore a phase gate, not a test: that a shared
store answers a query at all, and that a linked search crosses repos.

**The health hook is vendored, so Phase 1's step 5 is not a local edit.**
`.claude/hooks/socraticode-health.sh` is a symlink into
`skills-vendor/gregoryfoster-skills/`, whose copy is upstream's. Changing what
it reports is either an upstream change (an issue on that repo, never a commit)
or a local override under `skills/init-socraticode/` that shadows the vendor
copy — the shape `brainstorming` and `shipping-work-python-fastapi` already
take here. An override forks a file that upstream will keep improving, so the
default is the upstream issue; the override is for the case where this repo
needs the behaviour before upstream ships it. Decided in Phase 1, recorded
here.

## Plan

Replicator#88's spine, with a Phase 0 that is pure profit whether or not the VM
is ever built.

### Phase 0 — `.socraticode.json` (no VM)

1. Commit it here. File the sibling issues (D0) — **issues, never commits**.
2. Re-index this repo against whatever store exists at the time and confirm the
   collections move to the new names. This alone fixes the worktree tax.

### Phase 1 — repo-side, lands before provisioning

3. The tests above, then the config they pin.
4. ~~Decide env delivery by measurement.~~ **Done** — settings `env`, with the
   workspace-trust caveat above. The block itself lands in Phase 4, not here:
   pointing this repo at `http://index:6333` before that host exists would
   commit a claim that is false for as long as Phase 2 takes.
5. ~~Teach `socraticode-health.sh` three things.~~ **Two, and both filed
   upstream** as [gregoryfoster/skills#281](https://github.com/gregoryfoster/skills/issues/281):
   past the manifest gate a missing `node` is a finding rather than a silent
   skip, and configured-vs-resolved `linkedProjects` is a daily line so D8's
   silent skip is announced. **The third was wrong and is not filed** —
   `codebase_health` already branches on `QDRANT_MODE` (`manage-tools.js:79`),
   reporting an endpoint and "Docker is not required for the vector database"
   rather than a stopped container, and the hook forwards that unchanged. An
   external-mode host is already handled end to end. Carried as a gap until
   upstream ships; no local override.

### Phase 2 — provision `co-index`

6. `new --name co-index --cpu 2 --memory 8GB --disk 30GB --setup-script …`.
   The shred sits in a **`trap`**, set first, so an abort at `tailscale up`
   cannot leave the key behind (archiver's did).
7. **No secret in a `tailscale ssh` argv** — argv lands in the node's journal
   (replicator#88). Everything sensitive travels on stdin.
8. Verify before any data: hostname, `tag:index`, `CorpDNS: true`, a **direct**
   path to each service node, and that no service node can open a connection
   the ACL does not list. Then reboot: same node id, same IPs, same tag.

### Phase 3 — build the store

9. Qdrant and the slim Ollama as systemd-managed containers on a persistent
   volume, bound per D3, API key per D4, `nomic-embed-text` pulled once.
10. Gate: `GET /collections` answers **with** the key and **401s without** it;
    unreachable from the exe.dev proxy and the internet; survives a reboot with
    the volume intact; `POST /api/embed` returns 768 dims.
11. D10's check-in timer, and one deliberate miss to prove the alert fires.

### Phase 4 — notifier adopts it

12. Node + the plugin back on this VM. Point at the store, index from empty,
    **time it**, and record the figure (D6).
13. Gate: `codebase_search` returns hits from this repo; `codebase_impact`
    answers non-empty; `codebase_context_search` finds all five artifacts.
14. Clone one sibling read-only and prove `includeLinked: true` crosses repos —
    **or** record Q1 as negative and restate the scope honestly. The failure
    mode is silence, so the negative case is proved by a collection that exists
    and still returns nothing, never by an empty result alone.

### Phase 5 — docs

15. `AGENTS.md`: the Code Exploration Policy gains `includeLinked` for
    cross-repo questions; Infrastructure gains the fifth node. Net-neutral
    against the context budget.
16. `docs/SOCRATICODE.md` **below the END marker only** — the generated half is
    do-not-hand-edit. New measured yield, the single-project limits, the
    re-index timing.
17. `docs/reference/tailscale.md`: the new node, the new rules, and the
    correction to the "initiates nothing" claim.

### Phase 6 — soak

18. ≥ 24 h, including a reboot of `co-index` with a service VM querying across
    it. Rollback until then is a local `QDRANT_MODE=managed` — the repos are
    the source of truth, so rollback costs a re-index and nothing else.
    *(Since D23, a weekly backup is the shorter way back.)*

### Phase 7 — the cohort adopts

19. One issue per sibling repo: `.socraticode.json`, the six variables, a read-only
    sibling clone set, and the health-hook change. **Issues, not commits.**

## Risks

1. **Two hosts index one project.** The lock is host-local (D11). Convention is
   the only guard; a re-index cron is the realistic way it gets violated.
   `co-index` indexes `index` and nothing else (D20). A link stub names a
   sibling's `projectId`, so an index run pointed at one would write that
   sibling's collections from the wrong host. Every client with stubs carries
   the same risk.
2. **A model swap silently re-orders every cross-repo result.** D7 pins both
   values; nothing upstream errors on mismatch.
3. **`docker image prune -a` re-pulls 9.19 GB.** The `:latest` tag on the slim
   image is load-bearing (D5).
4. **The store becomes a habit and then an outage.** Bounded by D9: dev tooling
   only, no production path. The degrade is `grep`.
5. **The shared embedder serializes four indexers.** Accepted at D1's 2 vCPU.
   It is a first-index cost, not a steady-state one: incremental updates embed
   only changed files. The trigger to revisit is *incremental* runs queueing.
   Since D20 one indexer runs on the store's own host. It starts when
   `index-inflight.sh` reads 0, and that probe is five minutes of evidence,
   not a lock: another client can start mid-run. Since #41 it counts
   Ollama's batches too: Qdrant's writes alone read 0 through a run that
   embedded for over five minutes between upserts (2026-11-08).
6. **A fifth VM's own install decays the same way this one did.** D10 is the
   answer, and it is the thing CannObserv/notifier#57 says was missing the first time.
7. **A session on `co-index` falls back to managed mode.** Without the `env`
   block, SocratiCode starts its own Qdrant and Ollama next to the store, on
   every interface. Ollama's image is D5's 9.19 GB pull. D20's guard is
   `exedev` out of group `docker`, and the guard is host state, so CI can't
   see it lapse. The health hook reports a fallback a session late.

8. **The collector keeps what its filter didn't know to drop.** Redaction
   masks token shapes, not secrets, and an allowlisted attribute can carry
   anything a client puts in it. A secret pasted into a Bash command in no
   known shape is written, as are private repos' paths and search terms.
   Bounded by D21: a root-only directory, 4096 bytes a value, 90 days,
   and no copy off the VM. Not bounded: whoever is root on `co-index` reads
   every cohort VM's commands.
9. **Telemetry fills `/`.** A client that floods `:4318` meets the exporter's
   8 rotated files per signal and the retention run's 1 GiB cap (D21), and
   `otel:bytes` reports at half of it. `/`'s own alert is the disk GC's.

## Success criteria

- [ ] Q1–Q3 answered by measurement and recorded in CannObserv/notifier#57 **before** provisioning — **done**
- [ ] `.socraticode.json` committed here, sibling issues filed (D0)
- [ ] `co-index` in `pdx`, 2 vCPU / 8 GB / 30 GB, `tag:index`, survives a reboot
      with the same identity
- [ ] Qdrant reachable on the tailnet, **401 without the key**, unreachable from the
      exe.dev proxy and the internet
- [ ] Data volume survives a reboot; a **from-empty re-index is timed** and in the
      runbook (D6 — replaces the exercised-restore criterion as filed; D23 brings a
      restore back, in CannObserv/index#93)
- [ ] `notifier` indexes into it; `codebase_search`, `codebase_impact` and
      `codebase_context_search` all answer
- [ ] Cross-repo search demonstrated with `includeLinked: true` against a second
      repo, **or** Q1 recorded negative and the scope restated in `docs/SOCRATICODE.md`
- [ ] `AGENTS.md` tells agents to pass `includeLinked` for cross-repo questions
- [ ] The health hook distinguishes a missing `node` from an expected missing
      container, and reports unresolved `linkedProjects`
- [ ] `docs/reference/tailscale.md` no longer claims notifier initiates nothing
- [ ] `co-index` checks in to a dead-man's timer, and a miss has been seen to fire
- [ ] Sibling repos have their own adoption issues — **not** commits

## Out of scope

- Retiring the per-VM Node toolchain. It is required wherever sessions run (Q5).
- Authenticating Ollama (D4), and any reverse proxy in front of it.
- Backup and restore of derived data (D6). *In scope since D23, for the Qdrant
  store alone.*
- Moving `deploy/index/` to the observo repo. Notifier owns it because notifier
  is the only cohort repo carrying SocratiCode config; revisit if a second
  non-service VM appears.
