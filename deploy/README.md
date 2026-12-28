# `co-index` — the cohort's shared index host

Design: [`docs/plans/2026-09-11-shared-qdrant-vm-design.md`](../docs/plans/2026-09-11-shared-qdrant-vm-design.md).
Issue: [CannObserv/notifier#57](https://github.com/CannObserv/notifier/issues/57).

One VM running Qdrant and Ollama for every cohort VM (D17), so the vector
store survives what took the per-VM installs out: everything that vanished
lived under `$HOME` or in Docker's local state, everything that survived is in
git.

**Nothing on a production path depends on this host** (D9). An outage degrades
`codebase_search` on the cohort's VMs and stops no service. The degrade is `grep`.

It also receives the cohort's Claude Code telemetry (D21): an OpenTelemetry
Collector on `:4318`, described in [Collector](../docs/collector.md). A dead
collector loses data and stops nothing.

## The other sections

Four tasks have their own doc (#104). A comment that names `deploy/README.md`
and one of these sections means the doc beside it:

| Doc | Sections |
|---|---|
| [Provisioning and TLS](../docs/provisioning.md) | "Phase 2 — provisioning", "Operator prerequisites", "ACL", "Create the VM", "Verify before any data lands", "TLS is mandatory, not defence in depth (D14)", "Renewal is ours, and its absence would be silent" |
| [The telemetry collector](../docs/collector.md) | "Collector", "Clients", "Sizes" |
| [Store operations](../docs/store-operations.md) | "Engine change", "Backup", "Setting it up", "Restore", "Qdrant upgrade" |
| [The usage report](../docs/usage-report.md) | "Usage report", "The sample's labels" |

## Contents

| | |
|---|---|
| `setup.sh.template` | first-boot script; `__TAILSCALE_KEY__` substituted at provision time. Joins the tailnet and nothing else. |
| `ollama-slim/Dockerfile` | CPU-only Ollama, 221 MB against 9.19 GB, embeddings bitwise identical to the stock image (CannObserv/replicator#88). Its base is pinned to a version and a digest (#11): changing it is an [engine change](../docs/store-operations.md#engine-change). |
| `qdrant.service`, `ollama.service` | the long-running units. A clean `systemctl stop qdrant` records success (`SuccessExitStatus=143`) and an out-of-band SIGTERM (`docker stop qdrant`) still restarts it (`Restart=always`, #4). Ollama exits 0 on SIGTERM and has `Restart=always` for the same case (#5). Stop either with `systemctl stop`, which never restarts. The start limit sits in `[Unit]`, the only place systemd reads it. |
| `qdrant-run.sh`, `ollama-run.sh` | their `ExecStart=`: `docker run` with the publish bound to the tailnet address only (D3). Qdrant's image is pinned to a version and a digest, with telemetry off (#13): changing it is a [Qdrant upgrade](../docs/store-operations.md#qdrant-upgrade). |
| `otelcol.service`, `otelcol-run.sh`, `otelcol.yaml` | the telemetry collector (D21, #33): its unit, its `ExecStart=` and its pipeline. The image is pinned to a version and a digest: changing it is a [collector update](../docs/collector.md#collector). The config is mounted read-only from `/usr/local/share/co-index/otelcol.yaml`. |
| `otelcol-retention.{sh,service,timer}` | daily at 03:30 UTC, `Persistent=true`: compresses the collector's rotated files with zstd into `archive/`, prunes at 90 days, holds the directory to 1 GiB, sets every file `0600`, and stamps its success for the check-in. See [Collector](../docs/collector.md). |
| `tailnet-bind.sh` | prints this node's tailnet address, waiting up to 60 s for `tailscaled` to assign one. Called by the three run scripts and the check-in. |
| `qdrant-cert-renew.{sh,service,timer}` | weekly TLS renewal (D14). See [Provisioning and TLS](../docs/provisioning.md). |
| `qdrant-backup.{py,service,timer}` | the store's weekly backup to Cloud Storage, and its restore (D23, #93). See [Backup](../docs/store-operations.md#backup). |
| `index-checkin.{sh,service,timer}` | every 10 min, reports to co-status's dead-man's timer (D10). Its credentials are `STATUS_API_KEY` and `STATUS_MONITOR_ID` in `/etc/socraticode/status.env` (`0600 root:root`, never in git); without either it exits 1 before probing anything (#8). co-status reports a run of `alert` check-ins once, and *has cleared* on the next `ok` (CannObserv/status#28). Each check-in sends its findings' `check:subject` list, in the checks' fixed order, as `metadata.fault`, so a change in the set reports at once rather than waiting for the clear (#10). Six findings are the collector's (D21): `otel:collector`, `otel:write`, `otel:memory` and `otel:journal` (#47), `otel:bytes` and `otel:retention`, each under [Collector](../docs/collector.md). The `links:` findings are `link-check.py`'s (#38), below. **Which finding fired** is on the journal line, in the same order as `metadata.fault`, and it stays there after co-status clears the alert (#59): `journalctl -u index-checkin -n 20` (as `exedev`, through `adm`) shows lines like `index-checkin: 202 sent=alert findings=1 [ollama:engine]`, and `sent=ok findings=0` when nothing fired. The messages, with their ages and counts, go to co-status only. |
| `needrestart.conf.d/index.conf` | needrestart lists restarts and never performs them (#2), so an apt run cannot bounce Docker, and Qdrant, Ollama and the collector with it. Install it before any apt run (Installing a change, below). `sudo needrestart -m u -r l -b` then prints `Disabling Ubuntu mode` and restarts nothing. |
| `engine-fingerprint.{py,json}` | the check-in's engine check (#11). The `.json` holds five probes (code, an artifact label, uppercase XML, a mixed-case and a lowercase query) and the vectors the pinned engine gave them. A probe below cosine 0.99999 is the `ollama:engine` finding. A probe that couldn't be embedded is no finding, because a timeout behind a client's batch isn't drift. Recapture with `python3 -I deploy/engine-fingerprint.py capture http://index.taild0fb76.ts.net:11434 deploy/engine-fingerprint.json`, only as part of an [engine change](../docs/store-operations.md#engine-change). |
| `link-check.py`, `cohort.json` | the check-in's link check (#38). `cohort.json` is the cohort's one repo list: each repo with its D17 tag, `index` as `tag:index` (`test_cohort.py` holds it to D17, so a new cohort VM goes in both). For every link a repo's committed `.socraticode.json` declares, the check confirms the sibling's `projectId`, read from the sibling's own file, names a `codebase_<id>` with points (exact count). **Findings:** `links:<repo>/<sibling>` for no such collection, 0 points, a path no listed repo answers to, a sibling that commits no `projectId`, or one whose `projectId` is no collection name; `links:<repo>` for a file that isn't JSON or a JSON object, is over 64 KiB, or whose `linkedProjects` isn't a list of paths. No file, or no links, is no finding. An anonymous 404 can't tell no file from a repo gone private, renamed, or misspelt in the list: that repo's own links go unchecked, and a link into it reads as a sibling with no `projectId`. **The cache:** public repos' files come from `raw.githubusercontent.com`, anonymously, into `/var/cache/co-index/links.json` (`0644`: `fetched_at`, `attempted_at`, the `raw` base, each repo's `projectId` and `linkedProjects`). It's refreshed when 6 h old, or at once when it doesn't hold the list's public repos or base. A failed refresh (an error, a body cut short, 40 s spent, give or take a slow name lookup, which no budget can cut short) is unknown: the old cache stands, all or nothing, retried after 1 h, and a repo it doesn't hold yet is skipped. No good fetch in 24 h is `links:cache`. **observo and provisioner are private and hand-listed** in `cohort.json` with when and where they were read (no token: D18), so a change there goes unseen until someone re-reads it and edits the list. **Exits:** Qdrant refusing the connection, any HTTP error but 401, 403 and 404, an unreadable reply, a handshake cut short, or 30 s spent is exit 2, no finding (the check-in runs it only after its own read returned 200). A 401, a 403 or a certificate that fails verification is exit 3, since the check-in read the same URL and key a moment before: that, any other failure, and the check-in's `timeout 120`, are `links:check`. Read the cache with `jq . /var/cache/co-index/links.json`; delete it to force a refresh. |
| `index-inflight.sh` | the patching knob's `inflight` (#9, #41): prints how many writes Qdrant served and how many batches Ollama embedded in the last 5 min, so a step waits out a client's index run, this host's own included (D20). A batch is an embed request of 10 inputs or more, or of 10 s or more, or 10 inputs since the last request (one still running), or, when none of those counted, 50 inputs in the window from smaller requests (the re-embed gate's `--batch 8` stream); a search is 1 input and the engine fingerprint 5. Ollama's count is #41's: a run can embed for over 5 min between upserts. It reads `qdrant.service`'s and `ollama.service`'s journals, which `exedev` reads through group `adm`, never `docker logs` (#18). It first logs one request in each, Qdrant's unauthenticated with a unique user agent, Ollama's to a unique path nothing serves, and exits 1, printing no count, unless both markers show: a silent log isn't an idle one. It also exits 1 when journald reports dropping either unit's lines in the window, or when Ollama's lines aren't in the format measured. The patching skill records only the exit code: on exit 1, run it by hand, as `exedev`, and its stderr names the cause. |
| `qdrant-recovery.sh` | Qdrant's recovery point and check for the steps `patching-hosts` doesn't run: a Docker restart, a Qdrant upgrade, an engine change (#9, #30). A patching run takes no snapshot here: the knob's `backup` line has `recovery-point.sh` start `qdrant-backup.service` for it ([Backup](../docs/store-operations.md#backup)). `sudo qdrant-recovery.sh snapshot` writes the point counts and a full snapshot, copied **out of the container** (`--rm` discards its snapshots directory), mode 600, with the sha256 for the owner's off-node copy. `sudo qdrant-recovery.sh check <counts file>` after a step that stopped Qdrant: fails on a collection gone or emptied, or a real query with no hits. A list or count call that fails stops it there, naming the call, and curl's exit when curl failed, never as a loss (#43). A patching run's counts file, from its recovery point, works too, and adds the real query the skill's check doesn't run. The query's embed waits `EMBED_T` seconds (60), up to 3 tries on a timeout only: Ollama serialises embeds, so a client's index run can queue it. Set it after `sudo` (`sudo EMBED_T=180 qdrant-recovery.sh check …`): `EMBED_T=180 sudo …` loses it to sudo's `env_reset`, and the check runs at 60 s. `qdrant-recovery.sh query`, with no `sudo`, is a search alone (#40), for the knob user, through the [read-only key](#read-only-key). It takes no counts file. It picks the largest `codebase_` collection by its info's `points_count`, scrolls one point with its stored vector, and searches with that vector. It calls no Ollama (#46): a client's index run holds Ollama's one queue for minutes, and the line used to fail on a healthy Qdrant. `ollama.service` has its own `health` line, and `check` still embeds. It keeps to 20 s of limits under a knob command's 60 (`timeout -k 10 60`): the list and the info calls share 10 s, 5 s at most a call, then the scroll has 5 s and the search 5 s. Exit 0 means the scrolled point came back at the top. A tie at the top score counts, because duplicate chunks share a vector. An empty collection, a point with no stored vector, or a search that ranks another point first fails by name. |
| `apt-preferences.d/tailscale` | scopes `pkgs.tailscale.com`, which the knob follows: the site at 100, below Ubuntu, and `tailscale` and its keyring at 600 (#9). |
| `apt-sources.list.d/nodesource.sources`, `apt-preferences.d/nodesource` | Node 26 from NodeSource, for this repo's own SocratiCode client and nothing else (D20, #18): the `node_26.x` source, and pins that hold the site at 100 and `nodejs` at 600. The knob follows `deb.nodesource.com`. Installed and checked by `scripts/nodesource.sh`, never by the lines below: apt can't use the source before the key is in place. See [Node](#node). |

**The disk GC is not in `deploy/`** (#16). It is Provisioner's cohort GC and headroom sensor, pulled and installed by the vendored `maintaining-host-disk` skill, which also updates and removes it. Never edit the installed copy. Its units are `cannobserv-disk-gc.timer` (daily) and `cannobserv-disk-headroom.timer` (every 10 min), and its journald drop-in caps the journal at 512M. This host's own files are in `/etc/cannobserv/disk-gc/`:
- `disk-gc.conf`: the template's tiers plus `worktrees` and `docker`. `docker` is on because `ollama-slim` is built here; it never removes a container, a volume or a tagged image. The lines are 85/80, and patching-hosts reads them as its floor.
- `checkin.key`: the `co-index` tenant's key, copied from `status.env`.

`/`'s headroom pages on `co-index-disk-headroom`, not on the check-in.

**The `co-index` tenant's co-status key is in three files**, each `0600 root:root`, never in git, all holding one value: `STATUS_API_KEY` in `/etc/socraticode/status.env` (the check-in), `/etc/cannobserv/disk-gc/checkin.key` (the headroom sensor) and `/etc/patching-hosts/status-checkin.key` (the knob's patch-due check, #77, and the backup unit, #93: systemd hands each its own copy). **A rotation replaces all three**: once co-status refuses the old key, a copy left on it fails quietly. `index-checkin` still exits 0, and only the missed check-in alerts. Then read each consumer's next check-in for co-status's `202`, not the host's verdict, which may be `alert`: `journalctl -u index-checkin -n 20` shows `index-checkin: 202 …`, `journalctl -u cannobserv-disk-headroom -n 20`, `journalctl -u patching-hosts-due -n 5` and, weekly, `journalctl -u qdrant-backup -n 5` show `checked in … HTTP 202`. A refused key shows a 4xx in the same place.

**The patch-due check is not in `deploy/` either** (#77). `patching-hosts-due.timer` starts `patching-hosts-due.service` hourly at `:00:30`, and 5 min after a boot: a root oneshot that reads the knob's cadence (`probe.sh --cadence-only`, about 0.05 s), plus one full reading, the daily report's (lists refreshed into a temp dir, about 12 s), in the first hour after a window closes with nothing on record since, and checks in to co-status's `co-index-patch-due` monitor (CannObserv/status#207), with the key above through `LoadCredential=`. `ok` and `due` are quiet. `missed` and `no-run` page once a window closes with something owed and no run; `unreadable`, `knob` and `test` page too. It never starts a run: that stays a session's, in a window. The vendored `patching-hosts` skill renders the units: `sudo bash skills/patching-hosts/scripts/install-due.sh --host co-index`, again after a skills bump that moves them (`--check` says what would change). Never edit the installed copy. Run both from the deploy checkout, `/home/exedev/index`, never a worktree: `ExecStart=` keeps the script's and the knob's paths as it ran, so a worktree's install breaks when the worktree is removed, and co-status reads only *missing*. From there, a pull or a skills bump changes the next hour's check. What it would send: `sudo bash skills/patching-hosts/scripts/patch-due.sh --host co-index --print`, which sends nothing. What it sent: `journalctl -u patching-hosts-due -n 5`. **A run's directory is its record**: the check dates the last run by `/var/backups/patching-hosts-<UTC>/`, so when a recovery point's retention ends, delete the files inside it, as `recovery-point.sh`'s NEXT says, and keep the directory: the probe still dates an emptied one, by its name. #31's, gone by 2026-11-27 (its stated retention; `/var/backups` last changed then), left the 2026-10-23 run as the last on record, and the host read seven weeks overdue. Reference: `skills/patching-hosts/references/due.md`.

**On `co-index` the image keeps its own tag, `socraticode/ollama-slim:<version>`**, the version the Dockerfile pins (#11).
replicator#88 records that the `ollama/ollama:latest` tag is load-bearing,
because `ensureOllamaContainerReady` guards on presence alone —

```js
const { stdout } = await run("docker", ["images", "--format", "{{.Repository}}:{{.Tag}}", OLLAMA_IMAGE]);
return stdout.includes("ollama/ollama");
```

— so an untag, or a `docker image prune -a`, silently re-pulls 9.19 GB. That is
true on a host where **SocratiCode** manages the container. It does not apply
here: systemd owns this container and `ollama-run.sh` names the image
explicitly, and every cohort client runs `OLLAMA_MODE=external` and manages no
container at all. Keeping our own tag stops a locally-built image from
impersonating upstream's. Built, from the checkout's root:

```bash
sudo docker build --pull --no-cache -t socraticode/ollama-slim:0.34.0 deploy/ollama-slim
uv run pytest tests/deploy/test_ollama_image.py
```

**`--pull --no-cache`, so the CA bundle is today's (#13).** The `ollama`
stage is pinned by digest, so this never changes `/usr/bin/ollama`, and a
rebuild at the same version is no engine change. `ubuntu:24.04` and its
`ca-certificates` aren't pinned. The image's Go 1.26 trusts its bundle as
given, so a stale base or a cached apt layer keeps a root distrusted since
the build: the 2026-10-17 build kept `emSign ECC Root CA - G3` after the
eMudhra compromise (CannObserv/processor#66). The test parses the built
image's bundle and fails on any root it lists as distrusted. Then restart
`ollama.service`, and `engine-fingerprint.py check` passes: it compares
vectors, not image IDs.

Docker loads its own roots once per process, so after a host store fix,
**restart `docker.service` before any pull**. That restarts `qdrant`,
`ollama` and `otelcol` too (`Requires=docker.service`): take
`qdrant-recovery.sh snapshot` first and run `check` after.

**Measured on this host, 2026-09-11**, reproducing replicator#88 independently:
9.18 GB → **221 MB**, and against the same volume, model and prompt the two
images' embeddings are **bitwise identical** (`max abs diff 0.0`, cosine 1.0).
So the slim image is not a backend change and fragments nothing under D7.
Removing the stock image and pruning reclaimed **8.8 GB** (14 G → 5.2 G used).

## Read-only key

Qdrant has a second key, read-only, for the patching knob's `recovery` line (D22, #40). Knob commands run as the knob user, never root, and the admin key is root-only. The read-only key lists collections, reads their info, queries and counts. Every write gets 403. It lives in `qdrant.env`, beside the admin key, and in `/etc/socraticode/qdrant-ro.key`, `0640 root:qdrant-ro`. `/etc/socraticode` is `0750 root:qdrant-ro`, and `exedev` is the group's member. **It never goes to a client**: they keep the admin key ([installing-the-key.md](../docs/installing-the-key.md)).

**Qdrant reads it only at a start, and any start takes it**: a crash, a Docker restart, a patching step. The cert renewal no longer restarts Qdrant (#52). So mint it in the window you restart in, never ahead of one. Minting and rotating are the same command:

```bash
index-inflight.sh                               # 0, or wait
sudo qdrant-recovery.sh snapshot                # the recovery point (the owner's rule)
sudo bash scripts/qdrant-ro-key.sh mint exedev  # from the checkout
sudo systemctl restart qdrant
```

Then check it, in this order:
- `sudo qdrant-recovery.sh check <the snapshot's counts file>`: the admin key still works, and nothing was lost.
- `time sudo runuser -u exedev -- timeout -k 10 60 sh -c '/usr/local/bin/qdrant-recovery.sh query'`: the knob's own route (`knob.md`, `_probe-lib.sh`'s `knob_cmd`). Exit 0, well under 60 s.
- A write with the read-only key gets 403. This one is a no-op with any key: a collection that doesn't exist. The admin key would answer `200` with `"result":false` (measured on v1.20.0):
  ```bash
  sudo bash -c 'curl -sS -o /dev/null -w "%{http_code}\n" -X DELETE \
    -H @<(printf "api-key: %s\n" "$(cat /etc/socraticode/qdrant-ro.key)") \
    https://index.taild0fb76.ts.net:6333/collections/ro-key-probe'   # 403
  ```
- One client's `codebase_search`.

A rotation takes the same steps, and touches no client.

## Installing a change

Every file in `deploy/` except this README, `setup.sh.template` and
`ollama-slim/Dockerfile` is installed as a file. After any change to `deploy/`,
from the checkout's root:

```bash
sudo install -m 755 deploy/*.sh deploy/*.py /usr/local/bin/
sudo install -D -m 644 deploy/engine-fingerprint.json /usr/local/share/co-index/engine-fingerprint.json
sudo install -D -m 644 deploy/cohort.json /usr/local/share/co-index/cohort.json
sudo install -D -m 644 deploy/otelcol.yaml /usr/local/share/co-index/otelcol.yaml
sudo install -m 644 deploy/*.service deploy/*.timer /etc/systemd/system/
sudo install -D -m 644 deploy/needrestart.conf.d/index.conf /etc/needrestart/conf.d/index.conf
sudo install -D -m 644 deploy/apt-preferences.d/tailscale /etc/apt/preferences.d/tailscale
sudo systemctl daemon-reload
uv run pytest tests/deploy/test_installed.py
```

**`install`, never `cp`.** `install` replaces the file, so a running script
keeps reading the old copy. `cp` overwrites it in place, and bash reads a
script as it runs.

A **new** unit with an `[Install]` section also needs
`sudo systemctl enable --now <unit>`: installed and loaded, a timer never fires.

`daemon-reload` restarts no container and fires no timer. A changed script
takes effect at its next start. A change to how Qdrant, Ollama or the
collector starts, `otelcol.yaml` included, takes effect at the unit's next
restart, which is a separate decision.

`test_installed.py` maps every tracked file in `deploy/` to its install path.
On co-index it fails on any file that differs, is missing, has the wrong mode
or owner, or is not loaded, and on any unit with `[Install]` that is not enabled
and running, and prints the command that fixes it. Everywhere, CI included, it
fails on a new file in `deploy/` until the file is mapped, and on install lines
above that no longer install exactly what is mapped.

## Node

Node is client-side only: SocratiCode for this repo, on this host (D20). No
store unit or deploy script runs `node`, `npx` or `npm`, and
`test_nodesource.py` fails on any that does. The line is pinned in
`deploy/apt-sources.list.d/nodesource.sources` (`node_26.x`); moving it is a
deliberate edit, with `EXPECTED_MAJOR` in the test.

**`exedev` is out of group `docker` first** (D20). That means the database
and every running process: one started before the change keeps the group, and
so does everything it starts. The install refuses while either holds it. On
2026-11-06, after `sudo gpasswd -d exedev docker`, three still did (#18):

- **the VS Code server.** Reloading the window doesn't restart it. Run
  "Remote-SSH: Kill VS Code Server on Host…" from the client, or
  `pkill -u exedev -f '\.vscode-server'` from an ssh shell, then reconnect.
- **an orphaned VS Code CLI** (`code-<hash> … agent host`, parent PID 1),
  from an older build. Stop it with `kill <pid>`.
- **the user manager**, which linger keeps up since boot, with its session
  D-Bus: `sudo systemctl restart user@1000.service`. A session started by
  exe.dev's `guestd` sits in `init.scope`, outside it, and survives.

Then `id -nG` shows no `docker`, and `ps -u exedev -o pid=,supgid=` lists
no process holding its gid (`test_host_access.py`).

```bash
sudo bash scripts/nodesource.sh install   # refuses a key that isn't NodeSource's
bash scripts/nodesource.sh check          # key, source, pins, candidate, /usr/bin/node
```

The key's fingerprint is `6F71 F525 2828 41EE DAF8  51B4 2F59 B5F9 9B1B E0B4`
(CannObserv/watcher#296, and fetched again on 2026-11-06). Updates come in
the knob's maintenance lane, as `origin deb.nodesource.com follow`. Out of
cycle, re-run `install`. To remove it:

```bash
sudo apt-get purge nodejs
sudo rm /etc/apt/sources.list.d/nodesource.sources /etc/apt/preferences.d/nodesource /etc/apt/keyrings/nodesource.gpg
sudo apt-get update
```

Removing it also means removing the knob's `origin` line, in the same change.

